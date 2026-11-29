"""Concrete PostgreSQL adapter for best-effort public market telemetry."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
from typing import Any, Callable, Mapping, Sequence

from database.database import PostgresDB


_MARKET_TICK_DDL = """
    CREATE TABLE IF NOT EXISTS market_tick (
        id          BIGSERIAL PRIMARY KEY,
        product_id  VARCHAR(32) NOT NULL,
        ts          TIMESTAMP   NOT NULL,
        price       NUMERIC(16,2),
        best_bid    NUMERIC(16,2),
        best_ask    NUMERIC(16,2)
    );
    CREATE INDEX IF NOT EXISTS idx_market_tick_product_ts
        ON market_tick (product_id, ts DESC);
    CREATE INDEX IF NOT EXISTS idx_market_tick_ts
        ON market_tick (ts);
"""


class DatabaseMarketDataPersistenceAdapter:
    """SQL implementation of the market-data persistence contract.

    Live writes retain the process's existing shared database client and its
    serialized cursor/transaction lock.  Historical warm-loads preserve the
    previous behavior of using a short-lived independent connection so a
    multi-day SELECT cannot hold the execution client's cursor lock.
    """

    def __init__(
        self,
        db_client: PostgresDB,
        *,
        history_db_factory: Callable[[], PostgresDB] = PostgresDB,
    ) -> None:
        if db_client is None:
            raise ValueError(
                "DatabaseMarketDataPersistenceAdapter requires db_client"
            )
        if history_db_factory is None:
            raise ValueError(
                "DatabaseMarketDataPersistenceAdapter requires "
                "history_db_factory"
            )
        self._db_client = db_client
        self._history_db_factory = history_db_factory
        self._storage_ready = False
        self._storage_lock = threading.Lock()

    def _ensure_market_tick_storage(self) -> None:
        if self._storage_ready:
            return
        with self._storage_lock:
            if self._storage_ready:
                return
            with self._db_client.get_cursor() as cursor:
                cursor.execute(_MARKET_TICK_DDL)
            self._storage_ready = True

    def insert_market_tick(
        self,
        *,
        product_id: str,
        recorded_at: float,
        price: float,
        best_bid: float | None,
        best_ask: float | None,
    ) -> None:
        self._ensure_market_tick_storage()
        wall_timestamp = datetime.fromtimestamp(
            float(recorded_at),
            timezone.utc,
        ).replace(tzinfo=None)
        with self._db_client.get_cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO market_tick
                    (product_id, ts, price, best_bid, best_ask)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    product_id,
                    wall_timestamp,
                    price,
                    best_bid,
                    best_ask,
                ),
            )

    def delete_market_ticks_older_than(self, retention_days: int) -> int:
        self._ensure_market_tick_storage()
        with self._db_client.get_cursor() as cursor:
            cursor.execute(
                """
                DELETE FROM market_tick
                 WHERE ts < (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
                            - (%s || ' days')::interval
                """,
                (str(int(retention_days)),),
            )
            return cursor.rowcount or 0

    def load_recent_market_ticks(
        self,
        lookback_minutes: int,
    ) -> Sequence[Mapping[str, Any]]:
        history_db = self._history_db_factory()
        try:
            return history_db.execute_query(
                """
                SELECT product_id, ts, price
                  FROM market_tick
                 WHERE ts >= (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
                             - (%s || ' minutes')::interval
                   AND price IS NOT NULL
                   AND price > 0
                 ORDER BY ts ASC
                """,
                (str(int(lookback_minutes)),),
            ) or []
        finally:
            try:
                history_db.disconnect()
            except Exception:
                # Historical telemetry is best effort; cleanup failure must
                # not replace the query result or its original exception.
                pass
