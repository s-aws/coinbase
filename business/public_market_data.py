"""Instance-owned public Coinbase market-data ingestion and processing.

This component owns redundant public connections, raw envelope parsing,
short-window cross-replica event correlation, bounded channel queues, ordered
ticker side effects, market metrics, telemetry, and local health.
Authenticated user events and execution lifecycle remain owned by
``OrderEngine``.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
import json
from queue import Empty, Full, Queue
import threading
from time import monotonic
from typing import Any, Callable, Dict, List, Optional, Sequence

from business.market_continuity import AggregatePublicFeedContinuityTracker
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
from business.public_event_correlator import CrossReplicaEventCorrelator
from calculation.formatter import safe_bid_ask_spread, safe_finite_float
from core.enums import (
    ChannelType,
    MarketContinuityCause,
    PublicTickerQuoteFault,
    PublicTickerStructureFault,
    TickerPublicationDisposition,
)
from core.market_continuity import (
    MarketContinuityBoundary,
    merge_market_continuity_boundaries,
)
from logging_service import get_logger


_COINBASE_MESSAGE_TIMESTAMP_KEY = "_coinbase_message_timestamp"
_MARKET_CONTINUITY_BOUNDARY_KEY = "_market_continuity_boundary"
_TICKER_RECEIVED_MONOTONIC_KEY = "_ticker_received_monotonic"
_TICKER_NUMERIC_FIELDS = (
    "price",
    "best_bid",
    "best_ask",
    "volume_24_h",
)
_PRIVATE_CHANNELS = frozenset({
    ChannelType.USER.value,
    ChannelType.FUTURES_BALANCE_SUMMARY.value,
})
_PUBLIC_WS_RECONNECT_BASE_SECONDS = 1.0
_PUBLIC_WS_RECONNECT_MAX_SECONDS = 30.0
_PUBLIC_FEED_HEALTH_POLL_SECONDS = 0.5
_PUBLIC_FEED_HEALTH_PUBLISH_SECONDS = 5.0


logger = get_logger("PublicMarketDataComponent")


@dataclass(frozen=True, slots=True)
class _AdmittedTicker:
    """One ticker plus the finite numeric values admitted for side effects."""

    payload: Dict[str, Any]
    price: float
    best_bid: float
    best_ask: float
    volume_24_h: float
    invalid_fields: tuple[str, ...]
    quote_faults: tuple[PublicTickerQuoteFault, ...]


@dataclass(frozen=True, slots=True)
class _AdmittedTickerEvent:
    """One structurally safe event plus its rejected wire evidence."""

    payload: Dict[str, Any]
    faults: tuple[PublicTickerStructureFault, ...]
    usable_for_continuity: bool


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
        deduplication_window_seconds: float = 0.250,
        deduplication_max_active_cohorts: int = 10_000,
        queue_maxsize: int = 10_000,
        heartbeat_stale_after_seconds: float = 3.0,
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
        if queue_maxsize <= 0:
            raise ValueError("queue_maxsize must be positive")

        self.product_ids = tuple(dict.fromkeys(product_ids))
        self.public_channels = tuple(dict.fromkeys(public_channels))
        self.websocket_connection_count = int(websocket_connection_count)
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
        self._ticker_numeric_diagnostics_lock = threading.Lock()
        self._invalid_ticker_numeric_field_counts = {
            field: 0 for field in _TICKER_NUMERIC_FIELDS
        }
        self._warned_invalid_ticker_numeric_fields: set[str] = set()
        self._ticker_quote_fault_counts = {
            fault: 0 for fault in PublicTickerQuoteFault
        }
        self._warned_ticker_quote_faults: set[
            PublicTickerQuoteFault
        ] = set()
        self._ticker_structure_diagnostics_lock = threading.Lock()
        self._ticker_structure_fault_counts = {
            fault: 0 for fault in PublicTickerStructureFault
        }
        self._warned_ticker_structure_faults: set[
            PublicTickerStructureFault
        ] = set()
        self.event_queue = {
            channel: Queue(maxsize=self.queue_maxsize)
            for channel in self.public_channels
        }
        self._ticker_ingress_lock = threading.Lock()
        self._deduplicator = CrossReplicaEventCorrelator(
            window_seconds=deduplication_window_seconds,
            max_active_cohorts=deduplication_max_active_cohorts,
        )
        self._public_feed_health = PublicFeedHealthTracker(
            replica_count=self.websocket_connection_count,
            observed_channels=self.public_channels,
            heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        )
        self._public_feed_continuity = AggregatePublicFeedContinuityTracker(
            replica_count=self.websocket_connection_count,
            observed_channels=self.public_channels,
            blind_after_seconds=heartbeat_stale_after_seconds,
        )
        self._pending_market_continuity_boundary: Optional[
            MarketContinuityBoundary
        ] = None
        self._continuity_observation_failure_count = 0
        self._public_feed_availability_lock = threading.Lock()
        self._public_feed_available = False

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
        self._strategy_sink.set_public_market_feed_available(False)

    def _set_public_feed_available(self, available: bool) -> bool:
        """Publish one aggregate availability transition to strategy/UI."""

        with self._public_feed_availability_lock:
            if self._public_feed_available is available:
                return False
            self._strategy_sink.set_public_market_feed_available(available)
            self._public_feed_available = available
        self._publish_public_feed_health()
        return True

    def _publish_public_feed_health(self) -> None:
        """Publish bounded current public health without affecting ingestion."""

        try:
            self._projection_sink.publish_engine_status(
                {"public_feed": self.snapshot_health()}
            )
        except Exception as error:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "public_feed_health_publication_failed",
                    error=str(error),
                ),
            )

    def _monitor_public_feed_health(self) -> None:
        """Close/reopen the aggregate gate from the union-liveness clock."""

        last_published = 0.0
        while not self._shutdown_event.is_set():
            observed_at = monotonic()
            with self._ticker_ingress_lock:
                continuity = self._public_feed_continuity.snapshot(
                    observed_monotonic=observed_at
                )
            age = continuity["last_evidence_age_seconds"]
            available = bool(
                continuity["enabled"]
                and continuity["armed"]
                and age is not None
                and age <= continuity["blind_after_seconds"]
            )
            availability_changed = self._set_public_feed_available(available)
            if availability_changed:
                last_published = observed_at
            elif (
                observed_at - last_published
                >= _PUBLIC_FEED_HEALTH_PUBLISH_SECONDS
            ):
                self._publish_public_feed_health()
                last_published = observed_at
            if self._shutdown_event.wait(
                timeout=_PUBLIC_FEED_HEALTH_POLL_SECONDS
            ):
                return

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

    def _observe_market_continuity(
        self,
        *,
        replica_id: Optional[int],
        generation: Optional[int],
        envelope: Any,
        received_monotonic: float,
    ) -> None:
        """Atomically convert aggregate feed silence into pending evidence."""

        tracker = getattr(self, "_public_feed_continuity", None)
        if tracker is None or not isinstance(envelope, dict):
            return
        if (
            isinstance(replica_id, bool)
            or not isinstance(replica_id, int)
            or isinstance(generation, bool)
            or not isinstance(generation, int)
            or generation <= 0
        ):
            return
        channel = envelope.get("channel")
        if (
            not isinstance(channel, str)
            or channel not in self.event_queue
            or not isinstance(envelope.get("events"), list)
        ):
            return

        diagnostic = None
        available = False
        with self._ticker_ingress_lock:
            try:
                blind_interval = tracker.observe_usable_envelope(
                    replica_id=replica_id,
                    channel=channel,
                    observed_monotonic=received_monotonic,
                )
            except Exception as error:
                self._continuity_observation_failure_count += 1
                product_ids = tuple(getattr(self, "product_ids", ()))
                if product_ids:
                    failure_boundary = (
                        MarketContinuityBoundary.continuity_observer_failure(
                            product_ids
                        )
                    )
                    self._pending_market_continuity_boundary = (
                        merge_market_continuity_boundaries(
                            self._pending_market_continuity_boundary,
                            failure_boundary,
                        )
                    )
                diagnostic = self.build_event_log_payload(
                    "public_feed_continuity_observation_failed",
                    replica_id=replica_id,
                    generation=generation,
                    channel=channel,
                    error=str(error),
                )
            else:
                continuity = tracker.snapshot(
                    observed_monotonic=received_monotonic
                )
                age = continuity["last_evidence_age_seconds"]
                available = bool(
                    continuity["enabled"]
                    and continuity["armed"]
                    and age is not None
                    and age <= continuity["blind_after_seconds"]
                )
                if blind_interval is not None:
                    product_ids = tuple(getattr(self, "product_ids", ()))
                    if product_ids:
                        blind_boundary = (
                            MarketContinuityBoundary.aggregate_blind_interval(
                                product_ids,
                                evidence_gap_seconds=(
                                    blind_interval.evidence_gap_seconds
                                ),
                            )
                        )
                        self._pending_market_continuity_boundary = (
                            merge_market_continuity_boundaries(
                                self._pending_market_continuity_boundary,
                                blind_boundary,
                            )
                        )
                    diagnostic = self.build_event_log_payload(
                        "aggregate_public_feed_blind_interval_recovered",
                        replica_id=replica_id,
                        generation=generation,
                        channel=channel,
                        evidence_gap_seconds=(
                            blind_interval.evidence_gap_seconds
                        ),
                        missing_event_count=None,
                    )

        self._set_public_feed_available(available)
        if diagnostic is not None:
            try:
                self.log_message("warning", diagnostic)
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
    ) -> tuple[int, Optional[MarketContinuityBoundary]]:
        """Enqueue a ticker or replace a full backlog with one reset boundary."""

        ticker_queue = self.event_queue[channel]
        with self._ticker_ingress_lock:
            pending_boundary = getattr(
                self,
                "_pending_market_continuity_boundary",
                None,
            )
            inherited_current_boundary = queued_event.get(
                _MARKET_CONTINUITY_BOUNDARY_KEY
            )
            if not isinstance(
                inherited_current_boundary,
                MarketContinuityBoundary,
            ):
                inherited_current_boundary = None
            attached_boundary = merge_market_continuity_boundaries(
                inherited_current_boundary,
                pending_boundary,
            )
            if attached_boundary is not None:
                queued_event[_MARKET_CONTINUITY_BOUNDARY_KEY] = (
                    attached_boundary
                )
            try:
                ticker_queue.put_nowait(queued_event)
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

                inherited_boundaries = []
                discarded_counts: Dict[str, int] = {}
                for candidate_index, discarded_event in enumerate(candidates):
                    inherited_boundary = (
                        discarded_event.get(_MARKET_CONTINUITY_BOUNDARY_KEY)
                        if isinstance(discarded_event, dict)
                        else None
                    )
                    if isinstance(
                        inherited_boundary,
                        MarketContinuityBoundary,
                    ):
                        inherited_boundaries.append(inherited_boundary)
                    if candidate_index == retained_index:
                        continue
                    for product_id in self._ticker_products_in_event(
                        discarded_event
                    ):
                        discarded_counts[product_id] = (
                            discarded_counts.get(product_id, 0) + 1
                        )

                exact_loss_boundary = None
                if discarded_counts:
                    exact_loss_boundary = MarketContinuityBoundary.exact_loss(
                        MarketContinuityCause.PUBLIC_TICKER_QUEUE_LOSS,
                        discarded_counts,
                    )
                recovery_boundary = merge_market_continuity_boundaries(
                    *inherited_boundaries,
                    exact_loss_boundary,
                )
                if recovery_boundary is not None:
                    retained_event[_MARKET_CONTINUITY_BOUNDARY_KEY] = (
                        recovery_boundary
                    )
                else:
                    retained_event.pop(
                        _MARKET_CONTINUITY_BOUNDARY_KEY,
                        None,
                    )

                ticker_queue.put_nowait(retained_event)
                if pending_boundary is not None:
                    self._pending_market_continuity_boundary = None
                return len(discarded_events), recovery_boundary
            else:
                if pending_boundary is not None:
                    self._pending_market_continuity_boundary = None
                return 0, attached_boundary

    def _record_ticker_structure_faults(
        self,
        faults: tuple[PublicTickerStructureFault, ...],
    ) -> None:
        """Count rejected structure and warn once per fixed fault category."""

        if not faults:
            return
        with self._ticker_structure_diagnostics_lock:
            newly_observed = []
            for fault in faults:
                self._ticker_structure_fault_counts[fault] += 1
                if fault not in self._warned_ticker_structure_faults:
                    self._warned_ticker_structure_faults.add(fault)
                    newly_observed.append(fault)

        if not newly_observed:
            return
        try:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "ticker_structure_rejected",
                    faults=[fault.value for fault in newly_observed],
                    affected_product_ids=list(self.product_ids),
                    missing_event_count=None,
                ),
            )
        except Exception:
            # Diagnostics cannot suppress the ordered fail-closed boundary.
            pass

    def _admit_ticker_event_structure(
        self,
        event: Any,
    ) -> _AdmittedTickerEvent:
        """Filter one decoded ticker event before it reaches the sole worker."""

        if not isinstance(event, dict):
            return _AdmittedTickerEvent(
                payload={"tickers": []},
                faults=(PublicTickerStructureFault.INVALID_EVENT,),
                usable_for_continuity=False,
            )

        tickers = event.get("tickers")
        if not isinstance(tickers, list):
            payload = dict(event)
            payload["tickers"] = []
            return _AdmittedTickerEvent(
                payload=payload,
                faults=(
                    PublicTickerStructureFault.INVALID_TICKERS_CONTAINER,
                ),
                usable_for_continuity=False,
            )

        admitted_tickers = []
        faults = []
        for ticker in tickers:
            if not isinstance(ticker, dict):
                faults.append(PublicTickerStructureFault.INVALID_TICKER_ROW)
                continue
            product_id = ticker.get("product_id")
            if (
                not isinstance(product_id, str)
                or not product_id
                or product_id.strip() != product_id
            ):
                faults.append(PublicTickerStructureFault.INVALID_PRODUCT_ID)
                continue
            if product_id not in self.product_ids:
                faults.append(
                    PublicTickerStructureFault.UNCONFIGURED_PRODUCT_ID
                )
                continue
            admitted_tickers.append(ticker)

        payload = dict(event)
        payload["tickers"] = admitted_tickers
        return _AdmittedTickerEvent(
            payload=payload,
            faults=tuple(faults),
            usable_for_continuity=(not tickers or bool(admitted_tickers)),
        )

    def _enqueue_admitted_ticker_event(
        self,
        *,
        channel: str,
        admitted_event: _AdmittedTickerEvent,
        message_timestamp: Any,
        received_monotonic: float,
    ) -> None:
        """Attach control evidence and use the one bounded ticker queue path."""

        queued_event = admitted_event.payload
        if admitted_event.faults:
            self._record_ticker_structure_faults(admitted_event.faults)
            if self.product_ids:
                structure_boundary = (
                    MarketContinuityBoundary.invalid_ticker_structure(
                        self.product_ids
                    )
                )
                inherited_boundary = queued_event.get(
                    _MARKET_CONTINUITY_BOUNDARY_KEY
                )
                if not isinstance(
                    inherited_boundary,
                    MarketContinuityBoundary,
                ):
                    inherited_boundary = None
                queued_event[_MARKET_CONTINUITY_BOUNDARY_KEY] = (
                    merge_market_continuity_boundaries(
                        inherited_boundary,
                        structure_boundary,
                    )
                )

        if message_timestamp is not None:
            queued_event[_COINBASE_MESSAGE_TIMESTAMP_KEY] = message_timestamp
        queued_event[_TICKER_RECEIVED_MONOTONIC_KEY] = received_monotonic

        discarded_count, recovery_boundary = (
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
                    continuity_boundary=(
                        recovery_boundary.snapshot()
                        if recovery_boundary is not None
                        else None
                    ),
                ),
            )

    def _process_ticker_envelope(
        self,
        *,
        envelope: Dict[str, Any],
        replica_id: Optional[int],
        generation: Optional[int],
        received_monotonic: float,
    ) -> None:
        """Correlate and structurally admit one known ticker envelope."""

        channel = ChannelType.TICKER.value
        message_timestamp = envelope.get("timestamp")
        events = envelope.get("events")
        if not isinstance(events, list):
            correlation_value = {"events": deepcopy(events)}
            if not self._deduplicator.claim_event(
                channel=channel,
                event=correlation_value,
                replica_id=replica_id,
                generation=generation,
                observed_monotonic=received_monotonic,
            ):
                return
            self._enqueue_admitted_ticker_event(
                channel=channel,
                admitted_event=_AdmittedTickerEvent(
                    payload={"tickers": []},
                    faults=(
                        PublicTickerStructureFault.INVALID_EVENTS_CONTAINER,
                    ),
                    usable_for_continuity=False,
                ),
                message_timestamp=message_timestamp,
                received_monotonic=received_monotonic,
            )
            return

        if not events:
            self._observe_market_continuity(
                replica_id=replica_id,
                generation=generation,
                envelope=envelope,
                received_monotonic=received_monotonic,
            )
            return

        continuity_observed = False
        for event in events:
            raw_event = deepcopy(event)
            # Correlate the untouched wire value before structural filtering or
            # socket-specific metadata changes its occurrence identity.
            if not self._deduplicator.claim_event(
                channel=channel,
                event=raw_event,
                replica_id=replica_id,
                generation=generation,
                observed_monotonic=received_monotonic,
            ):
                continue

            admitted_event = self._admit_ticker_event_structure(raw_event)
            if admitted_event.usable_for_continuity and not continuity_observed:
                self._observe_market_continuity(
                    replica_id=replica_id,
                    generation=generation,
                    envelope=envelope,
                    received_monotonic=received_monotonic,
                )
                continuity_observed = True
            self._enqueue_admitted_ticker_event(
                channel=channel,
                admitted_event=admitted_event,
                message_timestamp=message_timestamp,
                received_monotonic=received_monotonic,
            )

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
            if not isinstance(json_msg, dict):
                return
            channel = json_msg.get("channel")

            if not isinstance(channel, str) or not channel:
                return
            if (
                channel == ChannelType.SUBSCRIPTIONS.value
                or channel in _PRIVATE_CHANNELS
                or channel not in self.event_queue
            ):
                return

            if channel == ChannelType.TICKER.value:
                self._process_ticker_envelope(
                    envelope=json_msg,
                    replica_id=replica_id,
                    generation=generation,
                    received_monotonic=(
                        ticker_envelope_received_monotonic
                    ),
                )
                return

            self._observe_market_continuity(
                replica_id=replica_id,
                generation=generation,
                envelope=json_msg,
                received_monotonic=ticker_envelope_received_monotonic,
            )
            if "events" not in json_msg:
                return

            for event in json_msg["events"]:
                queued_event = deepcopy(event)
                # Correlate before adding socket-specific envelope metadata.
                # The normalized identity deliberately retains the channel
                # but excludes timestamp and sequence. Source identity is
                # cohort evidence, never part of the payload hash.
                if not self._deduplicator.claim_event(
                    channel=channel,
                    event=queued_event,
                    replica_id=replica_id,
                    generation=generation,
                    observed_monotonic=(
                        ticker_envelope_received_monotonic
                    ),
                ):
                    continue

                try:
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

    @staticmethod
    def _admit_ticker_numeric_fields(
        ticker: Dict[str, Any],
    ) -> _AdmittedTicker:
        """Replace only unusable consumed fields with the zero sentinel.

        Missing fields retain the established unavailable-field behavior.
        Present malformed, overflowing, non-finite, Boolean, or negative
        values are observable validation failures and are sanitized on a copy
        before any strategy, presentation, or mutable-state consumer sees
        them.
        """

        parsed_values: Dict[str, float] = {}
        invalid_fields = []
        for field in _TICKER_NUMERIC_FIELDS:
            parsed = safe_finite_float(ticker.get(field), default=None)
            if parsed is None or parsed < 0:
                parsed = 0.0
                if field in ticker:
                    invalid_fields.append(field)
            parsed_values[field] = parsed

        payload = ticker
        if invalid_fields:
            payload = dict(ticker)
            for field in invalid_fields:
                payload[field] = 0.0

        quote_faults = []
        best_bid = parsed_values["best_bid"]
        best_ask = parsed_values["best_ask"]
        if (
            best_bid > 0
            and best_ask > 0
            and safe_bid_ask_spread(best_bid, best_ask) is None
        ):
            if payload is ticker:
                payload = dict(ticker)
            payload["best_bid"] = 0.0
            payload["best_ask"] = 0.0
            parsed_values["best_bid"] = 0.0
            parsed_values["best_ask"] = 0.0
            quote_faults.append(
                PublicTickerQuoteFault.CROSSED_BID_ASK
            )

        return _AdmittedTicker(
            payload=payload,
            price=parsed_values["price"],
            best_bid=parsed_values["best_bid"],
            best_ask=parsed_values["best_ask"],
            volume_24_h=parsed_values["volume_24_h"],
            invalid_fields=tuple(invalid_fields),
            quote_faults=tuple(quote_faults),
        )

    def _record_invalid_ticker_numeric_fields(
        self,
        product_id: Any,
        invalid_fields: tuple[str, ...],
    ) -> None:
        """Count invalid evidence and warn once per fixed consumed field."""

        if not invalid_fields:
            return
        with self._ticker_numeric_diagnostics_lock:
            newly_observed = []
            for field in invalid_fields:
                self._invalid_ticker_numeric_field_counts[field] += 1
                if field not in self._warned_invalid_ticker_numeric_fields:
                    self._warned_invalid_ticker_numeric_fields.add(field)
                    newly_observed.append(field)

        if not newly_observed:
            return
        try:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "ticker_numeric_fields_sanitized",
                    product_id=product_id,
                    fields=newly_observed,
                    replacement=0.0,
                ),
            )
        except Exception:
            # Diagnostics cannot reject already ordered market evidence.
            pass

    def _record_ticker_quote_faults(
        self,
        product_id: Any,
        faults: tuple[PublicTickerQuoteFault, ...],
    ) -> None:
        """Count unusable quote pairs and warn once per fixed category."""

        if not faults:
            return
        with self._ticker_numeric_diagnostics_lock:
            newly_observed = []
            for fault in faults:
                self._ticker_quote_fault_counts[fault] += 1
                if fault not in self._warned_ticker_quote_faults:
                    self._warned_ticker_quote_faults.add(fault)
                    newly_observed.append(fault)

        if not newly_observed:
            return
        try:
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "ticker_quote_pair_sanitized",
                    product_id=product_id,
                    faults=[fault.value for fault in newly_observed],
                    fields=["best_bid", "best_ask"],
                    replacement=0.0,
                ),
            )
        except Exception:
            # Diagnostics cannot reject already ordered market evidence.
            pass

    def _process_ticker_event(self, event: Dict[str, Any]) -> None:
        """Preserve the established serialized ticker side-effect order."""

        message_timestamp = event.get(_COINBASE_MESSAGE_TIMESTAMP_KEY)
        try:
            ticker_received_monotonic = float(
                event[_TICKER_RECEIVED_MONOTONIC_KEY]
            )
        except (KeyError, TypeError, ValueError):
            ticker_received_monotonic = monotonic()

        continuity_boundary = event.get(
            _MARKET_CONTINUITY_BOUNDARY_KEY,
        )
        if isinstance(continuity_boundary, MarketContinuityBoundary):
            self._strategy_sink.publish_market_continuity_boundary(
                continuity_boundary,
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
                admitted_ticker = self._admit_ticker_numeric_fields(ticker)
                ticker_payload = admitted_ticker.payload
                product_id = ticker_payload.get("product_id")
                self._record_invalid_ticker_numeric_fields(
                    product_id,
                    admitted_ticker.invalid_fields,
                )
                self._record_ticker_quote_faults(
                    product_id,
                    admitted_ticker.quote_faults,
                )
                trading_product_id = (
                    self._trading_product_resolver(product_id)
                    if product_id
                    else None
                )

                if product_id:
                    disposition = self._strategy_sink.publish_ticker_update(
                        product_id,
                        ticker_payload,
                        event_time=message_timestamp,
                    )
                    if disposition == (
                        TickerPublicationDisposition.STALE_INVALIDATION
                    ):
                        continue

                self.ticker[ticker_payload["product_id"]] = ticker_payload

                price = admitted_ticker.price
                if price > 0 and product_id:
                    self._projection_sink.publish_ticker(
                        trading_product_id or product_id,
                        price,
                        cb_time=(
                            message_timestamp or ticker_payload.get("time")
                        ),
                        source_product_id=product_id,
                    )

                best_bid = admitted_ticker.best_bid
                best_ask = admitted_ticker.best_ask
                if best_bid > 0 and best_ask > 0 and product_id:
                    self._projection_sink.record_spread(
                        trading_product_id or product_id,
                        best_bid,
                        best_ask,
                        source_product_id=product_id,
                    )

                if product_id and price > 0:
                    self._market_tick_recorder.record(
                        product_id=product_id,
                        trading_product_id=trading_product_id or product_id,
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
                        admitted_ticker.volume_24_h,
                    )

                if product_id:
                    self._strategy_sink.process_due_anchor_repricing(
                        product_id,
                        ticker_payload,
                        event_time=message_timestamp,
                        received_monotonic=ticker_received_monotonic,
                    )

    def connect_to_websocket(self, replica_id: int = 0) -> None:
        """Own one self-healing redundant public market-data connection."""

        callback_state_lock = threading.Lock()
        generation_ref: Dict[str, Optional[int]] = {"value": None}
        message_observed_ref = {"value": False}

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
                message_observed_ref["value"] = True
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

        consecutive_failures = 0
        while not self._shutdown_event.is_set():
            with callback_state_lock:
                generation_ref["value"] = None
                message_observed_ref["value"] = False
            try:
                self._websocket_connection_runner(
                    client_builder=self._websocket_client_builder,
                    products=self.product_ids,
                    channels=self.public_channels,
                    on_open=public_on_open,
                    on_message=public_on_message,
                    shutdown_event=self._shutdown_event,
                    reconnect_on_close=True,
                    on_connection_closed=public_on_connection_closed,
                    on_disconnect_failed=public_on_disconnect_failed,
                )
            except Exception as error:
                self.log_message(
                    "error",
                    self.build_event_log_payload(
                        "public_websocket_connection_exception",
                        replica_id=replica_id,
                        error=str(error),
                    ),
                )
            finally:
                with callback_state_lock:
                    generation = generation_ref["value"]
                    message_observed = message_observed_ref["value"]
                tracker = getattr(self, "_public_feed_health", None)
                if generation is not None and tracker is not None:
                    tracker.mark_closed(
                        replica_id,
                        generation=generation,
                        observed_monotonic=monotonic(),
                    )

            if self._shutdown_event.is_set():
                return
            if message_observed:
                consecutive_failures = 0
            consecutive_failures += 1
            exponent = min(max(consecutive_failures - 1, 0), 16)
            retry_delay = min(
                _PUBLIC_WS_RECONNECT_MAX_SECONDS,
                _PUBLIC_WS_RECONNECT_BASE_SECONDS * (2**exponent),
            )
            self.log_message(
                "warning",
                self.build_event_log_payload(
                    "public_websocket_reconnect_backoff",
                    replica_id=replica_id,
                    consecutive_failures=consecutive_failures,
                    retry_delay_seconds=retry_delay,
                ),
            )
            if self._shutdown_event.wait(timeout=retry_delay):
                return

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

            for channel in self.public_channels:
                self._start_owned_thread(
                    name=f"{channel}_worker",
                    target=self.generate_process_event_worker(channel),
                )
            if self.public_channels:
                self._start_owned_thread(
                    name="public_feed_health_watchdog",
                    target=self._monitor_public_feed_health,
                )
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
        self._publish_public_feed_health()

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
        with self._public_feed_availability_lock:
            available = self._public_feed_available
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
        try:
            deduplication_health = self._deduplicator.snapshot()
        except Exception:
            deduplication_health = {"available": False}
        observed_monotonic = monotonic()
        replica_health = self._public_feed_health.snapshot(
            observed_monotonic=observed_monotonic,
        )
        with self._ticker_ingress_lock:
            continuity_health = self._public_feed_continuity.snapshot(
                observed_monotonic=observed_monotonic,
            )
            continuity_health["observation_failure_count"] = (
                self._continuity_observation_failure_count
            )
            pending_boundary = self._pending_market_continuity_boundary
            continuity_health["pending_boundary"] = (
                pending_boundary.snapshot()
                if pending_boundary is not None
                else None
            )
        with self._ticker_numeric_diagnostics_lock:
            invalid_numeric_field_counts = dict(
                self._invalid_ticker_numeric_field_counts
            )
            quote_fault_counts = {
                fault.value: count
                for fault, count in self._ticker_quote_fault_counts.items()
            }
        with self._ticker_structure_diagnostics_lock:
            structure_fault_counts = {
                fault.value: count
                for fault, count in self._ticker_structure_fault_counts.items()
            }
        return {
            "started": started,
            "stopping": stopping,
            "available": available,
            "configured_connections": (
                self.websocket_connection_count
                if self.public_channels
                else 0
            ),
            "owned_threads": len(threads),
            "alive_threads": sum(thread.is_alive() for thread in threads),
            "queues": queues,
            "recorder": recorder_health,
            "deduplication": deduplication_health,
            "replica_health": replica_health,
            "continuity": continuity_health,
            "ticker_numeric_admission": {
                "invalid_field_counts": invalid_numeric_field_counts,
                "invalid_field_total": sum(
                    invalid_numeric_field_counts.values()
                ),
            },
            "ticker_quote_admission": {
                "fault_counts": quote_fault_counts,
                "fault_total": sum(quote_fault_counts.values()),
            },
            "ticker_structure_admission": {
                "fault_counts": structure_fault_counts,
                "fault_total": sum(structure_fault_counts.values()),
            },
        }
