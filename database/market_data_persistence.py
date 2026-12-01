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
        trading_product_id VARCHAR(32),
        ts          TIMESTAMP   NOT NULL,
        price       NUMERIC,
        best_bid    NUMERIC,
        best_ask    NUMERIC
    );
    ALTER TABLE market_tick
        ADD COLUMN IF NOT EXISTS trading_product_id VARCHAR(32);
    CREATE INDEX IF NOT EXISTS idx_market_tick_product_ts
        ON market_tick (product_id, ts DESC);
    CREATE INDEX IF NOT EXISTS idx_market_tick_trading_product_ts
        ON market_tick (trading_product_id, ts DESC);
    CREATE INDEX IF NOT EXISTS idx_market_tick_ts
        ON market_tick (ts);
"""

_MARKET_TICK_NUMERIC_COLUMNS = ("price", "best_bid", "best_ask")

_MARKET_TICK_NUMERIC_COLUMN_METADATA_SQL = """
    SELECT attribute.attname, data_type.typname, attribute.atttypmod
      FROM pg_catalog.pg_attribute AS attribute
      JOIN pg_catalog.pg_class AS relation
        ON relation.oid = attribute.attrelid
      JOIN pg_catalog.pg_namespace AS namespace
        ON namespace.oid = relation.relnamespace
      JOIN pg_catalog.pg_type AS data_type
        ON data_type.oid = attribute.atttypid
     WHERE namespace.nspname = current_schema()
       AND relation.relname = 'market_tick'
       AND attribute.attname IN ('price', 'best_bid', 'best_ask')
       AND attribute.attnum > 0
       AND NOT attribute.attisdropped
"""

_MARKET_TICK_REMOVE_NUMERIC_TYPMODS_SQL = """
    ALTER TABLE market_tick
        ALTER COLUMN price TYPE NUMERIC,
        ALTER COLUMN best_bid TYPE NUMERIC,
        ALTER COLUMN best_ask TYPE NUMERIC
"""


class DatabaseMarketDataPersistenceAdapter:
    """SQL implementation of the market-data persistence contract.

    Live writes retain the process's existing shared database client and its
    serialized cursor/transaction lock. Storage preparation and historical
    warm-loads each use a short-lived independent connection so a schema-lock
    wait or multi-day SELECT cannot hold the execution client's cursor lock.
    """

    def __init__(
        self,
        db_client: PostgresDB,
        *,
        history_db_factory: Callable[[], PostgresDB] = PostgresDB,
        storage_db_factory: Callable[[], PostgresDB] = PostgresDB,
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
        if storage_db_factory is None:
            raise ValueError(
                "DatabaseMarketDataPersistenceAdapter requires "
                "storage_db_factory"
            )
        self._db_client = db_client
        self._history_db_factory = history_db_factory
        self._storage_db_factory = storage_db_factory
        self._storage_ready = False
        self._storage_lock = threading.Lock()

    def _ensure_market_tick_storage(self) -> None:
        if self._storage_ready:
            return
        with self._storage_lock:
            if self._storage_ready:
                return
            storage_db = self._storage_db_factory()
            if storage_db is self._db_client:
                raise RuntimeError(
                    "market_tick storage preparation requires an "
                    "independent database connection"
                )
            try:
                with storage_db.get_cursor() as cursor:
                    cursor.execute(_MARKET_TICK_DDL)
                    cursor.execute(_MARKET_TICK_NUMERIC_COLUMN_METADATA_SQL)
                    metadata = {
                        str(column_name): (str(type_name), int(type_modifier))
                        for column_name, type_name, type_modifier
                        in cursor.fetchall()
                    }
                    if set(metadata) != set(_MARKET_TICK_NUMERIC_COLUMNS):
                        raise RuntimeError(
                            "market_tick numeric-column schema is incomplete"
                        )
                    if any(
                        metadata[column_name][0] != "numeric"
                        for column_name in _MARKET_TICK_NUMERIC_COLUMNS
                    ):
                        raise RuntimeError(
                            "market_tick price columns must use PostgreSQL "
                            "NUMERIC"
                        )
                    if any(
                        metadata[column_name][1] != -1
                        for column_name in _MARKET_TICK_NUMERIC_COLUMNS
                    ):
                        cursor.execute(
                            _MARKET_TICK_REMOVE_NUMERIC_TYPMODS_SQL
                        )
            finally:
                try:
                    storage_db.disconnect()
                except Exception:
                    # The transaction context has already committed or raised.
                    # Cleanup failure must not turn prepared telemetry storage
                    # into a false write failure.
                    pass
            self._storage_ready = True

    def insert_market_tick(
        self,
        *,
        product_id: str,
        trading_product_id: str | None = None,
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
                    (product_id, trading_product_id, ts, price, best_bid, best_ask)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    product_id,
                    trading_product_id or product_id,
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
        self._ensure_market_tick_storage()
        history_db = self._history_db_factory()
        try:
            return history_db.execute_query(
                """
                SELECT
                    product_id,
                    NULLIF(
                        to_jsonb(market_tick)->>'trading_product_id',
                        ''
                    ) AS trading_product_id,
                    ts,
                    price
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
