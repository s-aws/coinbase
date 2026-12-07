"""Lifecycle and ownership contracts for the public market-data component."""

from __future__ import annotations

import json

from unittest.mock import Mock, call

import pytest

import business.public_market_data as public_market_data_module
from business.public_market_data import PublicMarketDataComponent
from core.enums import (
    MarketContinuityCause,
    PublicFeedReplicaPhase,
    PublicTickerQuoteFault,
    PublicTickerStructureFault,
    TickerPublicationDisposition,
)
from core.exceptions import WebSocketConnectionError
from external.websocket_connection import run_websocket_connection


pytestmark = pytest.mark.regression


def _component(
    *,
    recorder: Mock | None = None,
    tracker: Mock | None = None,
    warm_loader: Mock | None = None,
    trading_product_resolver=None,
    product_ids=("BTC-USDC",),
) -> PublicMarketDataComponent:
    tick_recorder = recorder or Mock(name="market_tick_recorder")
    metrics_tracker = tracker or Mock(name="market_metrics_tracker")
    if tracker is None:
        metrics_tracker.snapshot.return_value = {
            "BTC-USDC": {"price": 100.0}
        }
    return PublicMarketDataComponent(
        product_ids=product_ids,
        public_channels=("heartbeats", "ticker"),
        websocket_client_builder=Mock(name="public_client_builder"),
        websocket_connection_runner=Mock(name="connection_runner"),
        strategy_sink=Mock(name="strategy_sink"),
        projection_sink=Mock(name="projection_sink"),
        trading_product_resolver=(
            trading_product_resolver or (lambda product_id: product_id)
        ),
        volume_signal_writer=Mock(name="volume_signal_writer"),
        market_tick_recorder=tick_recorder,
        market_metrics_tracker=metrics_tracker,
        market_metrics_warm_loader=warm_loader,
    )


def test_start_launches_owned_workers_and_public_fanout() -> None:
    recorder = Mock(name="market_tick_recorder")
    warm_loader = Mock(name="warm_loader", return_value=7)
    component = _component(recorder=recorder, warm_loader=warm_loader)
    started = []
    component._start_owned_thread = (
        lambda **kwargs: started.append(kwargs)
    )

    component.start()

    recorder.start.assert_called_once_with()
    assert component.snapshot_health()["started"] is True
    assert [item["name"] for item in started] == [
        "market-metrics-warmload",
        "heartbeats_worker",
        "ticker_worker",
        "public_feed_health_watchdog",
        "public_websocket_thread_0",
        "public_websocket_thread_1",
        "public_websocket_thread_2",
    ]
    assert [
        item["target"].args
        for item in started[-3:]
    ] == [(0,), (1,), (2,)]
    started[0]["target"]()
    warm_loader.assert_called_once_with()

    with pytest.raises(RuntimeError, match="already been attempted"):
        component.start()


def test_recorder_start_failure_is_telemetry_only() -> None:
    recorder = Mock(name="market_tick_recorder")
    recorder.start.side_effect = RuntimeError("database unavailable")
    component = _component(recorder=recorder)
    component.log_message = Mock(name="log_message")
    component._start_owned_thread = Mock(name="start_owned_thread")

    component.start()

    assert component.snapshot_health()["started"] is True
    component.log_message.assert_called_once()
    assert "recorder failed to start" in component.log_message.call_args.args[1]


def test_stop_before_start_is_sticky_and_refuses_activation() -> None:
    recorder = Mock(name="market_tick_recorder")
    component = _component(recorder=recorder)

    component.stop()

    recorder.stop.assert_called_once_with()
    with pytest.raises(RuntimeError, match="refused after stop"):
        component.start()


def test_stop_retries_recorder_cleanup() -> None:
    recorder = Mock(name="market_tick_recorder")
    recorder.stop.side_effect = [RuntimeError("first stop failed"), None]
    component = _component(recorder=recorder)

    component.stop()
    component.stop()

    assert component.snapshot_health()["stopping"] is True
    assert recorder.stop.call_count == 2


def test_required_worker_activation_failure_stops_partial_component() -> None:
    recorder = Mock(name="market_tick_recorder")
    component = _component(recorder=recorder)
    component._start_owned_thread = Mock(
        side_effect=RuntimeError("thread start failed")
    )

    with pytest.raises(RuntimeError, match="thread start failed"):
        component.start()

    assert component.snapshot_health()["stopping"] is True
    recorder.stop.assert_called_once_with()


