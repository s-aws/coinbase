"""Regression guard for redundant public websocket ticker fan-out."""

import json
from queue import Queue
import threading

import business.public_market_data as market_data_module
from business.public_event_correlator import CrossReplicaEventCorrelator
from business.public_market_data import PublicMarketDataComponent
from core.enums import ChannelType


def test_replica_timestamps_do_not_defeat_payload_dedup() -> None:
    engine = PublicMarketDataComponent.__new__(PublicMarketDataComponent)
    engine.product_ids = ("BTC-USD",)
    engine.event_queue = {ChannelType.TICKER.value: Queue(maxsize=3)}
    engine._ticker_ingress_lock = threading.Lock()
    engine._deduplicator = CrossReplicaEventCorrelator()
    engine.log_message = lambda *_args, **_kwargs: None
    engine.build_event_log_payload = (
        lambda event, **details: {"event": event, **details}
    )
    engine.include_debug_fields = lambda **fields: fields
    ticker_event = {
        "type": "update",
        "tickers": [
            {
                "product_id": "BTC-USD",
                "price": "65000",
                "best_bid": "64999",
                "best_ask": "65001",
            }
        ],
    }

    for replica_id, message_timestamp in enumerate(
        (
            "2026-08-27T12:34:56.001Z",
            "2026-08-27T12:34:56.003Z",
        )
    ):
        engine.on_message(
            json.dumps(
                {
                    "channel": ChannelType.TICKER.value,
                    "timestamp": message_timestamp,
                    "events": [ticker_event],
                }
            ),
            replica_id=replica_id,
            generation=1,
        )

    assert engine.event_queue[ChannelType.TICKER.value].qsize() == 1


def test_each_identical_occurrence_survives_three_replica_fanout(
    monkeypatch,
) -> None:
    engine = PublicMarketDataComponent.__new__(PublicMarketDataComponent)
    engine.product_ids = ("BTC-USD",)
    engine.event_queue = {ChannelType.TICKER.value: Queue(maxsize=6)}
    engine._ticker_ingress_lock = threading.Lock()
    engine._deduplicator = CrossReplicaEventCorrelator()
    engine.log_message = lambda *_args, **_kwargs: None
    engine.build_event_log_payload = (
        lambda event, **details: {"event": event, **details}
    )
    engine.include_debug_fields = lambda **fields: fields
    ticker_event = {
        "type": "update",
        "tickers": [{
            "product_id": "BTC-USD",
            "price": "65000",
            "best_bid": "64999",
            "best_ask": "65001",
        }],
    }
    receipt_times = iter((
        10.000,
        10.001,
        10.002,
        10.100,
        10.101,
        10.102,
    ))
    monkeypatch.setattr(
        market_data_module,
        "monotonic",
        lambda: next(receipt_times),
    )

    for occurrence in range(2):
        for replica_id in range(3):
            engine.on_message(
                json.dumps({
                    "channel": ChannelType.TICKER.value,
                    "timestamp": (
                        "2026-08-27T12:34:56."
                        f"{occurrence}{replica_id:02d}Z"
                    ),
                    "events": [ticker_event],
                }),
                replica_id=replica_id,
                generation=1,
            )

    assert engine.event_queue[ChannelType.TICKER.value].qsize() == 2
    health = engine._deduplicator.snapshot()
    assert health["admitted_occurrences"] == 2
    assert health["suppressed_replica_copies"] == 4
