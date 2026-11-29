"""Regression coverage for bounded instance-owned market telemetry."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import threading
import time

import pytest

from business.market_tick_recorder import MarketTickRecorder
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


def test_invalid_inputs_skip_without_persistence() -> None:
    persistence = _FakePersistence()
    recorder = _started_recorder(persistence)
    try:
        assert not recorder.record("", price=100.0)
        assert not recorder.record("BTC-USDC", price=None)
        assert not recorder.record("BTC-USDC", price=0.0)
        assert not recorder.record("BTC-USDC", price=-1.0)
        assert persistence.writes == []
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
    def __init__(self, executed: list[tuple[str, tuple]]) -> None:
        self._executed = executed
        self.rowcount = 0

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._executed.append((sql, params))
        if sql.strip().upper().startswith("DELETE"):
            self.rowcount = 4


class _FakeDB:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple]] = []

    @contextmanager
    def get_cursor(self):
        yield _FakeCursor(self.executed)


def test_database_adapter_owns_lazy_ddl_insert_and_retention_sql() -> None:
    db = _FakeDB()
    adapter = DatabaseMarketDataPersistenceAdapter(db)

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

    ddl = [sql for sql, _ in db.executed if "CREATE TABLE" in sql]
    inserts = [item for item in db.executed if "INSERT INTO" in item[0]]
    deletes = [item for item in db.executed if "DELETE FROM" in item[0]]
    assert len(ddl) == 1
    assert len(inserts) == 2
    assert inserts[0][1] == (
        "BTC-USDC",
        datetime.fromtimestamp(10.0, timezone.utc).replace(tzinfo=None),
        100.0,
        99.0,
        101.0,
    )
    assert "AT TIME ZONE 'UTC'" in deletes[0][0]
    assert deletes[0][1] == ("7",)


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
    adapter = DatabaseMarketDataPersistenceAdapter(
        _FakeDB(),
        history_db_factory=lambda: history,
    )

    assert adapter.load_recent_market_ticks(60) == rows
    assert "AT TIME ZONE 'UTC'" in history.queries[0][0]
    assert history.queries[0][1] == ("60",)
    assert history.disconnected