def test_metrics_and_health_are_detached_component_reads() -> None:
    recorder = Mock(name="market_tick_recorder")
    recorder.snapshot_health.return_value = {
        "started": True,
        "queue_depth": 2,
    }
    tracker = Mock(name="market_metrics_tracker")
    expected_metrics = {"BTC-USDC": {"price": 100.0}}
    tracker.snapshot.return_value = expected_metrics
    component = _component(recorder=recorder, tracker=tracker)

    assert component.snapshot_metrics() is expected_metrics
    health = component.snapshot_health()
    assert health["configured_connections"] == 3
    assert health["queues"] == {
        "heartbeats": {"depth": 0, "capacity": 10_000},
        "ticker": {"depth": 0, "capacity": 10_000},
    }
    assert health["recorder"] == {
        "started": True,
        "queue_depth": 2,
    }
    assert health["deduplication"] == {
        "window_seconds": 0.25,
        "max_active_cohorts": 10_000,
        "active_cohorts": 0,
        "active_payload_keys": 0,
        "admitted_occurrences": 0,
        "suppressed_replica_copies": 0,
        "expired_cohorts": 0,
        "capacity_evictions": 0,
        "fail_open_admissions": 0,
        "max_matched_replica_delay_seconds": 0.0,
    }
    assert health["replica_health"]["configured_replicas"] == 3
    assert health["replica_health"]["opened_replicas"] == 0
    assert health["continuity"] == {
        "enabled": True,
        "blind_after_seconds": 3.0,
        "armed": False,
        "last_evidence_age_seconds": None,
        "last_replica_id": None,
        "last_channel": None,
        "blind_interval_count": 0,
        "monotonic_regression_count": 0,
        "observation_failure_count": 0,
        "pending_boundary": None,
    }
    assert health["ticker_numeric_admission"] == {
        "invalid_field_counts": {
            "price": 0,
            "best_bid": 0,
            "best_ask": 0,
            "volume_24_h": 0,
        },
        "invalid_field_total": 0,
    }
    assert health["ticker_quote_admission"] == {
        "fault_counts": {
            PublicTickerQuoteFault.CROSSED_BID_ASK.value: 0,
        },
        "fault_total": 0,
    }
    assert health["ticker_structure_admission"] == {
        "fault_counts": {
            fault.value: 0 for fault in PublicTickerStructureFault
        },
        "fault_total": 0,
    }
    assert [
        replica["replica_id"]
        for replica in health["replica_health"]["replicas"]
    ] == [0, 1, 2]


def test_ticker_numeric_admission_preserves_valid_price_and_sanitizes_optional_fields(
    monkeypatch,
) -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    component._strategy_sink.publish_ticker_update.return_value = (
        TickerPublicationDisposition.ACCEPTED
    )
    monkeypatch.setattr(public_market_data_module, "monotonic", lambda: 4.5)
    ticker = {
        "product_id": "BTC-USDC",
        "price": "100.25",
        "best_bid": "Infinity",
        "best_ask": "not-a-number",
        "volume_24_h": True,
    }

    component._process_ticker_event({"type": "update", "tickers": [ticker]})

    sanitized = (
        component._strategy_sink.publish_ticker_update.call_args.args[1]
    )
    assert sanitized == {
        "product_id": "BTC-USDC",
        "price": "100.25",
        "best_bid": 0.0,
        "best_ask": 0.0,
        "volume_24_h": 0.0,
    }
    assert sanitized == component.snapshot_latest_tickers()["BTC-USDC"]
    component._strategy_sink.process_due_anchor_repricing.assert_called_once_with(
        "BTC-USDC",
        sanitized,
        event_time=None,
        received_monotonic=4.5,
    )
    component._projection_sink.publish_ticker.assert_called_once_with(
        "BTC-USDC",
        100.25,
        cb_time=None,
        source_product_id="BTC-USDC",
    )
    component._projection_sink.record_spread.assert_not_called()
    component._market_tick_recorder.record.assert_called_once_with(
        product_id="BTC-USDC",
        trading_product_id="BTC-USDC",
        price=100.25,
        best_bid=None,
        best_ask=None,
    )
    component._market_metrics_tracker.record.assert_called_once_with(
        product_id="BTC-USDC",
        price=100.25,
    )
    component._volume_signal_writer.assert_called_once_with("BTC-USDC", 0.0)
    component._strategy_sink.publish_market_continuity_boundary.assert_not_called()
    assert component.snapshot_health()["ticker_numeric_admission"] == {
        "invalid_field_counts": {
            "price": 0,
            "best_bid": 1,
            "best_ask": 1,
            "volume_24_h": 1,
        },
        "invalid_field_total": 3,
    }
    warning_calls = [
        call
        for call in component.log_message.call_args_list
        if call.args[0] == "warning"
    ]
    assert len(warning_calls) == 1
    assert warning_calls[0].args[1]["fields"] == [
        "best_bid",
        "best_ask",
        "volume_24_h",
    ]


