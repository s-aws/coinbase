"""Regression coverage for bounded instance-owned market telemetry."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import threading
import time
import uuid

import pytest
from psycopg2 import sql

from business.market_tick_recorder import MarketTickRecorder
from database.database import PostgresDB
from database.market_data_persistence import (
    DatabaseMarketDataPersistenceAdapter,
)


def _wait_until(predicate, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate()


class _FakePersistence:
    def __init__(self) -> None:
        self.writes: list[dict] = []
        self.fail_next_write = False
        self.deleted = 3
        self.retention_calls: list[int] = []
        self.write_entered = threading.Event()
        self.release_write = threading.Event()
        self.block_writes = False

    def insert_market_tick(self, **tick) -> None:
        self.write_entered.set()
        if self.block_writes:
            assert self.release_write.wait(timeout=1.0)
        if self.fail_next_write:
            self.fail_next_write = False
            raise RuntimeError("simulated DB failure")
        self.writes.append(tick)

    def delete_market_ticks_older_than(self, retention_days: int) -> int:
        self.retention_calls.append(retention_days)
        return self.deleted

    def load_recent_market_ticks(self, lookback_minutes: int):
        return []


def _started_recorder(
    persistence: _FakePersistence,
    **kwargs,
) -> MarketTickRecorder:
    recorder = MarketTickRecorder(
        persistence,
        sweep_interval_seconds=3600,
        **kwargs,
    )
    recorder.start()
    return recorder


def test_throttle_allows_one_submission_per_product_interval() -> None:
    persistence = _FakePersistence()
    recorder = _started_recorder(
        persistence,
        min_interval_seconds=1.0,
    )
    try:
        assert recorder.record("BTC-USDC", price=100.0, now=10.0)
        assert not recorder.record("BTC-USDC", price=101.0, now=10.5)
        assert recorder.record("BTC-USDC", price=102.0, now=11.5)
        assert recorder.record("ETH-USDC", price=3000.0, now=10.6)

        _wait_until(lambda: len(persistence.writes) == 3)
        assert [row["product_id"] for row in persistence.writes] == [
            "BTC-USDC",
            "BTC-USDC",
            "ETH-USDC",
        ]
    finally:
        recorder.stop()


def test_recorder_persists_public_source_and_execution_target() -> None:
    persistence = _FakePersistence()
    recorder = _started_recorder(persistence, min_interval_seconds=0.0)
    try:
        assert recorder.record(
            "BTC-USD",
            price=100.0,
            trading_product_id="BTC-USDC",
            now=10.0,
        )
        _wait_until(lambda: len(persistence.writes) == 1)
        assert persistence.writes[0]["product_id"] == "BTC-USD"
        assert persistence.writes[0]["trading_product_id"] == "BTC-USDC"
    finally:
        recorder.stop()


def test_invalid_inputs_skip_without_persistence() -> None:
    persistence = _FakePersistence()
    recorder = _started_recorder(persistence)
    try:
        assert not recorder.record("", price=100.0)
        assert not recorder.record("BTC-USDC", price=None)
        assert not recorder.record("BTC-USDC", price=0.0)
        assert not recorder.record("BTC-USDC", price=-1.0)
        assert not recorder.record("BTC-USDC", price=float("nan"))
        assert not recorder.record("BTC-USDC", price=float("inf"))
        assert not recorder.record("BTC-USDC", price=100.0, now=float("nan"))
        assert not recorder.record("BTC-USDC", price=100.0, now=float("inf"))
        assert persistence.writes == []
    finally:
        recorder.stop()


def test_invalid_optional_quotes_are_omitted_without_dropping_price() -> None:
    persistence = _FakePersistence()
    recorder = _started_recorder(
        persistence,
        min_interval_seconds=0.0,
    )
    try:
        assert recorder.record(
            "BTC-USDC",
            price=100.1234,
            best_bid=float("inf"),
            best_ask=-1.0,
            now=10.0,
        )
        _wait_until(lambda: len(persistence.writes) == 1)
        assert persistence.writes[0]["price"] == 100.1234
        assert persistence.writes[0]["best_bid"] is None
        assert persistence.writes[0]["best_ask"] is None
    finally:
        recorder.stop()


def test_crossed_optional_quote_pair_is_omitted_without_dropping_price() -> None:
    persistence = _FakePersistence()
    recorder = _started_recorder(
        persistence,
        min_interval_seconds=0.0,
    )
    try:
        assert recorder.record(
            "BTC-USDC",
            price=100.1234,
            best_bid=101.0,
            best_ask=100.0,
            now=10.0,
        )
        _wait_until(lambda: len(persistence.writes) == 1)
        assert persistence.writes[0]["price"] == 100.1234
        assert persistence.writes[0]["best_bid"] is None
        assert persistence.writes[0]["best_ask"] is None
    finally:
        recorder.stop()


def test_write_failure_is_swallowed_and_counted() -> None:
    persistence = _FakePersistence()
    persistence.fail_next_write = True
    recorder = _started_recorder(
        persistence,
        min_interval_seconds=0.0,
    )
    try:
        assert recorder.record("BTC-USDC", price=100.0, now=1.0)
        _wait_until(
            lambda: recorder.snapshot_health()["write_failures"] == 1
        )
        assert recorder.record("BTC-USDC", price=101.0, now=2.0)
        _wait_until(lambda: len(persistence.writes) == 1)

        health = recorder.snapshot_health()
        assert health["submitted"] == 2
        assert health["written"] == 1
        assert health["write_failures"] == 1
    finally:
        recorder.stop()


def test_bounded_queue_drops_only_telemetry_without_blocking_submitter() -> None:
    persistence = _FakePersistence()
    persistence.block_writes = True
    recorder = _started_recorder(
        persistence,
        min_interval_seconds=0.0,
        queue_maxsize=1,
    )
    try:
        assert recorder.record("BTC-USDC", price=100.0, now=1.0)
        assert persistence.write_entered.wait(timeout=1.0)
        assert recorder.record("ETH-USDC", price=200.0, now=1.0)

        started = time.monotonic()
        assert not recorder.record("SOL-USDC", price=300.0, now=1.0)
        assert time.monotonic() - started < 0.1
        assert recorder.snapshot_health()["queue_dropped"] == 1
    finally:
        persistence.release_write.set()
        recorder.stop()


def test_retention_is_parameterized_and_best_effort() -> None:
    persistence = _FakePersistence()
    recorder = MarketTickRecorder(persistence, retention_days=7)
    assert recorder.sweep_once() == 3
    assert persistence.retention_calls == [7]

    def fail_retention(_retention_days: int) -> int:
        raise RuntimeError("retention unavailable")

    persistence.delete_market_ticks_older_than = fail_retention
    assert recorder.sweep_once() == 0
    assert recorder.snapshot_health()["retention_failures"] == 1


def test_lifecycle_is_idempotent_and_stop_is_sticky() -> None:
    recorder = MarketTickRecorder(_FakePersistence())
    recorder.start()
    recorder.start()
    recorder.stop()
    recorder.stop()

    with pytest.raises(RuntimeError, match="after stop"):
        recorder.start()
    assert not recorder.record("BTC-USDC", 100.0)


def test_constructor_validates_required_and_bounded_inputs() -> None:
    persistence = _FakePersistence()
    with pytest.raises(ValueError):
        MarketTickRecorder(None)
    with pytest.raises(ValueError):
        MarketTickRecorder(persistence, min_interval_seconds=-1)
    with pytest.raises(ValueError):
        MarketTickRecorder(persistence, retention_days=0)
    with pytest.raises(ValueError):
        MarketTickRecorder(persistence, sweep_interval_seconds=0)
    with pytest.raises(ValueError):
        MarketTickRecorder(persistence, queue_maxsize=0)


class _FakeCursor:
    def __init__(
        self,
        executed: list[tuple[str, tuple]],
        metadata_rows: list[tuple[str, str, int]],
    ) -> None:
        self._executed = executed
        self._metadata_rows = metadata_rows
        self.rowcount = 0

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._executed.append((sql, params))
        if sql.strip().upper().startswith("DELETE"):
            self.rowcount = 4

    def fetchall(self) -> list[tuple[str, str, int]]:
        return list(self._metadata_rows)


class _FakeDB:
    def __init__(
        self,
        metadata_rows: list[tuple[str, str, int]] | None = None,
    ) -> None:
        self.executed: list[tuple[str, tuple]] = []
        self.metadata_rows = (
            metadata_rows
            if metadata_rows is not None
            else [
                ("price", "numeric", -1),
                ("best_bid", "numeric", -1),
                ("best_ask", "numeric", -1),
            ]
        )
        self.disconnected = False

    @contextmanager
    def get_cursor(self):
        yield _FakeCursor(self.executed, self.metadata_rows)

    def disconnect(self) -> None:
        self.disconnected = True


def test_database_adapter_requires_independent_storage_factory() -> None:
    db = _FakeDB()
    with pytest.raises(ValueError, match="storage_db_factory"):
        DatabaseMarketDataPersistenceAdapter(
            db,
            storage_db_factory=None,
        )

    adapter = DatabaseMarketDataPersistenceAdapter(
        db,
        storage_db_factory=lambda: db,
    )
    with pytest.raises(RuntimeError, match="independent database connection"):
        adapter.insert_market_tick(
            product_id="BTC-USDC",
            recorded_at=10.0,
            price=100.0,
            best_bid=None,
            best_ask=None,
        )
    assert not db.disconnected


def test_database_adapter_owns_lazy_ddl_insert_and_retention_sql() -> None:
    db = _FakeDB()
    storage_db = _FakeDB()
    adapter = DatabaseMarketDataPersistenceAdapter(
        db,
        storage_db_factory=lambda: storage_db,
    )

    adapter.insert_market_tick(
        product_id="BTC-USDC",
        recorded_at=10.0,
        price=100.0,
        best_bid=99.0,
        best_ask=101.0,
    )
    adapter.insert_market_tick(
        product_id="BTC-USDC",
        recorded_at=11.0,
        price=102.0,
        best_bid=None,
        best_ask=None,
    )
    assert adapter.delete_market_ticks_older_than(7) == 4

    ddl = [
        sql_text
        for sql_text, _ in storage_db.executed
        if "CREATE TABLE" in sql_text
    ]
    inserts = [item for item in db.executed if "INSERT INTO" in item[0]]
    deletes = [item for item in db.executed if "DELETE FROM" in item[0]]
    assert len(ddl) == 1
    assert "NUMERIC(16,2)" not in ddl[0]
    assert "ADD COLUMN IF NOT EXISTS trading_product_id" in ddl[0]
    assert "ALTER COLUMN" not in "\n".join(
        sql_text for sql_text, _ in storage_db.executed
    )
    assert storage_db.disconnected
    assert len(inserts) == 2
    assert inserts[0][1] == (
        "BTC-USDC",
        "BTC-USDC",
        datetime.fromtimestamp(10.0, timezone.utc).replace(tzinfo=None),
        100.0,
        99.0,
        101.0,
    )
    assert "AT TIME ZONE 'UTC'" in deletes[0][0]
    assert deletes[0][1] == ("7",)


def test_database_adapter_conditionally_removes_legacy_numeric_typmods() -> None:
    db = _FakeDB()
    legacy_numeric_typmod = ((16 << 16) | 2) + 4
    storage_db = _FakeDB([
        ("price", "numeric", legacy_numeric_typmod),
        ("best_bid", "numeric", legacy_numeric_typmod),
        ("best_ask", "numeric", legacy_numeric_typmod),
    ])
    adapter = DatabaseMarketDataPersistenceAdapter(
        db,
        storage_db_factory=lambda: storage_db,
    )

    adapter.insert_market_tick(
        product_id="NER-20DEC30-CDE",
        recorded_at=10.0,
        price=0.1234,
        best_bid=0.1233,
        best_ask=0.1235,
    )
    adapter.insert_market_tick(
        product_id="NER-20DEC30-CDE",
        recorded_at=11.0,
        price=0.1235,
        best_bid=None,
        best_ask=None,
    )

    alters = [
        sql_text
        for sql_text, _ in storage_db.executed
        if "ALTER COLUMN" in sql_text
    ]
    assert len(alters) == 1
    assert alters[0].count("ALTER COLUMN") == 3
    assert len([
        sql_text
        for sql_text, _ in storage_db.executed
        if "CREATE TABLE" in sql_text
    ]) == 1
    assert storage_db.disconnected


def test_database_adapter_rejects_incompatible_market_tick_schema() -> None:
    db = _FakeDB()
    storage_db = _FakeDB([
        ("price", "numeric", -1),
        ("best_bid", "numeric", -1),
    ])
    adapter = DatabaseMarketDataPersistenceAdapter(
        db,
        storage_db_factory=lambda: storage_db,
    )

    with pytest.raises(RuntimeError, match="schema is incomplete"):
        adapter.insert_market_tick(
            product_id="BTC-USDC",
            recorded_at=10.0,
            price=100.0,
            best_bid=99.0,
            best_ask=101.0,
        )

    assert not any("INSERT INTO" in sql_text for sql_text, _ in db.executed)
    assert storage_db.disconnected


def test_database_adapter_serializes_storage_preparation() -> None:
    class _BlockingStorageDB(_FakeDB):
        def __init__(self) -> None:
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()

        @contextmanager
        def get_cursor(self):
            self.entered.set()
            assert self.release.wait(timeout=1.0)
            yield _FakeCursor(self.executed, self.metadata_rows)

    db = _FakeDB()
    storage_db = _BlockingStorageDB()
    factory_calls = 0
    factory_lock = threading.Lock()

    def storage_db_factory():
        nonlocal factory_calls
        with factory_lock:
            factory_calls += 1
        return storage_db

    adapter = DatabaseMarketDataPersistenceAdapter(
        db,
        storage_db_factory=storage_db_factory,
    )
    errors: list[Exception] = []

    def insert(recorded_at: float) -> None:
        try:
            adapter.insert_market_tick(
                product_id="BTC-USDC",
                recorded_at=recorded_at,
                price=100.0,
                best_bid=None,
                best_ask=None,
            )
        except Exception as exc:
            errors.append(exc)

    first = threading.Thread(target=insert, args=(10.0,))
    second = threading.Thread(target=insert, args=(11.0,))
    first.start()
    assert storage_db.entered.wait(timeout=1.0)
    second.start()
    storage_db.release.set()
    first.join(timeout=1.0)
    second.join(timeout=1.0)

    assert not first.is_alive()
    assert not second.is_alive()
    assert errors == []
    assert factory_calls == 1
    assert len([item for item in db.executed if "INSERT INTO" in item[0]]) == 2


def test_history_read_waits_for_concurrent_retention_storage_preparation() -> None:
    class _BlockingStorageDB(_FakeDB):
        def __init__(self) -> None:
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()

        @contextmanager
        def get_cursor(self):
            self.entered.set()
            assert self.release.wait(timeout=1.0)
            yield _FakeCursor(self.executed, self.metadata_rows)

    class _HistoryDB:
        def __init__(self) -> None:
            self.queried = threading.Event()
            self.disconnected = False

        def execute_query(self, _sql, _params):
            self.queried.set()
            return []

        def disconnect(self) -> None:
            self.disconnected = True

    db = _FakeDB()
    storage_db = _BlockingStorageDB()
    history_db = _HistoryDB()
    factory_calls = 0
    factory_lock = threading.Lock()

    def storage_db_factory():
        nonlocal factory_calls
        with factory_lock:
            factory_calls += 1
        return storage_db

    adapter = DatabaseMarketDataPersistenceAdapter(
        db,
        history_db_factory=lambda: history_db,
        storage_db_factory=storage_db_factory,
    )
    errors: list[Exception] = []
    read_started = threading.Event()

    def retain() -> None:
        try:
            adapter.delete_market_ticks_older_than(7)
        except Exception as exc:
            errors.append(exc)

    def load() -> None:
        read_started.set()
        try:
            adapter.load_recent_market_ticks(60)
        except Exception as exc:
            errors.append(exc)

    retention = threading.Thread(target=retain)
    history = threading.Thread(target=load)
    retention.start()
    assert storage_db.entered.wait(timeout=1.0)
    history.start()
    assert read_started.wait(timeout=1.0)
    assert not history_db.queried.wait(timeout=0.05)
    storage_db.release.set()
    retention.join(timeout=1.0)
    history.join(timeout=1.0)

    assert not retention.is_alive()
    assert not history.is_alive()
    assert errors == []
    assert factory_calls == 1
    assert history_db.queried.is_set()
    assert history_db.disconnected
    assert len([item for item in db.executed if "DELETE FROM" in item[0]]) == 1


def test_database_adapter_warm_load_uses_and_closes_fresh_connection() -> None:
    rows = [
        {
            "product_id": "BTC-USDC",
            "ts": datetime.utcfromtimestamp(10.0),
            "price": 100.0,
        }
    ]

    class _HistoryDB:
        def __init__(self) -> None:
            self.disconnected = False
            self.queries = []

        def execute_query(self, sql, params):
            self.queries.append((sql, params))
            return rows

        def disconnect(self) -> None:
            self.disconnected = True

    history = _HistoryDB()
    storage_db = _FakeDB()
    adapter = DatabaseMarketDataPersistenceAdapter(
        _FakeDB(),
        history_db_factory=lambda: history,
        storage_db_factory=lambda: storage_db,
    )

    assert adapter.load_recent_market_ticks(60) == rows
    assert len([
        sql_text
        for sql_text, _ in storage_db.executed
        if "CREATE TABLE" in sql_text
    ]) == 1
    assert storage_db.disconnected
    assert "AT TIME ZONE 'UTC'" in history.queries[0][0]
    assert history.queries[0][1] == ("60",)
    assert history.disconnected


@pytest.fixture
def isolated_market_tick_schema(monkeypatch):
    schema_name = f"market_tick_precision_{uuid.uuid4().hex}"
    admin_db = PostgresDB()
    try:
        with admin_db.get_cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name))
            )
        monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema_name}")
        yield
    finally:
        with admin_db.get_cursor() as cursor:
            cursor.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema_name)
                )
            )
        admin_db.disconnect()


def test_history_read_prepares_absent_market_tick_storage(
    isolated_market_tick_schema,
) -> None:
    live_db = PostgresDB()
    adapter = DatabaseMarketDataPersistenceAdapter(live_db)
    try:
        assert adapter.load_recent_market_ticks(60) == []
        tables = live_db.execute_query(
            """
            SELECT tablename
              FROM pg_catalog.pg_tables
             WHERE schemaname = current_schema()
               AND tablename = 'market_tick'
            """
        )
    finally:
        live_db.disconnect()

    assert tables == [{"tablename": "market_tick"}]


def test_database_adapter_preserves_rounded_history_and_new_precision(
    isolated_market_tick_schema,
) -> None:
    seed_db = PostgresDB()
    with seed_db.get_cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE market_tick (
                id BIGSERIAL PRIMARY KEY,
                product_id VARCHAR(32) NOT NULL,
                ts TIMESTAMP NOT NULL,
                price NUMERIC(16,2),
                best_bid NUMERIC(16,2),
                best_ask NUMERIC(16,2)
            )
            """
        )
        cursor.execute(
            """
            INSERT INTO market_tick
                (product_id, ts, price, best_bid, best_ask)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                "NER-20DEC30-CDE",
                datetime.fromtimestamp(9.0, timezone.utc).replace(tzinfo=None),
                Decimal("0.1234"),
                Decimal("0.1233"),
                Decimal("0.1235"),
            ),
        )
    seed_db.disconnect()

    live_db = PostgresDB()
    adapter = DatabaseMarketDataPersistenceAdapter(live_db)
    adapter.insert_market_tick(
        product_id="NER-20DEC30-CDE",
        recorded_at=10.0,
        price=0.1234,
        best_bid=0.1233,
        best_ask=0.1235,
    )

    reader = PostgresDB()
    try:
        metadata = reader.execute_query(
            """
            SELECT attribute.attname, attribute.atttypmod
              FROM pg_catalog.pg_attribute AS attribute
              JOIN pg_catalog.pg_class AS relation
                ON relation.oid = attribute.attrelid
              JOIN pg_catalog.pg_namespace AS namespace
                ON namespace.oid = relation.relnamespace
             WHERE namespace.nspname = current_schema()
               AND relation.relname = 'market_tick'
               AND attribute.attname = ANY(%s)
             ORDER BY attribute.attname
            """,
            (["price", "best_bid", "best_ask"],),
        )
        rows = reader.execute_query(
            """
            SELECT product_id, trading_product_id, price, best_bid, best_ask
              FROM market_tick
             ORDER BY id
            """
        )
    finally:
        reader.disconnect()
        live_db.disconnect()

    assert metadata == [
        {"attname": "best_ask", "atttypmod": -1},
        {"attname": "best_bid", "atttypmod": -1},
        {"attname": "price", "atttypmod": -1},
    ]
    assert rows == [
        {
            "product_id": "NER-20DEC30-CDE",
            "trading_product_id": None,
            "price": Decimal("0.12"),
            "best_bid": Decimal("0.12"),
            "best_ask": Decimal("0.12"),
        },
        {
            "product_id": "NER-20DEC30-CDE",
            "trading_product_id": "NER-20DEC30-CDE",
            "price": Decimal("0.1234"),
            "best_bid": Decimal("0.1233"),
            "best_ask": Decimal("0.1235"),
        },
    ]
