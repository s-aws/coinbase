"""Lifecycle and ownership contracts for the public market-data component."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from business.public_market_data import PublicMarketDataComponent


pytestmark = pytest.mark.regression


def _component(
    *,
    recorder: Mock | None = None,
    tracker: Mock | None = None,
    warm_loader: Mock | None = None,
) -> PublicMarketDataComponent:
    tick_recorder = recorder or Mock(name="market_tick_recorder")
    metrics_tracker = tracker or Mock(name="market_metrics_tracker")
    if tracker is None:
        metrics_tracker.snapshot.return_value = {
            "BTC-USDC": {"price": 100.0}
        }
    return PublicMarketDataComponent(
        product_ids=("BTC-USDC",),
        public_channels=("heartbeats", "ticker"),
        websocket_client_builder=Mock(name="public_client_builder"),
        websocket_connection_runner=Mock(name="connection_runner"),
        strategy_sink=Mock(name="strategy_sink"),
        projection_sink=Mock(name="projection_sink"),
        trading_product_resolver=lambda product_id: product_id,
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
        "rotate_seen_events_buckets_thread",
        "heartbeats_worker",
        "ticker_worker",
        "public_websocket_thread_0",
        "public_websocket_thread_1",
        "public_websocket_thread_2",
    ]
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