def test_crossed_quote_becomes_unavailable_without_losing_valid_siblings(
    monkeypatch,
) -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    component._strategy_sink.publish_ticker_update.return_value = (
        TickerPublicationDisposition.ACCEPTED
    )
    monkeypatch.setattr(public_market_data_module, "monotonic", lambda: 6.0)
    ticker = {
        "product_id": "BTC-USDC",
        "price": "100.25",
        "best_bid": "101",
        "best_ask": "100",
        "volume_24_h": "1440",
    }

    component._process_ticker_event({"type": "update", "tickers": [ticker]})

    sanitized = (
        component._strategy_sink.publish_ticker_update.call_args.args[1]
    )
    assert sanitized == {
        "product_id": "BTC-USDC",
        "price": "100.25",
        "best_bid": 0.0,
        "best_ask": 0.0,
        "volume_24_h": "1440",
    }
    assert ticker["best_bid"] == "101"
    assert ticker["best_ask"] == "100"
    assert component.snapshot_latest_tickers()["BTC-USDC"] == sanitized
    component._projection_sink.publish_ticker.assert_called_once_with(
        "BTC-USDC",
        100.25,
        cb_time=None,
        source_product_id="BTC-USDC",
    )
    component._projection_sink.record_spread.assert_not_called()
    component._market_tick_recorder.record.assert_called_once_with(
        product_id="BTC-USDC",
        trading_product_id="BTC-USDC",
        price=100.25,
        best_bid=None,
        best_ask=None,
    )
    component._market_metrics_tracker.record.assert_called_once_with(
        product_id="BTC-USDC",
        price=100.25,
    )
    component._volume_signal_writer.assert_called_once_with(
        "BTC-USDC",
        1440.0,
    )
    component._strategy_sink.process_due_anchor_repricing.assert_called_once_with(
        "BTC-USDC",
        sanitized,
        event_time=None,
        received_monotonic=6.0,
    )
    component._strategy_sink.publish_market_continuity_boundary.assert_not_called()
    assert component.snapshot_health()["ticker_numeric_admission"][
        "invalid_field_total"
    ] == 0
    assert component.snapshot_health()["ticker_quote_admission"] == {
        "fault_counts": {
            PublicTickerQuoteFault.CROSSED_BID_ASK.value: 1,
        },
        "fault_total": 1,
    }


def test_locked_quote_remains_usable_zero_spread() -> None:
    component = _component()
    component._strategy_sink.publish_ticker_update.return_value = (
        TickerPublicationDisposition.ACCEPTED
    )
    ticker = {
        "product_id": "BTC-USDC",
        "price": "100",
        "best_bid": "100",
        "best_ask": "100",
        "volume_24_h": "1440",
    }

    component._process_ticker_event({"type": "update", "tickers": [ticker]})

    component._strategy_sink.publish_ticker_update.assert_called_once_with(
        "BTC-USDC",
        ticker,
        event_time=None,
    )
    component._projection_sink.record_spread.assert_called_once_with(
        "BTC-USDC",
        100.0,
        100.0,
        source_product_id="BTC-USDC",
    )
    component._market_tick_recorder.record.assert_called_once_with(
        product_id="BTC-USDC",
        trading_product_id="BTC-USDC",
        price=100.0,
        best_bid=100.0,
        best_ask=100.0,
    )
    assert component.snapshot_health()["ticker_quote_admission"][
        "fault_total"
    ] == 0


def test_crossed_quote_diagnostics_count_repeats_but_warn_once() -> None:
    component = _component()
    component.log_message = Mock(
        name="log_message",
        side_effect=RuntimeError("diagnostic sink unavailable"),
    )
    fault = PublicTickerQuoteFault.CROSSED_BID_ASK

    component._record_ticker_quote_faults("BTC-USDC", (fault,))
    component._record_ticker_quote_faults("BTC-USDC", (fault,))

    assert component.log_message.call_count == 1
    assert component.snapshot_health()["ticker_quote_admission"] == {
        "fault_counts": {fault.value: 2},
        "fault_total": 2,
    }


