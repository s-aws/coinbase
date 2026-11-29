"""Instance-owned public Coinbase market-data ingestion and processing.

This component owns redundant public connections, raw envelope parsing,
cross-replica payload deduplication, bounded channel queues, ordered ticker
side effects, market metrics, telemetry, and local health.  Authenticated user
events and execution lifecycle remain owned by ``OrderEngine``.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from functools import partial
import json
from queue import Empty, Full, Queue
import threading
from time import monotonic
from typing import Any, Callable, Dict, List, Optional, Sequence

from business.event_processor import EventProcessor
from business.market_data_ports import (
    MarketDataProjectionSink,
    MarketDataStrategySink,
    MarketDataWebSocketClientBuilder,
    MarketDataWebSocketConnectionRunner,
)
from business.market_metrics import MarketMetricsTracker
from business.market_tick_recorder import MarketTickRecorder
from business.public_feed_health import (
    PublicFeedHealthTracker,
    PublicFeedObservation,
)
from calculation.formatter import safe_float
from core.enums import ChannelType, TickerPublicationDisposition
from logging_service import get_logger


_COINBASE_MESSAGE_TIMESTAMP_KEY = "_coinbase_message_timestamp"
_TICKER_CONTINUITY_RESET_COUNTS_KEY = "_ticker_continuity_reset_counts"
_TICKER_RECEIVED_MONOTONIC_KEY = "_ticker_received_monotonic"
_PRIVATE_CHANNELS = frozenset({
    ChannelType.USER.value,
    ChannelType.FUTURES_BALANCE_SUMMARY.value,
})


logger = get_logger("PublicMarketDataComponent")


class PublicMarketDataComponent:
    """Own the complete in-process lifecycle of the public market feed."""

    def __init__(
        self,
        *,
        product_ids: Sequence[str],
        public_channels: Sequence[str],
        websocket_client_builder: MarketDataWebSocketClientBuilder,
        websocket_connection_runner: MarketDataWebSocketConnectionRunner,
        strategy_sink: MarketDataStrategySink,
        projection_sink: MarketDataProjectionSink,
        trading_product_resolver: Callable[[str], str],
        volume_signal_writer: Callable[[str, float], None],
        market_tick_recorder: MarketTickRecorder,
        market_metrics_tracker: MarketMetricsTracker,
        market_metrics_warm_loader: Optional[Callable[[], int]] = None,
        websocket_connection_count: int = 3,
        max_rotate_seen_events_bucket_seconds: int = 60,
        max_seen_event_buckets: int = 3,
        queue_maxsize: int = 10_000,
        heartbeat_stale_after_seconds: float = 5.0,
    ) -> None:
        if websocket_client_builder is None:
            raise ValueError(
                "PublicMarketDataComponent requires a WebSocket client builder"
            )
        if websocket_connection_runner is None:
            raise ValueError(
                "PublicMarketDataComponent requires a WebSocket connection runner"
            )
        if strategy_sink is None:
            raise ValueError("PublicMarketDataComponent requires a strategy sink")
        if projection_sink is None:
            raise ValueError("PublicMarketDataComponent requires a projection sink")
        if trading_product_resolver is None:
            raise ValueError(
                "PublicMarketDataComponent requires a trading-product resolver"
            )
        if volume_signal_writer is None:
            raise ValueError(
                "PublicMarketDataComponent requires a volume-signal writer"
            )
        if market_tick_recorder is None:
            raise ValueError("PublicMarketDataComponent requires a tick recorder")
        if market_metrics_tracker is None:
            raise ValueError("PublicMarketDataComponent requires a metrics tracker")
        if websocket_connection_count < 0:
            raise ValueError("websocket_connection_count must be non-negative")
        if max_rotate_seen_events_bucket_seconds <= 0:
            raise ValueError(
                "max_rotate_seen_events_bucket_seconds must be positive"
            )
        if max_seen_event_buckets <= 0:
            raise ValueError("max_seen_event_buckets must be positive")
        if queue_maxsize <= 0:
            raise ValueError("queue_maxsize must be positive")

        self.product_ids = tuple(dict.fromkeys(product_ids))
        self.public_channels = tuple(dict.fromkeys(public_channels))
        self.websocket_connection_count = int(websocket_connection_count)
        self.max_rotate_seen_events_bucket_seconds = int(
            max_rotate_seen_events_bucket_seconds
        )
        self.queue_maxsize = int(queue_maxsize)

        self._websocket_client_builder = websocket_client_builder
        self._websocket_connection_runner = websocket_connection_runner
        self._strategy_sink = strategy_sink
        self._projection_sink = projection_sink
        self._trading_product_resolver = trading_product_resolver
        self._volume_signal_writer = volume_signal_writer
        self._market_tick_recorder = market_tick_recorder
        self._market_metrics_tracker = market_metrics_tracker
        self._market_metrics_warm_loader = market_metrics_warm_loader

        self.ticker: Dict[str, dict] = {}
        self.ticker_lock = threading.RLock()
        self.event_queue = {
            channel: Queue(maxsize=self.queue_maxsize)
            for channel in self.public_channels
        }
        self._ticker_ingress_lock = threading.Lock()
        self._deduplicator = EventProcessor(
            max_dedup_buckets=max_seen_event_buckets,
            dedup_bucket_duration_secs=(
                self.max_rotate_seen_events_bucket_seconds
            ),
        )
        self._public_feed_health = PublicFeedHealthTracker(
            replica_count=self.websocket_connection_count,
            observed_channels=self.public_channels,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        )

        self._lifecycle_lock = threading.RLock()
        self._stop_cleanup_lock = threading.Lock()
        self._shutdown_event = threading.Event()
        self._startup_claimed = False
        self._started = False
        self._worker_queue_poll_seconds = 0.5
        self._owned_threads: Dict[str, threading.Thread] = {}

        self.logging_flags = {
            "ticker": False,
            "connection": True,
            "warning": True,
            "error": True,
        }
        self.debug_logging_enabled = False

    def log_message(self, log_type: str, message: Any) -> None:
        """Emit one owner-labelled market-data log when its category is enabled."""

        if not self.logging_flags.get(log_type, False):
            return
        if isinstance(message, (dict, list)):
            message = json.dumps(message, sort_keys=True, default=str)
        logger.info(
            "%s [%s] %s",
            threading.current_thread().name,
            log_type.upper(),
            message,
        )

    @staticmethod
    def build_event_log_payload(event: str, **details: Any) -> dict:
        payload = {"event": event}
        payload.update(details)
        return payload

    def include_debug_fields(self, **details: Any) -> dict:
        return details if self.debug_logging_enabled else {}

    def on_open(self, *, replica_id: int, generation: int) -> None:
        """Log one initial open or SDK-owned public reconnect generation."""

        self.log_message(
            "connection",
            self.build_event_log_payload(
                "public_websocket_generation_started",
                replica_id=replica_id,
                generation=generation,
            ),
        )

    def _on_connection_closed(
        self,
        error: Exception,
        *,
        replica_id: int,
        generation: int,
    ) -> None:
        self.log_message(
            "connection",
            self.build_event_log_payload(
                "websocket_connection_closed",
                replica_id=replica_id,
                generation=generation,
                error=str(error),
            ),
        )

    def _on_disconnect_failed(
        self,
        error: Exception,
        *,
        replica_id: int,
        generation: int,
    ) -> None:
        self.log_message(
            "warning",
            self.build_event_log_payload(
                "websocket_disconnect_failed",
                replica_id=replica_id,
                generation=generation,
                error=str(error),
            ),
        )

    def _log_public_feed_observations(
        self,
        observations: Sequence[PublicFeedObservation],
    ) -> None:
        """Log passive anomalies without giving them feed authority."""

        for observation in observations:
            details = {
                "replica_id": observation.replica_id,
                "generation": observation.generation,
            }
            if observation.channel is not None:
                details["channel"] = observation.channel
            if observation.previous_value is not None:
                details["previous_value"] = observation.previous_value
            if observation.observed_value is not None:
                details["observed_value"] = observation.observed_value
            if observation.missing_count:
                details["missing_count"] = observation.missing_count
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    observation.kind.value,
                    **details,
                ),
            )

    def _observe_public_envelope(
        self,
        *,
        replica_id: Optional[int],
        generation: Optional[int],
        envelope: Any,
        received_monotonic: float,
    ) -> None:
        """Record optional production callback evidence fail-soft."""

        if replica_id is None or generation is None:
            return
        tracker = getattr(self, "_public_feed_health", None)
        if tracker is None:
            return
        try:
            if envelope is None:
                observations = tracker.observe_invalid_envelope(
                    replica_id,
                    generation=generation,
                    observed_monotonic=received_monotonic,
                )
            else:
                observations = tracker.observe_envelope(
                    replica_id,
                    generation=generation,
                    envelope=envelope,
                    observed_monotonic=received_monotonic,
                )
            self._log_public_feed_observations(observations)
        except Exception as error:
            # Observation is deliberately subordinate to the established
            # parser/dedup/queue path. A health defect cannot drop a ticker.
            try:
                self.log_message(
                    "warning",
                    self.build_event_log_payload(
                        "public_feed_observation_failed",
                        replica_id=replica_id,
                        generation=generation,
                        error=str(error),
                    ),
                )
            except Exception:
                pass

    @staticmethod
    def _ticker_products_in_event(event: Dict[str, Any]) -> List[str]:
        tickers = event.get("tickers") if isinstance(event, dict) else None
        if not isinstance(tickers, list):
            return []
        return [
            str(product_id)
            for ticker in tickers
            if isinstance(ticker, dict)
            for product_id in (ticker.get("product_id"),)
            if product_id
        ]

    @staticmethod
    def _ticker_event_time(event: Dict[str, Any]) -> Optional[float]:
        if not isinstance(event, dict):
            return None
        value = event.get(_COINBASE_MESSAGE_TIMESTAMP_KEY)
        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.utcoffset() is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()

    def _enqueue_ticker_event_with_recovery(
        self,
        channel: str,
        queued_event: Dict[str, Any],
    ) -> tuple[int, Dict[str, int]]:
        """Enqueue a ticker or replace a full backlog with one reset boundary."""

        ticker_queue = self.event_queue[channel]
        with self._ticker_ingress_lock:
            try:
                ticker_queue.put_nowait(queued_event)
                return 0, {}
            except Full:
                discarded_events = []
                while True:
                    try:
                        discarded_events.append(ticker_queue.get_nowait())
                    except Empty:
                        break
                    else:
                        ticker_queue.task_done()

                candidates = [*discarded_events, queued_event]
                candidate_event_times = [
                    self._ticker_event_time(candidate)
                    for candidate in candidates
                ]
                retained_index = max(
                    range(len(candidates)),
                    key=lambda index: (
                        candidate_event_times[index] is not None,
                        candidate_event_times[index]
                        if candidate_event_times[index] is not None
                        else float("-inf"),
                        index,
                    ),
                )
                retained_event = candidates[retained_index]

                reset_counts: Dict[str, int] = {}
                for candidate_index, discarded_event in enumerate(candidates):
                    inherited_reset_counts = (
                        discarded_event.get(
                            _TICKER_CONTINUITY_RESET_COUNTS_KEY,
                            {},
                        )
                        if isinstance(discarded_event, dict)
                        else {}
                    )
                    if isinstance(inherited_reset_counts, dict):
                        for product_id, inherited_count in (
                            inherited_reset_counts.items()
                        ):
                            if (
                                product_id
                                and isinstance(inherited_count, int)
                                and not isinstance(inherited_count, bool)
                                and inherited_count > 0
                            ):
                                normalized_product_id = str(product_id)
                                reset_counts[normalized_product_id] = (
                                    reset_counts.get(normalized_product_id, 0)
                                    + inherited_count
                                )
                    if candidate_index == retained_index:
                        continue
                    for product_id in self._ticker_products_in_event(
                        discarded_event
                    ):
                        reset_counts[product_id] = (
                            reset_counts.get(product_id, 0) + 1
                        )
                if reset_counts:
                    retained_event[_TICKER_CONTINUITY_RESET_COUNTS_KEY] = (
                        reset_counts
                    )

                ticker_queue.put_nowait(retained_event)
                return len(discarded_events), reset_counts

    def on_message(
        self,
        msg: str,
        *,
        replica_id: Optional[int] = None,
        generation: Optional[int] = None,
    ) -> None:
        """Parse, deduplicate, enrich, and enqueue one public envelope."""

        ticker_envelope_received_monotonic = monotonic()
        envelope_decoded = False
        try:
            json_msg = json.loads(msg)
            envelope_decoded = True
            self._observe_public_envelope(
                replica_id=replica_id,
                generation=generation,
                envelope=json_msg,
                received_monotonic=ticker_envelope_received_monotonic,
            )
            channel = json_msg.get("channel")
            message_timestamp = json_msg.get("timestamp")

            if any((
                "events" not in json_msg,
                channel == ChannelType.SUBSCRIPTIONS.value,
                not channel,
                channel in _PRIVATE_CHANNELS,
                channel not in self.event_queue,
            )):
                return

            for event in json_msg["events"]:
                queued_event = deepcopy(event)
                # Claim before adding socket-specific envelope metadata so
                # redundant sockets retain one payload identity.
                if not self._deduplicator.claim_event(queued_event):
                    continue

                if channel == ChannelType.TICKER.value:
                    if message_timestamp is not None:
                        queued_event[_COINBASE_MESSAGE_TIMESTAMP_KEY] = (
                            message_timestamp
                        )
                    queued_event[_TICKER_RECEIVED_MONOTONIC_KEY] = (
                        ticker_envelope_received_monotonic
                    )

                try:
                    if channel == ChannelType.TICKER.value:
                        discarded_count, reset_counts = (
                            self._enqueue_ticker_event_with_recovery(
                                channel,
                                queued_event,
                            )
                        )
                        if discarded_count:
                            self.log_message(
                                "warning",
                                self.build_event_log_payload(
                                    "ticker_event_queue_recovered",
                                    channel=channel,
                                    discarded_event_count=discarded_count,
                                    continuity_reset_counts=reset_counts,
                                ),
                            )
                    else:
                        self.event_queue[channel].put(
                            queued_event,
                            timeout=0.01,
                        )
                except Full:
                    self.log_message(
                        "warning",
                        self.build_event_log_payload(
                            "event_queue_full",
                            channel=channel,
                            **self.include_debug_fields(dropped_event=event),
                        ),
                    )
        except Exception as error:
            if not envelope_decoded:
                self._observe_public_envelope(
                    replica_id=replica_id,
                    generation=generation,
                    envelope=None,
                    received_monotonic=ticker_envelope_received_monotonic,
                )
            self.log_message(
                "error",
                self.build_event_log_payload(
                    "websocket_message_processing_exception",
                    error=str(error),
                    raw_message=msg,
                ),
            )

    def rotate_seen_events_buckets(self) -> None:
        """Rotate bounded cross-replica deduplication buckets."""

        while not self._shutdown_event.is_set():
            self._deduplicator.rotate_dedup_buckets()
            if self._shutdown_event.wait(
                timeout=self.max_rotate_seen_events_bucket_seconds
            ):
                return

    def generate_process_event_worker(self, channel: str) -> Callable[[], None]:
        """Build the sole consumer for one bounded public channel queue."""

        def worker() -> None:
            while not self._shutdown_event.is_set():
                try:
                    event = self.event_queue[channel].get(
                        timeout=self._worker_queue_poll_seconds,
                    )
                except Empty:
                    continue
                try:
                    if channel == ChannelType.TICKER.value:
                        self._process_ticker_event(event)
                    # Public heartbeat and other retained public channels are
                    # deliberately drained without execution side effects.
                finally:
                    self.event_queue[channel].task_done()

        return worker

    def _process_ticker_event(self, event: Dict[str, Any]) -> None:
        """Preserve the established serialized ticker side-effect order."""

        message_timestamp = event.get(_COINBASE_MESSAGE_TIMESTAMP_KEY)
        try:
            ticker_received_monotonic = float(
                event[_TICKER_RECEIVED_MONOTONIC_KEY]
            )
        except (KeyError, TypeError, ValueError):
            ticker_received_monotonic = monotonic()

        continuity_reset_counts = event.get(
            _TICKER_CONTINUITY_RESET_COUNTS_KEY,
            {},
        )
        if isinstance(continuity_reset_counts, dict):
            for reset_product_id, discarded_count in (
                continuity_reset_counts.items()
            ):
                self._strategy_sink.publish_market_continuity_reset(
                    str(reset_product_id),
                    discarded_event_count=int(discarded_count),
                    event_time=message_timestamp,
                )

        with self.ticker_lock:
            self.log_message(
                "ticker",
                self.build_event_log_payload(
                    "ticker_event_received",
                    **self.include_debug_fields(received_event=event),
                ),
            )
            for ticker in event["tickers"]:
                product_id = ticker.get("product_id")
                trading_product_id = (
                    self._trading_product_resolver(product_id)
                    if product_id
                    else None
                )

                if product_id:
                    disposition = self._strategy_sink.publish_ticker_update(
                        product_id,
                        ticker,
                        event_time=message_timestamp,
                    )
                    if disposition == (
                        TickerPublicationDisposition.STALE_INVALIDATION
                    ):
                        continue

                self.ticker[ticker["product_id"]] = ticker

                price = float(ticker.get("price", 0))
                if price > 0 and product_id:
                    self._projection_sink.publish_ticker(
                        product_id,
                        price,
                        cb_time=(message_timestamp or ticker.get("time")),
                    )

                best_bid = float(ticker.get("best_bid", 0))
                best_ask = float(ticker.get("best_ask", 0))
                if best_bid > 0 and best_ask > 0 and product_id:
                    self._projection_sink.record_spread(
                        product_id,
                        best_bid,
                        best_ask,
                    )

                if product_id and price > 0:
                    self._market_tick_recorder.record(
                        product_id=product_id,
                        price=price,
                        best_bid=best_bid if best_bid > 0 else None,
                        best_ask=best_ask if best_ask > 0 else None,
                    )
                    self._market_metrics_tracker.record(
                        product_id=trading_product_id or product_id,
                        price=price,
                    )

                if trading_product_id:
                    self._volume_signal_writer(
                        trading_product_id,
                        safe_float(
                            ticker.get("volume_24_h"),
                            default=0.0,
                        ),
                    )

                if product_id:
                    self._strategy_sink.process_due_anchor_repricing(
                        product_id,
                        ticker,
                        event_time=message_timestamp,
                        received_monotonic=ticker_received_monotonic,
                    )

    def connect_to_websocket(self, replica_id: int = 0) -> None:
        """Own one redundant public market-data connection."""

        callback_state_lock = threading.Lock()
        generation_ref: Dict[str, Optional[int]] = {"value": None}

        def public_on_open() -> None:
            with callback_state_lock:
                tracker = getattr(self, "_public_feed_health", None)
                generation = (
                    tracker.begin_generation(
                        replica_id,
                        observed_monotonic=monotonic(),
                    )
                    if tracker is not None
                    else 0
                )
                generation_ref["value"] = generation
            self.on_open(replica_id=replica_id, generation=generation)

        def public_on_message(message: str) -> None:
            with callback_state_lock:
                generation = generation_ref["value"]
            self.on_message(
                message,
                replica_id=replica_id,
                generation=generation or 0,
            )

        def public_on_connection_closed(error: Exception) -> None:
            with callback_state_lock:
                generation = generation_ref["value"]
            normalized_generation = generation or 0
            self._on_connection_closed(
                error,
                replica_id=replica_id,
                generation=normalized_generation,
            )

        def public_on_disconnect_failed(error: Exception) -> None:
            with callback_state_lock:
                generation = generation_ref["value"]
            self._on_disconnect_failed(
                error,
                replica_id=replica_id,
                generation=generation or 0,
            )

        try:
            self._websocket_connection_runner(
                client_builder=self._websocket_client_builder,
                products=self.product_ids,
                channels=self.public_channels,
                on_open=public_on_open,
                on_message=public_on_message,
                shutdown_event=self._shutdown_event,
                on_connection_closed=public_on_connection_closed,
                on_disconnect_failed=public_on_disconnect_failed,
            )
        finally:
            with callback_state_lock:
                generation = generation_ref["value"]
            tracker = getattr(self, "_public_feed_health", None)
            if generation is not None and tracker is not None:
                tracker.mark_closed(
                    replica_id,
                    generation=generation,
                    observed_monotonic=monotonic(),
                )

    def _commit_startup_activation(
        self,
        name: str,
        activation: Callable[[], None],
    ) -> None:
        with self._lifecycle_lock:
            if self._shutdown_event.is_set():
                raise RuntimeError(
                    "Public market-data activation refused after stop: "
                    f"{name}"
                )
            activation()

    def _start_owned_thread(
        self,
        *,
        name: str,
        target: Callable[[], None],
    ) -> threading.Thread:
        thread = threading.Thread(name=name, target=target, daemon=True)

        def activate() -> None:
            self._owned_threads[name] = thread
            try:
                thread.start()
            except Exception:
                self._owned_threads.pop(name, None)
                raise

        self._commit_startup_activation(name, activate)
        return thread

    def _raise_if_startup_stopped(self, stage: str) -> None:
        with self._lifecycle_lock:
            if self._shutdown_event.is_set():
                raise RuntimeError(
                    "Public market-data startup interrupted during "
                    f"{stage}"
                )

    def start(self) -> None:
        """Start all owned workers before runtime readiness is published."""

        with self._lifecycle_lock:
            if self._shutdown_event.is_set():
                raise RuntimeError(
                    "Public market-data startup refused after stop"
                )
            if self._startup_claimed:
                raise RuntimeError(
                    "Public market-data startup has already been attempted"
                )
            self._startup_claimed = True

        try:
            try:
                self._commit_startup_activation(
                    "market-tick-recorder",
                    self._market_tick_recorder.start,
                )
            except Exception as error:
                self.log_message(
                    "warning",
                    f"market_tick recorder failed to start: {error}",
                )
            self._raise_if_startup_stopped("market-tick recorder startup")

            if self._market_metrics_warm_loader is not None:
                def warm_load_metrics() -> None:
                    try:
                        count = self._market_metrics_warm_loader()
                        if count:
                            self.log_message(
                                "info",
                                "market_metrics warm-load: replayed "
                                f"{count} rows",
                            )
                    except Exception as error:
                        self.log_message(
                            "warning",
                            f"market_metrics warm-load failed: {error}",
                        )

                self._start_owned_thread(
                    name="market-metrics-warmload",
                    target=warm_load_metrics,
                )

            self._start_owned_thread(
                name="rotate_seen_events_buckets_thread",
                target=self.rotate_seen_events_buckets,
            )
            for channel in self.public_channels:
                self._start_owned_thread(
                    name=f"{channel}_worker",
                    target=self.generate_process_event_worker(channel),
                )
            if self.public_channels:
                for connection_index in range(
                    self.websocket_connection_count
                ):
                    self._start_owned_thread(
                        name=(
                            "public_websocket_thread_"
                            f"{connection_index}"
                        ),
                        target=partial(
                            self.connect_to_websocket,
                            connection_index,
                        ),
                    )

            self._raise_if_startup_stopped("public worker startup")
            with self._lifecycle_lock:
                if self._shutdown_event.is_set():
                    raise RuntimeError(
                        "Public market-data startup interrupted by stop"
                    )
                self._started = True
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        """Publish sticky stop intent and stop bounded telemetry workers."""

        with self._lifecycle_lock:
            self._shutdown_event.set()
        with self._stop_cleanup_lock:
            try:
                self._market_tick_recorder.stop()
            except Exception:
                pass

    def snapshot_metrics(self) -> Dict[str, dict]:
        """Return the detached market metrics projection."""

        return self._market_metrics_tracker.snapshot()

    def snapshot_latest_tickers(self) -> Dict[str, dict]:
        """Return a detached snapshot of the latest accepted ticker state."""

        with self.ticker_lock:
            return deepcopy(self.ticker)

    def snapshot_health(self) -> dict:
        """Return detached process-local public-feed health."""

        with self._lifecycle_lock:
            threads = tuple(self._owned_threads.values())
            started = self._started
            stopping = self._shutdown_event.is_set()
        queues = {
            channel: {
                "depth": event_queue.qsize(),
                "capacity": event_queue.maxsize,
            }
            for channel, event_queue in self.event_queue.items()
        }
        try:
            recorder_health = self._market_tick_recorder.snapshot_health()
        except Exception:
            recorder_health = {"available": False}
        replica_health = self._public_feed_health.snapshot(
            observed_monotonic=monotonic(),
        )
        return {
            "started": started,
            "stopping": stopping,
            "configured_connections": (
                self.websocket_connection_count
                if self.public_channels
                else 0
            ),
            "owned_threads": len(threads),
            "alive_threads": sum(thread.is_alive() for thread in threads),
            "queues": queues,
            "recorder": recorder_health,
            "replica_health": replica_health,
        }
