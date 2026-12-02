"""Regression coverage for the reset-owned archival candle backfill."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from io import StringIO
import json

import pytest

import __dangerous_delete_all_tables__ as reset_utility
from configuration import ProductConfiguration, RuntimeSettings
from database.market_candle_store import MarketCandle, MarketCandleStore
from genai_tools import backfill_candles


pytestmark = pytest.mark.regression

_CLOCK = 1_800_000_000.0


def _settings(
    *,
    products: tuple[str, ...] = ("BTC-USD",),
    ticker_to_trading: dict[str, str] | None = None,
    api_key: str | None = "key",
    api_secret: str | None = "secret",
) -> RuntimeSettings:
    return RuntimeSettings(
        api_key=api_key,
        api_secret=api_secret,
        products=ProductConfiguration(
            spot_product_ids=products,
            derivatives_product_ids=(),
            metadata={},
            ticker_to_trading=ticker_to_trading or {},
        ),
        dashboard_host="localhost",
        dashboard_port=8765,
        dashboard_state_publish_interval_seconds=0.25,
        order_post_only={},
    )


class _FakeDB:
    host = "db.internal"
    port = 5432
    database = "trading"
    user = "operator"

    def __init__(self) -> None:
        self.disconnected = False
        self.cursor_requested = False

    def get_cursor(self):
        self.cursor_requested = True
        raise AssertionError("fake backfill DB must not be contacted directly")

    def disconnect(self) -> None:
        self.disconnected = True


class _FakeClient:
    def __init__(self, responses) -> None:
        self._responses = responses
        self.calls: list[dict] = []

    def get_candles(self, **request):
        self.calls.append(request)
        if callable(self._responses):
            return self._responses(request, len(self.calls))
        return self._responses


class _FakeStore:
    def __init__(self) -> None:
        self.ensure_calls = 0
        self.upserts: list[tuple[str, tuple[MarketCandle, ...]]] = []
        self.fail_on_upsert: set[int] = set()

    def ensure_storage(self) -> None:
        self.ensure_calls += 1

    def upsert_candles(
        self,
        product_id: str,
        candles: tuple[MarketCandle, ...],
    ) -> int:
        call_number = len(self.upserts) + 1
        self.upserts.append((product_id, candles))
        if call_number in self.fail_on_upsert:
            raise RuntimeError("raw database secret must not escape")
        return len(candles)


def _run(
    argv,
    *,
    settings: RuntimeSettings | None = None,
    client: _FakeClient | None = None,
    db: _FakeDB | None = None,
    store: _FakeStore | None = None,
    client_builder=None,
):
    selected_settings = settings or _settings()
    selected_client = client or _FakeClient([])
    selected_db = db or _FakeDB()
    selected_store = store or _FakeStore()
    stdout = StringIO()
    stderr = StringIO()
    status = backfill_candles.main(
        argv,
        settings_loader=lambda: selected_settings,
        client_builder=(
            client_builder
            if client_builder is not None
            else lambda _key, _secret: selected_client
        ),
        db_factory=lambda: selected_db,
        candle_store_factory=lambda _db: selected_store,
        clock=lambda: _CLOCK,
        stdout=stdout,
        stderr=stderr,
    )
    return (
        status,
        json.loads(stdout.getvalue()),
        stderr.getvalue(),
        selected_client,
        selected_db,
        selected_store,
    )


def test_dry_run_discloses_deduplicated_scope_without_side_effects() -> None:
    def forbidden_client_builder(_key, _secret):
        raise AssertionError("dry-run must not build a Coinbase client")

    status, report, disclosure, client, db, store = _run(
        ["--dry-run", "--hours", "6", "--products", "BTC-USD", "BTC-USD"],
        settings=_settings(api_key=None, api_secret=None),
        client_builder=forbidden_client_builder,
    )

    assert status == 0
    assert report["status"] == "dry_run"
    assert report["summary"] == {
        "requests_planned": 2,
        "requests_completed": 0,
        "candles_received": 0,
        "candles_written": 0,
    }
    assert report["scope"]["products"] == ["BTC-USD"]
    assert report["scope"]["database"] == {
        "host": "db.internal",
        "port": 5432,
        "name": "trading",
        "user": "operator",
    }
    assert disclosure.startswith("scope=")
    assert "secret" not in disclosure
    assert client.calls == []
    assert not db.cursor_requested
    assert db.disconnected
    assert store.ensure_calls == 0


def test_scope_disclosure_precedes_every_external_side_effect() -> None:
    stderr = StringIO()
    events: list[str] = []

    def record_after_disclosure(event: str) -> None:
        assert stderr.getvalue().startswith("scope=")
        events.append(event)

    class _DisclosureCheckingClient(_FakeClient):
        def get_candles(self, **request):
            record_after_disclosure("coinbase_read")
            return super().get_candles(**request)

    class _DisclosureCheckingStore(_FakeStore):
        def ensure_storage(self) -> None:
            record_after_disclosure("storage_prepared")
            super().ensure_storage()

        def upsert_candles(
            self,
            product_id: str,
            candles: tuple[MarketCandle, ...],
        ) -> int:
            record_after_disclosure("database_write")
            return super().upsert_candles(product_id, candles)

    client = _DisclosureCheckingClient([])
    store = _DisclosureCheckingStore()

    def build_client(_key, _secret):
        record_after_disclosure("client_built")
        return client

    def build_store(_db):
        record_after_disclosure("store_built")
        return store

    status = backfill_candles.main(
        ["--hours", "1"],
        settings_loader=_settings,
        client_builder=build_client,
        db_factory=_FakeDB,
        candle_store_factory=build_store,
        clock=lambda: _CLOCK,
        stdout=StringIO(),
        stderr=stderr,
    )

    assert status == 0
    assert events == [
        "client_built",
        "store_built",
        "storage_prepared",
        "coinbase_read",
        "database_write",
    ]


def test_default_scope_uses_public_market_source_products() -> None:
    status, report, _disclosure, client, db, store = _run(
        ["--dry-run", "--hours", "1"],
        settings=_settings(
            products=("BTC-USDC",),
            ticker_to_trading={"BTC-USD": "BTC-USDC"},
            api_key=None,
            api_secret=None,
        ),
    )

    assert status == 0
    assert report["scope"]["products"] == ["BTC-USD"]
    assert client.calls == []
    assert not db.cursor_requested
    assert store.ensure_calls == 0


def test_requests_use_completed_nonoverlapping_minute_windows() -> None:
    status, report, _disclosure, client, _db, store = _run(
        ["--hours", "6"]
    )

    assert status == 0
    assert report["status"] == "complete"
    assert len(client.calls) == 2
    first, second = client.calls
    assert first["start"] % 60 == 0
    assert first["end"] + 1 == second["start"]
    assert second["end"] + 1 == int(_CLOCK)
    assert first["granularity"] == second["granularity"] == "ONE_MINUTE"
    assert store.ensure_calls == 1
    assert len(store.upserts) == 2


def test_valid_candles_are_sorted_and_preserve_exact_decimals() -> None:
    start = int(_CLOCK) - 3600
    raw_candles = [
        {
            "start": str(start + 60),
            "open": "0.0002",
            "high": "0.0004",
            "low": "0.0001",
            "close": "0.0003",
            "volume": "123456789.123456789123456789",
        },
        {
            "start": str(start),
            "open": "1.000000000000000001",
            "high": "1.000000000000000004",
            "low": "1.000000000000000000",
            "close": "1.000000000000000003",
            "volume": "0",
        },
    ]
    store = _FakeStore()
    status, report, _disclosure, _client, _db, _store = _run(
        ["--hours", "1"],
        client=_FakeClient(raw_candles),
        store=store,
    )

    assert status == 0
    assert report["summary"]["candles_received"] == 2
    assert report["summary"]["candles_written"] == 2
    stored = store.upserts[0][1]
    assert [candle.bucket_ts for candle in stored] == sorted(
        candle.bucket_ts for candle in stored
    )
    assert stored[0].open == Decimal("1.000000000000000001")
    assert stored[1].low == Decimal("0.0001")
    assert stored[1].volume == Decimal("123456789.123456789123456789")


@pytest.mark.parametrize(
    ("response", "validation_code"),
    [
        ({"candles": []}, "response_not_list"),
        ([{"start": "0"}], "candle_missing_field"),
        (
            [
                {
                    "start": str(int(_CLOCK) - 3600),
                    "open": "NaN",
                    "high": "1",
                    "low": "1",
                    "close": "1",
                    "volume": "1",
                }
            ],
            "nonfinite_open",
        ),
        (
            [
                {
                    "start": str(int(_CLOCK)),
                    "open": "1",
                    "high": "1",
                    "low": "1",
                    "close": "1",
                    "volume": "1",
                }
            ],
            "start_outside_request",
        ),
        (
            [
                {
                    "start": str(int(_CLOCK) - 3600),
                    "open": "2",
                    "high": "1",
                    "low": "0.5",
                    "close": "1",
                    "volume": "1",
                }
            ],
            "invalid_ohlc_order",
        ),
    ],
)
def test_malformed_batches_are_rejected_without_partial_write(
    response,
    validation_code,
) -> None:
    status, report, _disclosure, _client, _db, store = _run(
        ["--hours", "1"],
        client=_FakeClient(response),
    )

    assert status == 1
    assert report["status"] == "incomplete"
    assert report["findings"][0]["code"] == "candle_batch_rejected"
    assert report["findings"][0]["validation_code"] == validation_code
    assert store.upserts == []


def test_duplicate_candle_start_rejects_the_whole_batch() -> None:
    start = int(_CLOCK) - 3600
    candle = {
        "start": str(start),
        "open": "1",
        "high": "1",
        "low": "1",
        "close": "1",
        "volume": "0",
    }
    status, report, _disclosure, _client, _db, store = _run(
        ["--hours", "1"],
        client=_FakeClient([candle, dict(candle)]),
    )

    assert status == 1
    assert report["findings"][0]["validation_code"] == "duplicate_start"
    assert store.upserts == []


def test_fetch_failure_is_sanitized_and_later_chunk_continues() -> None:
    def responses(_request, call_number):
        if call_number == 1:
            raise RuntimeError("credential=do-not-print")
        return []

    status, report, disclosure, client, _db, store = _run(
        ["--hours", "6"],
        client=_FakeClient(responses),
    )

    rendered = json.dumps(report) + disclosure
    assert status == 1
    assert len(client.calls) == 2
    assert len(store.upserts) == 1
    assert report["summary"]["requests_completed"] == 1
    assert report["findings"][0]["code"] == "candle_fetch_failed"
    assert report["findings"][0]["error_type"] == "RuntimeError"
    assert "do-not-print" not in rendered


def test_write_failure_is_sanitized_and_later_chunk_continues() -> None:
    store = _FakeStore()
    store.fail_on_upsert.add(1)
    status, report, disclosure, _client, _db, _store = _run(
        ["--hours", "6"],
        store=store,
    )

    rendered = json.dumps(report) + disclosure
    assert status == 1
    assert len(store.upserts) == 2
    assert report["summary"]["requests_completed"] == 1
    assert report["findings"][0]["code"] == "candle_write_failed"
    assert "raw database secret" not in rendered


def test_storage_preparation_failure_prevents_coinbase_requests() -> None:
    class _BrokenStore(_FakeStore):
        def ensure_storage(self) -> None:
            raise RuntimeError("private DSN")

    status, report, disclosure, client, db, _store = _run(
        ["--hours", "1"],
        store=_BrokenStore(),
    )

    assert status == 1
    assert client.calls == []
    assert db.disconnected
    assert report["findings"][0]["code"] == "candle_storage_preparation_failed"
    assert "private DSN" not in json.dumps(report) + disclosure


@pytest.mark.parametrize("failure_mode", ["raises", "missing"])
def test_client_initialization_failure_prevents_storage_preparation(
    failure_mode: str,
) -> None:
    store = _FakeStore()

    def broken_builder(_key, _secret):
        if failure_mode == "raises":
            raise ValueError("private credential")
        return None

    status, report, disclosure, _client, db, _store = _run(
        ["--hours", "1"],
        store=store,
        client_builder=broken_builder,
    )

    assert status == 1
    assert store.ensure_calls == 0
    assert db.disconnected
    assert report["findings"][0]["code"] == "coinbase_client_initialization_failed"
    assert "private credential" not in json.dumps(report) + disclosure


def test_missing_credentials_fail_before_client_or_database_construction() -> None:
    client_built = False
    db_built = False

    def client_builder(_key, _secret):
        nonlocal client_built
        client_built = True

    def db_factory():
        nonlocal db_built
        db_built = True

    stdout = StringIO()
    status = backfill_candles.main(
        ["--hours", "1"],
        settings_loader=lambda: _settings(api_key=None, api_secret=None),
        client_builder=client_builder,
        db_factory=db_factory,
        clock=lambda: _CLOCK,
        stdout=stdout,
        stderr=StringIO(),
    )

    assert status == 2
    assert json.loads(stdout.getvalue())["findings"][0]["code"] == (
        "coinbase_credentials_not_configured"
    )
    assert not client_built
    assert not db_built


@pytest.mark.parametrize("hours", ["0", "-1", "nan", "inf"])
def test_invalid_lookback_is_rejected_before_construction(hours: str) -> None:
    with pytest.raises(SystemExit) as exc_info:
        backfill_candles.main(
            ["--hours", hours, "--dry-run"],
            settings_loader=lambda: _settings(),
            db_factory=lambda: pytest.fail("database must not be constructed"),
            clock=lambda: _CLOCK,
            stdout=StringIO(),
            stderr=StringIO(),
        )
    assert exc_info.value.code == 2


@pytest.mark.parametrize("hours", ["5001", "1e999999"])
def test_request_ceiling_is_rejected_before_construction(hours: str) -> None:
    with pytest.raises(SystemExit) as exc_info:
        backfill_candles.main(
            ["--hours", hours, "--dry-run"],
            settings_loader=lambda: _settings(),
            db_factory=lambda: pytest.fail("database must not be constructed"),
            clock=lambda: _CLOCK,
            stdout=StringIO(),
            stderr=StringIO(),
        )
    assert exc_info.value.code == 2


def test_tiny_positive_lookback_rounds_up_to_one_completed_minute() -> None:
    status, report, _disclosure, client, _db, _store = _run(
        ["--hours", "1e-999999999", "--dry-run"]
    )

    assert status == 0
    assert report["scope"]["window"]["completed_minutes"] == 1
    assert report["summary"]["requests_planned"] == 1
    assert client.calls == []


class _RecordingCursor:
    def __init__(self, db) -> None:
        self._db = db

    def execute(self, statement, params=()) -> None:
        self._db.executed.append((statement, params))

    def executemany(self, statement, rows) -> None:
        self._db.executemany_calls.append((statement, list(rows)))


class _RecordingDB:
    def __init__(self) -> None:
        self.executed: list[tuple] = []
        self.executemany_calls: list[tuple] = []

    @contextmanager
    def get_cursor(self):
        yield _RecordingCursor(self)


def _market_candle() -> MarketCandle:
    return MarketCandle(
        bucket_ts=datetime(2026, 1, 1, 0, 0),
        open=Decimal("0.0001"),
        high=Decimal("0.0004"),
        low=Decimal("0.0001"),
        close=Decimal("0.0003"),
        volume=Decimal("123.000000000000000001"),
    )


def test_database_bound_store_widens_once_and_upserts_exact_decimals() -> None:
    db = _RecordingDB()
    store = MarketCandleStore(db)
    candle = _market_candle()

    store.ensure_storage()
    store.ensure_storage()
    assert store.upsert_candles("NER-20DEC30-CDE", [candle]) == 1

    assert len(db.executed) == 1
    ddl = db.executed[0][0]
    assert "ALTER COLUMN open TYPE NUMERIC" in ddl
    assert "NUMERIC(16,2)" not in ddl
    assert len(db.executemany_calls) == 1
    assert db.executemany_calls[0][1][0] == (
        "NER-20DEC30-CDE",
        candle.bucket_ts,
        Decimal("0.0001"),
        Decimal("0.0004"),
        Decimal("0.0001"),
        Decimal("0.0003"),
        Decimal("123.000000000000000001"),
    )


def test_each_database_bound_store_prepares_its_own_target() -> None:
    first_db = _RecordingDB()
    second_db = _RecordingDB()

    MarketCandleStore(first_db).ensure_storage()
    MarketCandleStore(second_db).ensure_storage()

    assert len(first_db.executed) == 1
    assert len(second_db.executed) == 1


def test_reset_reports_and_ignores_nonzero_backfill_status(
    monkeypatch,
    capsys,
) -> None:
    calls = []

    def incomplete(argv):
        calls.append(argv)
        return 1

    monkeypatch.setattr(reset_utility.backfill_candles, "main", incomplete)

    assert reset_utility._run_default_candle_backfill() == 1
    assert calls == [[]]
    assert "Optional candle backfill incomplete" in capsys.readouterr().out


def test_reset_sanitizes_unexpected_backfill_exception(monkeypatch, capsys) -> None:
    def fail(_argv):
        raise RuntimeError("private reset evidence")

    monkeypatch.setattr(reset_utility.backfill_candles, "main", fail)

    assert reset_utility._run_default_candle_backfill() == 1
    output = capsys.readouterr().out
    assert "unexpected RuntimeError" in output
    assert "private reset evidence" not in output


def test_reset_does_not_swallow_operator_interrupt(monkeypatch) -> None:
    def interrupt(_argv):
        raise KeyboardInterrupt

    monkeypatch.setattr(reset_utility.backfill_candles, "main", interrupt)

    with pytest.raises(KeyboardInterrupt):
        reset_utility._run_default_candle_backfill()