def test_non_identity_route_keeps_source_provenance_and_targets_effects() -> None:
    component = _component(
        trading_product_resolver=lambda product_id: {
            "BTC-USD": "BTC-USDC",
        }.get(product_id, product_id)
    )
    component._strategy_sink.publish_ticker_update.return_value = (
        TickerPublicationDisposition.ACCEPTED
    )
    ticker = {
        "product_id": "BTC-USD",
        "price": "100.25",
        "best_bid": "100",
        "best_ask": "100.5",
        "volume_24_h": "1440",
    }

    component._process_ticker_event({"type": "update", "tickers": [ticker]})

    component._strategy_sink.publish_ticker_update.assert_called_once_with(
        "BTC-USD",
        ticker,
        event_time=None,
    )
    component._projection_sink.publish_ticker.assert_called_once_with(
        "BTC-USDC",
        100.25,
        cb_time=None,
        source_product_id="BTC-USD",
    )
    component._projection_sink.record_spread.assert_called_once_with(
        "BTC-USDC",
        100.0,
        100.5,
        source_product_id="BTC-USD",
    )
    component._market_tick_recorder.record.assert_called_once_with(
        product_id="BTC-USD",
        trading_product_id="BTC-USDC",
        price=100.25,
        best_bid=100.0,
        best_ask=100.5,
    )
    component._market_metrics_tracker.record.assert_called_once_with(
        product_id="BTC-USDC",
        price=100.25,
    )
    component._volume_signal_writer.assert_called_once_with(
        "BTC-USDC",
        1440.0,
    )
    anchor_call = component._strategy_sink.process_due_anchor_repricing.call_args
    assert anchor_call.args == ("BTC-USD", ticker)
    assert anchor_call.kwargs["event_time"] is None
    assert isinstance(anchor_call.kwargs["received_monotonic"], float)


def test_ticker_numeric_diagnostics_count_repeats_but_warn_once() -> None:
    component = _component()
    component.log_message = Mock(
        name="log_message",
        side_effect=RuntimeError("diagnostic sink unavailable"),
    )

    component._record_invalid_ticker_numeric_fields(
        "BTC-USDC",
        ("price", "best_bid"),
    )
    component._record_invalid_ticker_numeric_fields(
        "BTC-USDC",
        ("price",),
    )

    assert component.log_message.call_count == 1
    assert component.snapshot_health()["ticker_numeric_admission"] == {
        "invalid_field_counts": {
            "price": 2,
            "best_bid": 1,
            "best_ask": 0,
            "volume_24_h": 0,
        },
        "invalid_field_total": 3,
    }


def test_invalid_price_becomes_unknown_without_discarding_valid_quote_evidence(
    monkeypatch,
) -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    component._strategy_sink.publish_ticker_update.return_value = (
        TickerPublicationDisposition.ACCEPTED
    )
    monkeypatch.setattr(public_market_data_module, "monotonic", lambda: 8.0)

    component._process_ticker_event({
        "type": "update",
        "tickers": [{
            "product_id": "BTC-USDC",
            "price": "1e999",
            "best_bid": "99",
            "best_ask": "101",
            "volume_24_h": "1440",
        }],
    })

    sanitized = (
        component._strategy_sink.publish_ticker_update.call_args.args[1]
    )
    assert sanitized["price"] == 0.0
    component._projection_sink.publish_ticker.assert_not_called()
    component._projection_sink.record_spread.assert_called_once_with(
        "BTC-USDC",
        99.0,
        101.0,
        source_product_id="BTC-USDC",
    )
    component._market_tick_recorder.record.assert_not_called()
    component._market_metrics_tracker.record.assert_not_called()
    component._volume_signal_writer.assert_called_once_with(
        "BTC-USDC",
        1440.0,
    )
    component._strategy_sink.process_due_anchor_repricing.assert_called_once_with(
        "BTC-USDC",
        sanitized,
        event_time=None,
        received_monotonic=8.0,
    )
    component._strategy_sink.publish_market_continuity_boundary.assert_not_called()


def test_ticker_worker_continues_after_malformed_numeric_evidence() -> None:
    component = _component()
    component._worker_queue_poll_seconds = 0.01
    component.log_message = Mock(name="log_message")
    component._strategy_sink.publish_ticker_update.return_value = (
        TickerPublicationDisposition.ACCEPTED
    )

    def stop_after_valid_ticker(product_id, *_args, **_kwargs):
        if product_id == "ETH-USD":
            component._shutdown_event.set()

    component._strategy_sink.process_due_anchor_repricing.side_effect = (
        stop_after_valid_ticker
    )
    component.event_queue["ticker"].put_nowait({
        "type": "update",
        "tickers": [{
            "product_id": "BTC-USDC",
            "price": "not-a-number",
            "best_bid": "NaN",
            "best_ask": "Infinity",
            "volume_24_h": 10**400,
        }],
    })
    component.event_queue["ticker"].put_nowait({
        "type": "update",
        "tickers": [{
            "product_id": "ETH-USD",
            "price": "200",
            "best_bid": "199",
            "best_ask": "201",
            "volume_24_h": "2880",
        }],
    })

    component.generate_process_event_worker("ticker")()

    published = component._strategy_sink.publish_ticker_update.call_args_list
    assert [call.args[0] for call in published] == ["BTC-USDC", "ETH-USD"]
    assert published[0].args[1]["price"] == 0.0
    assert published[1].args[1]["price"] == "200"
    assert component.event_queue["ticker"].unfinished_tasks == 0


