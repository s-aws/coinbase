"""Explicit PostgreSQL persistence for archival 1-minute Coinbase candles.

``market_candle_1m`` is optional market telemetry retained for future analysis.
It is not part of the canonical runtime schema and currently has no runtime
reader. The operator-owned candle backfill constructs one store for one
explicit database target and owns that store's connection lifecycle.

Coinbase returns decimal fields as strings. The store therefore accepts
already validated :class:`~decimal.Decimal` values and persists them to
unconstrained PostgreSQL ``NUMERIC`` columns without routing through binary
floating point. Storage preparation also widens legacy ``NUMERIC(16,2)`` and
``NUMERIC(20,8)`` columns in place; widening cannot recover precision that an
older write already discarded.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import threading
from typing import Sequence

from database.database import PostgresDB


_MARKET_CANDLE_DDL = """
    CREATE TABLE IF NOT EXISTS market_candle_1m (
        product_id  VARCHAR(32) NOT NULL,
        bucket_ts   TIMESTAMP   NOT NULL,
        open        NUMERIC,
        high        NUMERIC,
        low         NUMERIC,
        close       NUMERIC,
        volume      NUMERIC,
        PRIMARY KEY (product_id, bucket_ts)
    );
    ALTER TABLE market_candle_1m
        ALTER COLUMN open TYPE NUMERIC USING open::NUMERIC,
        ALTER COLUMN high TYPE NUMERIC USING high::NUMERIC,
        ALTER COLUMN low TYPE NUMERIC USING low::NUMERIC,
        ALTER COLUMN close TYPE NUMERIC USING close::NUMERIC,
        ALTER COLUMN volume TYPE NUMERIC USING volume::NUMERIC;
    CREATE INDEX IF NOT EXISTS idx_market_candle_1m_bucket_ts
        ON market_candle_1m (bucket_ts);
"""


@dataclass(frozen=True)
class MarketCandle:
    """One validated UTC minute candle ready for exact persistence."""

    bucket_ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.bucket_ts, datetime):
            raise TypeError("bucket_ts must be a datetime")
        if self.bucket_ts.tzinfo is not None:
            raise ValueError("bucket_ts must be naive UTC")
        decimal_fields = (
            ("open", self.open),
            ("high", self.high),
            ("low", self.low),
            ("close", self.close),
            ("volume", self.volume),
        )
        for field_name, value in decimal_fields:
            if not isinstance(value, Decimal):
                raise TypeError(f"{field_name} must be Decimal")


class MarketCandleStore:
    """Database-bound owner of candle DDL and idempotent batch upserts."""

    def __init__(self, db: PostgresDB) -> None:
        if db is None:
            raise ValueError("MarketCandleStore requires an explicit database")
        self._db = db
        self._storage_ready = False
        self._storage_lock = threading.Lock()

    def ensure_storage(self) -> None:
        """Create or safely widen this target's optional candle table once."""

        if self._storage_ready:
            return
        with self._storage_lock:
            if self._storage_ready:
                return
            with self._db.get_cursor() as cursor:
                cursor.execute(_MARKET_CANDLE_DDL)
            self._storage_ready = True

    def upsert_candles(
        self,
        product_id: str,
        candles: Sequence[MarketCandle],
    ) -> int:
        """Atomically insert or refresh one validated candle batch."""

        normalized_product_id = str(product_id).strip()
        if not normalized_product_id:
            raise ValueError("product_id is required")
        if len(normalized_product_id) > 32:
            raise ValueError("product_id exceeds market_candle_1m capacity")

        rows = [
            (
                normalized_product_id,
                candle.bucket_ts,
                candle.open,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            )
            for candle in candles
        ]
        if not rows:
            return 0

        self.ensure_storage()
        with self._db.get_cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO market_candle_1m
                    (product_id, bucket_ts, open, high, low, close, volume)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (product_id, bucket_ts) DO UPDATE SET
                    open   = EXCLUDED.open,
                    high   = EXCLUDED.high,
                    low    = EXCLUDED.low,
                    close  = EXCLUDED.close,
                    volume = EXCLUDED.volume
                """,
                rows,
            )
        return len(rows)