@pytest.mark.parametrize(
    ("event", "expected_fault"),
    (
        ("not-an-event", PublicTickerStructureFault.INVALID_EVENT),
        (
            {"type": "update"},
            PublicTickerStructureFault.INVALID_TICKERS_CONTAINER,
        ),
        (
            {"type": "update", "tickers": ["not-a-row"]},
            PublicTickerStructureFault.INVALID_TICKER_ROW,
        ),
        (
            {"type": "update", "tickers": [{"price": "100"}]},
            PublicTickerStructureFault.INVALID_PRODUCT_ID,
        ),
        (
            {
                "type": "update",
                "tickers": [{"product_id": "ETH-USDC", "price": "100"}],
            },
            PublicTickerStructureFault.UNCONFIGURED_PRODUCT_ID,
        ),
    ),
)
def test_ticker_structure_admission_rejects_unsafe_worker_values(
    event,
    expected_fault,
) -> None:
    component = _component()

    admitted = component._admit_ticker_event_structure(event)

    assert admitted.payload["tickers"] == []
    assert admitted.faults == (expected_fault,)
    assert admitted.usable_for_continuity is False


def test_ticker_structure_admission_preserves_valid_siblings_before_effects(
    monkeypatch,
) -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    component._strategy_sink.publish_ticker_update.return_value = (
        TickerPublicationDisposition.ACCEPTED
    )
    monkeypatch.setattr(public_market_data_module, "monotonic", lambda: 7.0)
    valid_ticker = {
        "product_id": "BTC-USDC",
        "price": "100",
        "best_bid": "99",
        "best_ask": "101",
    }

    component.on_message(
        json.dumps({
            "channel": "ticker",
            "timestamp": "2026-11-30T12:00:00Z",
            "events": [{
                "type": "update",
                "tickers": [
                    "not-a-row",
                    {"price": "90"},
                    {"product_id": "ETH-USDC", "price": "200"},
                    valid_ticker,
                ],
            }],
        }),
        replica_id=0,
        generation=1,
    )

    queued = component.event_queue["ticker"].get_nowait()
    assert queued["tickers"] == [valid_ticker]
    boundary = queued[
        public_market_data_module._MARKET_CONTINUITY_BOUNDARY_KEY
    ]
    assert boundary.causes == (
        MarketContinuityCause.PUBLIC_TICKER_STRUCTURE_INVALID,
    )
    assert boundary.affected_product_ids == ("BTC-USDC",)
    assert boundary.discarded_event_counts == ()

    component._process_ticker_event(queued)

    method_names = [call[0] for call in component._strategy_sink.method_calls]
    assert method_names.index("publish_market_continuity_boundary") < (
        method_names.index("publish_ticker_update")
    )
    component._strategy_sink.publish_ticker_update.assert_called_once_with(
        "BTC-USDC",
        valid_ticker,
        event_time="2026-11-30T12:00:00Z",
    )
    assert component.snapshot_latest_tickers() == {"BTC-USDC": valid_ticker}
    assert component.snapshot_health()["ticker_structure_admission"] == {
        "fault_counts": {
            PublicTickerStructureFault.INVALID_EVENTS_CONTAINER.value: 0,
            PublicTickerStructureFault.INVALID_EVENT.value: 0,
            PublicTickerStructureFault.INVALID_TICKERS_CONTAINER.value: 0,
            PublicTickerStructureFault.INVALID_TICKER_ROW.value: 1,
            PublicTickerStructureFault.INVALID_PRODUCT_ID.value: 1,
            PublicTickerStructureFault.UNCONFIGURED_PRODUCT_ID.value: 1,
        },
        "fault_total": 3,
    }


def test_structural_control_events_keep_ticker_worker_alive() -> None:
    component = _component()
    component._worker_queue_poll_seconds = 0.01
    component.log_message = Mock(name="log_message")
    component._strategy_sink.publish_ticker_update.return_value = (
        TickerPublicationDisposition.ACCEPTED
    )

    def stop_after_valid_ticker(product_id, *_args, **_kwargs):
        if product_id == "BTC-USDC":
            component._shutdown_event.set()

    component._strategy_sink.process_due_anchor_repricing.side_effect = (
        stop_after_valid_ticker
    )
    component.on_message(json.dumps({
        "channel": "ticker",
        "events": ["not-an-event", {"type": "update"}],
    }))
    component.on_message(json.dumps({
        "channel": "ticker",
        "events": [{
            "type": "update",
            "tickers": [{
                "product_id": "BTC-USDC",
                "price": "100",
                "best_bid": "99",
                "best_ask": "101",
            }],
        }],
    }))

    component.generate_process_event_worker("ticker")()

    assert (
        component._strategy_sink.publish_market_continuity_boundary.call_count
        == 2
    )
    component._strategy_sink.publish_ticker_update.assert_called_once()
    assert component.event_queue["ticker"].unfinished_tasks == 0


def test_unexpected_ticker_side_effect_failure_remains_loud() -> None:
    component = _component()
    component._strategy_sink.publish_ticker_update.side_effect = RuntimeError(
        "strategy unavailable"
    )
    component.event_queue["ticker"].put_nowait({
        "type": "update",
        "tickers": [{"product_id": "BTC-USDC", "price": "100"}],
    })

    with pytest.raises(RuntimeError, match="strategy unavailable"):
        component.generate_process_event_worker("ticker")()

    assert component.event_queue["ticker"].unfinished_tasks == 0


def test_invalid_ticker_events_container_is_correlated_and_not_liveness(
    monkeypatch,
) -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    monkeypatch.setattr(public_market_data_module, "monotonic", lambda: 10.0)
    message = json.dumps({
        "channel": "ticker",
        "events": {"not": "a-list"},
    })

    component.on_message(message, replica_id=0, generation=1)
    component.on_message(message, replica_id=1, generation=1)

    assert component.event_queue["ticker"].qsize() == 1
    queued = component.event_queue["ticker"].get_nowait()
    assert queued["tickers"] == []
    boundary = queued[
        public_market_data_module._MARKET_CONTINUITY_BOUNDARY_KEY
    ]
    assert boundary.causes == (
        MarketContinuityCause.PUBLIC_TICKER_STRUCTURE_INVALID,
    )
    health = component.snapshot_health()
    assert health["continuity"]["armed"] is False
    assert health["ticker_structure_admission"]["fault_counts"][
        PublicTickerStructureFault.INVALID_EVENTS_CONTAINER.value
    ] == 1
    assert health["deduplication"]["suppressed_replica_copies"] == 1


def test_unconfigured_ticker_identity_resets_every_configured_source() -> None:
    component = _component(product_ids=("BTC-USDC", "SOL-USDC"))
    component.log_message = Mock(name="log_message")

    component.on_message(json.dumps({
        "channel": "ticker",
        "events": [{
            "type": "update",
            "tickers": [{"product_id": "ETH-USDC", "price": "100"}],
        }],
    }))

    queued = component.event_queue["ticker"].get_nowait()
    boundary = queued[
        public_market_data_module._MARKET_CONTINUITY_BOUNDARY_KEY
    ]
    assert queued["tickers"] == []
    assert boundary.affected_product_ids == ("BTC-USDC", "SOL-USDC")
    assert boundary.discarded_event_counts == ()


def test_non_object_envelope_has_no_ticker_attribution() -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    generation = component._public_feed_health.begin_generation(
        0,
        observed_monotonic=1.0,
    )

    component.on_message(
        json.dumps(["ticker", {"events": []}]),
        replica_id=0,
        generation=generation,
    )

    assert component.event_queue["ticker"].empty()
    replica = component.snapshot_health()["replica_health"]["replicas"][0]
    assert replica["invalid_envelope_count"] == 1
    assert component.snapshot_health()["ticker_structure_admission"][
        "fault_total"
    ] == 0


def test_ticker_structure_diagnostics_count_repeats_but_warn_once() -> None:
    component = _component()
    component.log_message = Mock(
        name="log_message",
        side_effect=RuntimeError("diagnostic sink unavailable"),
    )
    fault = PublicTickerStructureFault.INVALID_TICKER_ROW

    component._record_ticker_structure_faults((fault, fault))
    component._record_ticker_structure_faults((fault,))

    assert component.log_message.call_count == 1
    assert component.snapshot_health()["ticker_structure_admission"][
        "fault_counts"
    ][fault.value] == 3


def test_structurally_valid_empty_ticker_lists_remain_no_op_liveness(
    monkeypatch,
) -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    monkeypatch.setattr(public_market_data_module, "monotonic", lambda: 12.0)

    component.on_message(
        json.dumps({"channel": "ticker", "events": []}),
        replica_id=0,
        generation=1,
    )
    component.on_message(
        json.dumps({
            "channel": "ticker",
            "events": [{"type": "update", "tickers": []}],
        }),
        replica_id=0,
        generation=1,
    )

    assert component.snapshot_health()["continuity"]["armed"] is True
    assert component.snapshot_health()["ticker_structure_admission"][
        "fault_total"
    ] == 0
    queued = component.event_queue["ticker"].get_nowait()
    assert queued["tickers"] == []
    assert (
        public_market_data_module._MARKET_CONTINUITY_BOUNDARY_KEY
        not in queued
    )


def test_replica_gap_observation_does_not_change_ticker_admission() -> None:
    component = _component()
    component.log_message = Mock(name="log_message")

    def connection_runner(**callbacks) -> bool:
        callbacks["on_open"]()
        for sequence_num, price in ((10, "100"), (12, "101")):
            callbacks["on_message"](json.dumps({
                "channel": "ticker",
                "timestamp": f"2026-11-29T12:00:0{sequence_num - 10}Z",
                "sequence_num": sequence_num,
                "events": [{
                    "type": "update",
                    "tickers": [{
                        "product_id": "BTC-USDC",
                        "price": price,
                        "best_bid": price,
                        "best_ask": price,
                    }],
                }],
            }))
        component._shutdown_event.set()
        return False

    component._websocket_connection_runner = connection_runner
    component.connect_to_websocket(2)

    assert component.event_queue["ticker"].qsize() == 2
    component._strategy_sink.publish_market_continuity_boundary.assert_not_called()
    replica = component.snapshot_health()["replica_health"]["replicas"][2]
    assert replica["phase"] == PublicFeedReplicaPhase.CLOSED.value
    assert replica["generation"] == 1
    assert replica["last_sequence_num"] == 12
    assert replica["sequence_gap_count"] == 1
    assert replica["sequence_missing_count"] == 1


def test_sdk_owned_reopen_starts_a_new_replica_generation() -> None:
    component = _component()
    component.log_message = Mock(name="log_message")

    def connection_runner(**callbacks) -> bool:
        callbacks["on_open"]()
        callbacks["on_message"](json.dumps({
            "channel": "heartbeats",
            "sequence_num": 900,
            "events": [{"heartbeat_counter": "500"}],
        }))
        callbacks["on_open"]()
        callbacks["on_message"](json.dumps({
            "channel": "heartbeats",
            "sequence_num": 1,
            "events": [{"heartbeat_counter": "1"}],
        }))
        component._shutdown_event.set()
        return False

    component._websocket_connection_runner = connection_runner
    component.connect_to_websocket(1)

    replica = component.snapshot_health()["replica_health"]["replicas"][1]
    assert replica["phase"] == PublicFeedReplicaPhase.CLOSED.value
    assert replica["generation"] == 2
    assert replica["open_count"] == 2
    assert replica["last_sequence_num"] == 1
    assert replica["last_heartbeat_counter"] == 1
    assert replica["sequence_regression_count"] == 0
    assert replica["heartbeat_regression_count"] == 0


def test_public_owner_builds_fresh_client_after_runner_exhaustion(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        public_market_data_module,
        "_PUBLIC_WS_RECONNECT_BASE_SECONDS",
        0,
    )
    monkeypatch.setattr(
        public_market_data_module,
        "_PUBLIC_WS_RECONNECT_MAX_SECONDS",
        0,
    )
    component = _component()
    component.log_message = Mock(name="log_message")
    component._websocket_connection_runner = run_websocket_connection
    first = Mock(name="first_public_wrapper")
    second = Mock(name="second_public_wrapper")
    wrappers = iter((first, second))

    def build_client(*, on_open, on_message):
        del on_message
        wrapper = next(wrappers)
        wrapper.connect.side_effect = on_open
        return wrapper

    component._websocket_client_builder.side_effect = build_client
    first.sleep_with_exception_check.side_effect = WebSocketConnectionError(
        "public retry budget exhausted"
    )
    second.sleep_with_exception_check.side_effect = (
        lambda _duration: component._shutdown_event.set() or True
    )

    component.connect_to_websocket(0)

    assert component._websocket_client_builder.call_count == 2
    first.disconnect.assert_called_once_with()
    second.disconnect.assert_called_once_with()


def test_aggregate_public_blindness_closes_and_fresh_evidence_reopens_gate(
    monkeypatch,
) -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    clock = [1.0]
    monkeypatch.setattr(
        public_market_data_module,
        "monotonic",
        lambda: clock[0],
    )
    generation = component._public_feed_health.begin_generation(
        0,
        observed_monotonic=clock[0],
    )
    heartbeat = json.dumps({
        "channel": "heartbeats",
        "sequence_num": 1,
        "events": [{"heartbeat_counter": "1"}],
    })

    component.on_message(
        heartbeat,
        replica_id=0,
        generation=generation,
    )
    assert component.snapshot_health()["available"] is True

    clock[0] = 5.0
    shutdown_event = Mock(name="shutdown_event")
    shutdown_event.is_set.return_value = False
    shutdown_event.wait.return_value = True
    component._shutdown_event = shutdown_event
    component._monitor_public_feed_health()
    assert component.snapshot_health()["available"] is False

    clock[0] = 6.0
    component.on_message(
        json.dumps({
            "channel": "heartbeats",
            "sequence_num": 2,
            "events": [{"heartbeat_counter": "2"}],
        }),
        replica_id=0,
        generation=generation,
    )
    assert component.snapshot_health()["available"] is True
    assert (
        component._strategy_sink.set_public_market_feed_available.call_args_list
        == [call(False), call(True), call(False), call(True)]
    )


def test_invalid_json_is_observed_without_entering_public_queues() -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    generation = component._public_feed_health.begin_generation(
        0,
        observed_monotonic=1.0,
    )

    component.on_message(
        "{not-json",
        replica_id=0,
        generation=generation,
    )

    assert all(queue.empty() for queue in component.event_queue.values())
    replica = component.snapshot_health()["replica_health"]["replicas"][0]
    assert replica["invalid_envelope_count"] == 1


def test_health_observation_failure_cannot_drop_a_valid_ticker() -> None:
    component = _component()
    component.log_message = Mock(
        name="log_message",
        side_effect=RuntimeError("logging unavailable"),
    )
    component._public_feed_health.observe_envelope = Mock(
        side_effect=RuntimeError("health unavailable")
    )

    component.on_message(
        json.dumps({
            "channel": "ticker",
            "timestamp": "2026-11-29T12:00:00Z",
            "sequence_num": 1,
            "events": [{
                "type": "update",
                "tickers": [{
                    "product_id": "BTC-USDC",
                    "price": "100",
                    "best_bid": "100",
                    "best_ask": "100",
                }],
            }],
        }),
        replica_id=0,
        generation=1,
    )

    assert component.event_queue["ticker"].qsize() == 1
    component.log_message.assert_called_once()


def test_aggregate_blind_interval_is_ordered_before_recovery_ticker(
    monkeypatch,
) -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    clock = [1.0]
    monkeypatch.setattr(
        public_market_data_module,
        "monotonic",
        lambda: clock[0],
    )
    generations = [
        component._public_feed_health.begin_generation(
            replica_id,
            observed_monotonic=0.0,
        )
        for replica_id in range(3)
    ]
    component.on_message(
        json.dumps({
            "channel": "heartbeats",
            "sequence_num": 1,
            "events": [{"heartbeat_counter": "1"}],
        }),
        replica_id=0,
        generation=generations[0],
    )

    clock[0] = 5.5
    component.on_message(
        json.dumps({
            "channel": "ticker",
            "timestamp": "2026-11-29T12:00:05Z",
            "sequence_num": 2,
            "events": [{
                "type": "update",
                "tickers": [{
                    "product_id": "BTC-USDC",
                    "price": "101",
                    "best_bid": "100",
                    "best_ask": "102",
                }],
            }],
        }),
        replica_id=1,
        generation=generations[1],
    )

    queued = component.event_queue["ticker"].get_nowait()
    component._process_ticker_event(queued)

    boundary_call = (
        component._strategy_sink.publish_market_continuity_boundary
    )
    boundary_call.assert_called_once()
    boundary = boundary_call.call_args.args[0]
    assert boundary.causes == (
        MarketContinuityCause.AGGREGATE_PUBLIC_FEED_BLIND_INTERVAL,
    )
    assert boundary.discarded_event_counts == ()
    assert boundary.max_aggregate_blind_seconds == 4.5
    method_names = [call[0] for call in component._strategy_sink.method_calls]
    assert method_names.index("publish_market_continuity_boundary") < (
        method_names.index("publish_ticker_update")
    )


def test_continuity_observer_failure_becomes_fail_closed_boundary() -> None:
    component = _component()
    component.log_message = Mock(name="log_message")
    component._public_feed_continuity.observe_usable_envelope = Mock(
        side_effect=RuntimeError("synthetic observer failure")
    )
    generation = component._public_feed_health.begin_generation(
        0,
        observed_monotonic=0.0,
    )

    component.on_message(
        json.dumps({
            "channel": "ticker",
            "timestamp": "2026-11-29T12:00:00Z",
            "sequence_num": 1,
            "events": [{
                "type": "update",
                "tickers": [{
                    "product_id": "BTC-USDC",
                    "price": "100",
                    "best_bid": "99",
                    "best_ask": "101",
                }],
            }],
        }),
        replica_id=0,
        generation=generation,
    )

    queued = component.event_queue["ticker"].get_nowait()
    component._process_ticker_event(queued)
    boundary = (
        component._strategy_sink.publish_market_continuity_boundary
        .call_args.args[0]
    )
    assert boundary.causes == (
        MarketContinuityCause.PUBLIC_FEED_CONTINUITY_OBSERVER_FAILURE,
    )
    assert boundary.discarded_event_counts == ()
    assert component.snapshot_health()["continuity"][
        "observation_failure_count"
    ] == 1
