"""Authoritative Advanced Trade execution reconciliation.

Authenticated WebSocket order rows are cumulative observations. This service
is the only path that turns Coinbase REST historical-fill entries into exact
local fills or terminal strategy effects.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, Mapping, Optional, Protocol, Sequence

from core.enums import (
    ExecutionEffectStatus,
    ExecutionQuarantineReason,
    ExecutionReconciliationReason,
    ExecutionSyncStatus,
    OrderSide,
    OrderStatus,
    OrderType,
    StealthOrderStatus,
)
from core.execution_ports import ExecutionReconciliationPersistence
from core.models import (
    AuthoritativeExecutionSummary,
    AuthoritativeFill,
    ExecutionQuarantineContext,
    ExecutionQuarantineResolution,
    ExecutionQuarantineReview,
    ExecutionWorkItem,
    ReconciliationPassCommit,
)


class ExecutionReconciliationRestClient(Protocol):
    """Read-only exchange capabilities used by exact reconciliation."""

    def get_order(self, order_id: str) -> Any: ...

    def list_fills(self, **kwargs: Any) -> Any: ...


class IncompleteExecutionEvidence(RuntimeError):
    """The exchange response may still converge; retry without mutation."""


class ExecutionEvidenceConflict(RuntimeError):
    """The exchange response contradicts immutable local identity or effects."""


FillCallback = Callable[[AuthoritativeFill, bool], None]
ExecutionCallback = Callable[[AuthoritativeExecutionSummary], bool]
LogCallback = Callable[[str, Any], None]
PauseCallback = Callable[[], Any]
ProductMetadataReader = Callable[[str], Mapping[str, Any]]


_TERMINAL_STATUSES = frozenset(
    {
        OrderStatus.FILLED,
        OrderStatus.CANCELLED,
        OrderStatus.FAILED,
        OrderStatus.EXPIRED,
    }
)


@dataclass(frozen=True, slots=True)
class _VenueOrderTerms:
    """Typed base-sized venue terms extracted from one Get Order response."""

    order_type: OrderType
    accepted_base_size: Decimal
    accepted_limit_price: Optional[Decimal]


@dataclass(frozen=True, slots=True)
class _CompleteExecutionEvidence:
    """One stable bracketed Get Order plus complete paginated fill set."""

    before_order: Mapping[str, Any]
    after_order: Mapping[str, Any]
    fills: tuple[AuthoritativeFill, ...]
    venue_terms: _VenueOrderTerms
    order_signature: Mapping[str, Any]


def _mapping(value: Any, *, label: str) -> Dict[str, Any]:
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    if not isinstance(value, Mapping):
        raise IncompleteExecutionEvidence(f"{label} was not a mapping")
    return dict(value)


def _decimal(
    value: Any,
    *,
    label: str,
    positive: bool = False,
    allow_negative: bool = False,
) -> Decimal:
    if isinstance(value, bool) or value in (None, ""):
        raise IncompleteExecutionEvidence(f"{label} is missing or invalid")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise IncompleteExecutionEvidence(f"{label} is not a decimal") from exc
    if (
        not parsed.is_finite()
        or (not allow_negative and parsed < 0)
        or (positive and parsed <= 0)
    ):
        raise IncompleteExecutionEvidence(f"{label} is outside its valid range")
    return parsed


def _nonnegative_int(value: Any, *, label: str) -> int:
    parsed = _decimal(value, label=label)
    integral = parsed.to_integral_value()
    if parsed != integral:
        raise IncompleteExecutionEvidence(f"{label} is not an integer")
    return int(integral)


def _datetime(value: Any, *, label: str, required: bool = True) -> Optional[datetime]:
    if value in (None, ""):
        if required:
            raise IncompleteExecutionEvidence(f"{label} is missing")
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise IncompleteExecutionEvidence(f"{label} is not RFC 3339") from exc
    else:
        raise IncompleteExecutionEvidence(f"{label} is not a timestamp")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _boolean(value: Any, *, label: str, default: Optional[bool] = None) -> Optional[bool]:
    if value is None and default is not None:
        return default
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    raise IncompleteExecutionEvidence(f"{label} is not a boolean")


def _venue_order_terms(order: Mapping[str, Any]) -> _VenueOrderTerms:
    """Return one unambiguous supported base-sized venue configuration."""

    configuration = _mapping(
        order.get("order_configuration"),
        label="Get Order order_configuration",
    )
    candidates: list[Mapping[str, Any]] = []
    if "base_size" in configuration:
        candidates.append(configuration)
    for raw_configuration in configuration.values():
        if not isinstance(raw_configuration, Mapping):
            continue
        if "base_size" in raw_configuration:
            candidates.append(raw_configuration)
    if len(candidates) != 1:
        raise IncompleteExecutionEvidence(
            "Get Order did not contain exactly one base-sized configuration"
        )
    accepted = candidates[0]
    accepted_size = _decimal(
        accepted.get("base_size"),
        label="order.order_configuration.base_size",
        positive=True,
    )
    raw_order_type = order.get("order_type")
    reported_order_type: Optional[OrderType] = None
    if raw_order_type not in (None, ""):
        try:
            reported_order_type = OrderType(str(raw_order_type).upper())
        except ValueError as exc:
            raise IncompleteExecutionEvidence(
                "Get Order order_type is invalid"
            ) from exc

    if "limit_price" in accepted:
        if reported_order_type is OrderType.MARKET:
            raise ExecutionEvidenceConflict(
                "Get Order market type contained a limit configuration"
            )
        return _VenueOrderTerms(
            order_type=reported_order_type or OrderType.LIMIT,
            accepted_base_size=accepted_size,
            accepted_limit_price=_decimal(
                accepted.get("limit_price"),
                label="order.order_configuration.limit_price",
                positive=True,
            ),
        )

    if reported_order_type is not OrderType.MARKET:
        raise IncompleteExecutionEvidence(
            "Get Order base-sized configuration omitted a supported limit price"
        )
    if "quote_size" in accepted:
        raise IncompleteExecutionEvidence(
            "Get Order market configuration mixed base and quote sizing"
        )
    return _VenueOrderTerms(
        order_type=OrderType.MARKET,
        accepted_base_size=accepted_size,
        accepted_limit_price=None,
    )


class ExecutionReconciler:
    """Coalesce exact REST work and deliver post-commit execution effects."""

    FILL_PAGE_SIZE = 100
    FILL_PAGE_CEILING = 1_000
    STABLE_PASS_SECONDS = 2.0
    IMMEDIATE_RETRY_LIMIT = 3
    DUE_POLL_SECONDS = 1.0
    ACCOUNT_SCAN_SECONDS = 30.0
    ACCOUNT_SCAN_LOOKBACK = timedelta(hours=24)
    ACCOUNT_SCAN_OVERLAP = timedelta(minutes=5)

    def __init__(
        self,
        *,
        persistence: ExecutionReconciliationPersistence,
        rest_client: Optional[ExecutionReconciliationRestClient],
        on_fill_committed: FillCallback,
        on_execution_converged: ExecutionCallback,
        product_metadata_reader: ProductMetadataReader,
        request_pause: PauseCallback,
        log_callback: LogCallback,
        max_workers: int = 4,
    ) -> None:
        if persistence is None:
            raise ValueError("ExecutionReconciler requires persistence")
        self._persistence = persistence
        self._rest_client = rest_client
        self._on_fill_committed = on_fill_committed
        self._on_execution_converged = on_execution_converged
        self._product_metadata_reader = product_metadata_reader
        self._request_pause = request_pause
        self._log = log_callback
        self._max_workers = max_workers
        self._executor: Optional[ThreadPoolExecutor] = None
        self._shutdown = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None
        self._work_lock = threading.RLock()
        self._active: set[str] = set()
        self._requested_modes: Dict[str, bool] = {}
        self._failure_counts: Dict[str, int] = {}
        self._last_account_scan: Optional[datetime] = None

    @property
    def running(self) -> bool:
        with self._work_lock:
            return self._executor is not None and not self._shutdown.is_set()

    @staticmethod
    def _review_candidate_error(
        context: ExecutionQuarantineContext,
    ) -> Optional[str]:
        work_item = context.work_item
        expected_reason = (
            ExecutionQuarantineReason.INTERNAL_VENUE_TERMS_REVISION.value
        )
        if work_item.externally_created:
            return "The order is not internally owned"
        if (
            work_item.sync_status is not ExecutionSyncStatus.QUARANTINED
            or work_item.effect_status
            is not ExecutionEffectStatus.QUARANTINED
        ):
            if work_item.quarantine_reason == expected_reason:
                return "Reviewed recovery is already reconciling"
            return "Execution is not in the supported untouched quarantine"
        if (
            work_item.sync_reason
            is not ExecutionReconciliationReason.VENUE_TERMS_REVISION
            or work_item.quarantine_reason != expected_reason
        ):
            return "Execution quarantine is not an internal venue-term revision"
        if work_item.effect_applied_at is not None:
            return "Execution effects were already applied"
        if (
            work_item.provisional_status is not OrderStatus.OPEN
            or context.parent_status is not OrderStatus.OPEN
        ):
            return "Local placement is not the untouched OPEN projection"
        if (
            work_item.venue_accepted_size is None
            or work_item.venue_accepted_price is None
            or work_item.venue_revision
            != context.venue_revision_audit_count
        ):
            return "Local accepted venue terms are incomplete"
        if (
            context.parent_size != work_item.intended_size
            or context.parent_price != work_item.venue_accepted_price
        ):
            return "Parent intent no longer matches accepted placement terms"
        if (
            context.execution_owner_client_order_id is None
            or context.stealth_order_id
            != context.execution_owner_client_order_id
            or context.stealth_status is not StealthOrderStatus.REVEALED
        ):
            return "The managed REVEALED stealth owner is unavailable"
        if (
            context.stealth_total_size != work_item.venue_accepted_size
            or context.stealth_revealed_size
            != work_item.venue_accepted_size
            or context.stealth_remaining_size != 0
            or context.stealth_executed_size != 0
            or context.stealth_limit_price
            != work_item.venue_accepted_price
        ):
            return "Stealth execution quantities or price have changed"
        if (
            context.active_placement_client_order_id
            != work_item.client_order_id
            or context.active_exchange_order_id
            != work_item.exchange_order_id
            or context.active_exchange_price
            != work_item.venue_accepted_price
        ):
            return "Active placement identity no longer matches the quarantine"
        if context.pending_rearm:
            return "A cancellation or rearm intent is already pending"
        if context.operator_cancel_requested:
            return "The strategy has a durable operator stop marker"
        if context.local_fill_count != 0:
            return "Local authoritative fills already exist"
        if context.filled_follow_up_decision is not None:
            return "A terminal fill decision already exists"
        return None

    def snapshot_recovery_health(self) -> Mapping[str, Any]:
        """Publish bounded operator evidence without calling Coinbase."""

        captured_at = datetime.now(timezone.utc)
        try:
            contexts = tuple(
                self._persistence.list_execution_recovery_contexts()
            )
        except Exception as exc:
            return {
                "storage_available": False,
                "blocking_count": 0,
                "quarantines": [],
                "last_error": f"{type(exc).__name__}: {exc}"[:512],
                "captured_at": captured_at.isoformat(),
            }

        quarantines = []
        for context in contexts[:50]:
            work_item = context.work_item
            candidate_error = self._review_candidate_error(context)
            quarantines.append(
                {
                    "client_order_id": work_item.client_order_id,
                    "exchange_order_id": work_item.exchange_order_id,
                    "product_id": work_item.product_id,
                    "side": work_item.side.value,
                    "parent_status": context.parent_status.value,
                    "stealth_status": (
                        context.stealth_status.value
                        if context.stealth_status is not None
                        else None
                    ),
                    "sync_status": work_item.sync_status.value,
                    "effect_status": work_item.effect_status.value,
                    "sync_reason": (
                        work_item.sync_reason.value
                        if work_item.sync_reason is not None
                        else None
                    ),
                    "quarantine_reason": work_item.quarantine_reason,
                    "reviewable": candidate_error is None,
                    "review_blocker": candidate_error,
                    "updated_at": context.updated_at.isoformat(),
                }
            )
        return {
            "storage_available": True,
            "blocking_count": len(contexts),
            "quarantines": quarantines,
            "last_error": None,
            "captured_at": captured_at.isoformat(),
        }

    def review_internal_price_revision(
        self,
        client_order_id: str,
    ) -> ExecutionQuarantineReview:
        """Freeze fresh proof for one supported internal price-edit recovery."""

        if self._rest_client is None:
            raise RuntimeError("exact reconciliation REST client is unavailable")
        context = self._persistence.get_execution_quarantine_context(
            client_order_id
        )
        if context is None:
            raise ValueError("Execution quarantine was not found")
        candidate_error = self._review_candidate_error(context)
        if candidate_error is not None:
            raise ExecutionEvidenceConflict(candidate_error)

        work_item = context.work_item
        evidence = self._fetch_complete_evidence(work_item)
        venue_terms = evidence.venue_terms
        accepted_size = venue_terms.accepted_base_size
        accepted_price = venue_terms.accepted_limit_price
        stored_size = work_item.venue_accepted_size
        stored_price = work_item.venue_accepted_price
        if venue_terms.order_type is not OrderType.LIMIT:
            raise ExecutionEvidenceConflict(
                "Reviewed recovery supports only limit orders"
            )
        if (
            stored_size is None
            or stored_price is None
            or accepted_price is None
            or accepted_size != stored_size
            or accepted_price == stored_price
        ):
            raise ExecutionEvidenceConflict(
                "Reviewed recovery requires one price-only venue revision"
            )

        before_revision = self._accepted_revision_evidence(
            work_item,
            evidence.before_order,
            accepted_size=accepted_size,
            accepted_price=accepted_price,
        )
        after_revision = self._accepted_revision_evidence(
            work_item,
            evidence.after_order,
            accepted_size=accepted_size,
            accepted_price=accepted_price,
        )
        if (
            before_revision[0] != after_revision[0]
            or before_revision[1] != after_revision[1]
            or dict(before_revision[2]) != dict(after_revision[2])
        ):
            raise IncompleteExecutionEvidence(
                "Accepted edit history changed while List Fills was paged"
            )

        effective_work_item = replace(
            work_item,
            venue_accepted_size=accepted_size,
            venue_accepted_price=accepted_price,
            venue_revision=work_item.venue_revision + 1,
        )
        summary = self._build_summary(
            effective_work_item,
            evidence.after_order,
            evidence.fills,
            venue_terms=venue_terms,
        )
        if (
            summary.status is not OrderStatus.FILLED
            or summary.settled is not True
            or summary.fill_count <= 0
            or summary.filled_size != accepted_size
            or summary.remaining_size != 0
        ):
            raise ExecutionEvidenceConflict(
                "Reviewed recovery requires an exact settled FILLED order"
            )

        accepted_at, venue_digest, raw_revision = after_revision
        digest_payload = {
            "local": {
                "client_order_id": work_item.client_order_id,
                "root_client_order_id": work_item.root_client_order_id,
                "exchange_order_id": work_item.exchange_order_id,
                "product_id": work_item.product_id,
                "side": work_item.side.value,
                "intended_size": str(work_item.intended_size),
                "venue_accepted_size": str(stored_size),
                "venue_accepted_price": str(stored_price),
                "venue_revision": work_item.venue_revision,
                "parent_status": context.parent_status.value,
                "stealth_order_id": context.stealth_order_id,
                "stealth_status": context.stealth_status.value,
                "active_placement_client_order_id": (
                    context.active_placement_client_order_id
                ),
                "active_exchange_order_id": context.active_exchange_order_id,
                "local_fill_count": context.local_fill_count,
            },
            "coinbase": {
                "order": dict(evidence.order_signature),
                "venue_evidence_digest": venue_digest,
                "fill_set_digest": summary.fill_set_digest,
            },
        }
        review_digest = hashlib.sha256(
            json.dumps(
                digest_payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return ExecutionQuarantineReview(
            context=context,
            summary=summary,
            replace_accept_timestamp=accepted_at,
            venue_evidence_digest=venue_digest,
            raw_revision=raw_revision,
            review_digest=review_digest,
            reviewed_at=datetime.now(timezone.utc),
        )

    def resolve_internal_price_revision(
        self,
        client_order_id: str,
        *,
        expected_review_digest: str,
    ) -> ExecutionQuarantineResolution:
        """Re-prove and durably queue one reviewed recovery."""

        if (
            len(expected_review_digest) != 64
            or any(
                character not in "0123456789abcdef"
                for character in expected_review_digest
            )
        ):
            raise ValueError("review_digest must be a lowercase SHA-256 digest")
        replay = self._persistence.get_execution_quarantine_resolution(
            client_order_id,
            review_digest=expected_review_digest,
        )
        if replay is not None:
            return replay

        review = self.review_internal_price_revision(client_order_id)
        if review.review_digest != expected_review_digest:
            raise ExecutionEvidenceConflict(
                "Authoritative recovery evidence changed after review"
            )
        committed = (
            self._persistence.record_reviewed_internal_venue_order_revision(
                review
            )
        )
        queued = False
        if committed.changed:
            queued = self.request(client_order_id, allow_automation=False)
        return replace(committed, reconciliation_queued=queued)

    def start(self) -> None:
        with self._work_lock:
            if self._executor is not None:
                return
            self._shutdown.clear()
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_workers,
                thread_name_prefix="execution-reconcile",
            )
            self._poll_thread = threading.Thread(
                target=self._poll_loop,
                name="execution-reconcile-poll",
                daemon=True,
            )
            self._poll_thread.start()

    def stop(self) -> None:
        self._shutdown.set()
        poll_thread = self._poll_thread
        if poll_thread is not None and poll_thread.is_alive():
            poll_thread.join(timeout=5.0)
        with self._work_lock:
            executor = self._executor
            self._executor = None
            self._poll_thread = None
            self._active.clear()
            self._requested_modes.clear()
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)

    def request(self, client_order_id: str, *, allow_automation: bool) -> bool:
        """Coalesce live work without blocking the WebSocket order FIFO."""

        if not client_order_id:
            return False
        with self._work_lock:
            executor = self._executor
            if executor is None or self._shutdown.is_set():
                # The durable work row is the pre-start/restart queue. Do not
                # retain an unbounded parallel in-memory queue while the
                # reconciler is stopped; startup and due-work scans replay it.
                return False
            self._requested_modes[client_order_id] = (
                self._requested_modes.get(client_order_id, False)
                or allow_automation
            )
            if client_order_id in self._active:
                return True
            self._active.add(client_order_id)
            executor.submit(self._run_requested_key, client_order_id)
            return True

    def _run_requested_key(self, client_order_id: str) -> None:
        try:
            while not self._shutdown.is_set():
                with self._work_lock:
                    allow_automation = self._requested_modes.pop(
                        client_order_id,
                        False,
                    )
                self.reconcile_once(
                    client_order_id,
                    allow_automation=allow_automation,
                    startup=False,
                )
                with self._work_lock:
                    if client_order_id not in self._requested_modes:
                        break
        finally:
            with self._work_lock:
                self._active.discard(client_order_id)
                if (
                    client_order_id in self._requested_modes
                    and self._executor is not None
                    and not self._shutdown.is_set()
                ):
                    self._active.add(client_order_id)
                    self._executor.submit(
                        self._run_requested_key,
                        client_order_id,
                    )

    def reconcile_startup(
        self,
        exchange_open_client_order_ids: Sequence[str],
    ) -> None:
        """Converge every strict owned item before strategy activation."""

        work_items = self._persistence.list_strict_startup_execution_work(
            exchange_open_client_order_ids
        )
        for initial in work_items:
            if initial.sync_status is ExecutionSyncStatus.QUARANTINED:
                raise RuntimeError(
                    "Execution reconciliation is quarantined for "
                    f"{initial.client_order_id}"
                )
            last_commit: Optional[ReconciliationPassCommit] = None
            last_error: Optional[Exception] = None
            for attempt in range(self.IMMEDIATE_RETRY_LIMIT):
                try:
                    last_commit = self.reconcile_once(
                        initial.client_order_id,
                        allow_automation=False,
                        startup=True,
                    )
                    last_error = None
                except Exception as exc:
                    last_error = exc
                current = self._persistence.get_execution_work_item(
                    initial.client_order_id
                )
                if current is None:
                    raise RuntimeError(
                        "Execution state disappeared during startup: "
                        f"{initial.client_order_id}"
                    )
                if current.sync_status is ExecutionSyncStatus.QUARANTINED:
                    raise RuntimeError(
                        "Execution reconciliation quarantined during startup: "
                        f"{initial.client_order_id}"
                    )
                if (
                    current.sync_status is ExecutionSyncStatus.CONVERGED
                    and current.effect_status
                    in {ExecutionEffectStatus.NONE, ExecutionEffectStatus.APPLIED}
                ):
                    break
                if attempt + 1 < self.IMMEDIATE_RETRY_LIMIT:
                    time.sleep(self.STABLE_PASS_SECONDS)
            else:
                detail = f": {last_error}" if last_error is not None else ""
                raise RuntimeError(
                    "Exact execution did not converge during startup for "
                    f"{initial.client_order_id}{detail}"
                )
            del last_commit

    def reconcile_once(
        self,
        client_order_id: str,
        *,
        allow_automation: bool,
        startup: bool,
    ) -> Optional[ReconciliationPassCommit]:
        """Fetch, validate, commit, and deliver one complete REST pass."""

        work_item = self._persistence.get_execution_work_item(client_order_id)
        if work_item is None:
            return None
        if work_item.sync_status is ExecutionSyncStatus.QUARANTINED:
            self._request_pause()
            return None
        if self._rest_client is None:
            error = RuntimeError("exact reconciliation REST client is unavailable")
            self._record_retry(work_item, error, startup=startup)
            if startup:
                raise error
            return None

        try:
            summary, signature, effective_work_item = self._fetch_complete_pass(
                work_item
            )
            if (
                summary.status in {OrderStatus.FAILED, OrderStatus.EXPIRED}
                and summary.filled_size > 0
            ):
                raise ExecutionEvidenceConflict(
                    f"{summary.status.value} order has exact nonzero fills"
                )
            commit = self._persistence.record_execution_reconciliation_pass(
                work_item=effective_work_item,
                summary=summary,
                complete_signature=signature,
                observed_at=datetime.now(timezone.utc),
                minimum_stable_seconds=self.STABLE_PASS_SECONDS,
            )
        except ExecutionEvidenceConflict as exc:
            self._quarantine(work_item.client_order_id, str(exc))
            if startup:
                raise
            return None
        except Exception as exc:
            self._record_retry(work_item, exc, startup=startup)
            if startup:
                raise
            return None

        self._failure_counts.pop(client_order_id, None)
        callback_allow_automation = (
            allow_automation
            and not work_item.externally_created
            and commit.sync_status is not ExecutionSyncStatus.QUARANTINED
        )
        for fill in commit.newly_inserted_fills:
            try:
                self._on_fill_committed(fill, callback_allow_automation)
            except Exception as exc:
                self._log(
                    "warning",
                    {
                        "event": "authoritative_fill_post_commit_callback_failed",
                        "client_order_id": client_order_id,
                        "exchange_entry_id": fill.exchange_entry_id,
                        "error": str(exc),
                    },
                )

        if commit.sync_status is ExecutionSyncStatus.QUARANTINED:
            self._request_pause()
            return commit
        if commit.converged_summary is not None:
            try:
                applied = self._on_execution_converged(commit.converged_summary)
            except Exception as exc:
                applied = False
                self._log(
                    "error",
                    {
                        "event": "authoritative_execution_projection_failed",
                        "client_order_id": client_order_id,
                        "error": str(exc),
                    },
                )
            if not applied:
                error = RuntimeError("authoritative execution effect was not applied")
                self._record_retry(work_item, error, startup=startup)
                if startup:
                    raise error
                return commit
            if commit.effect_status is ExecutionEffectStatus.PENDING:
                try:
                    acknowledged = (
                        self._persistence.mark_execution_effect_applied(
                            client_order_id,
                            fill_set_digest=(
                                commit.converged_summary.fill_set_digest
                            ),
                        )
                    )
                except Exception as exc:
                    acknowledged = False
                    error = RuntimeError(
                        "authoritative terminal effect acknowledgement failed: "
                        f"{exc}"
                    )
                else:
                    error = RuntimeError(
                        "authoritative terminal effect acknowledgement failed"
                    )
                if not acknowledged:
                    self._record_retry(work_item, error, startup=startup)
                    if startup:
                        raise error
        return commit

    def _record_retry(
        self,
        work_item: ExecutionWorkItem,
        error: Exception,
        *,
        startup: bool,
    ) -> None:
        count = self._failure_counts.get(work_item.client_order_id, 0) + 1
        self._failure_counts[work_item.client_order_id] = count
        delay_seconds = min(60.0, float(2 ** max(0, count - 1)))
        terminal = work_item.provisional_status in _TERMINAL_STATUSES
        retry_persisted = False
        retry_persistence_error: Optional[Exception] = None
        try:
            retry_persisted = (
                self._persistence.mark_execution_reconciliation_retry(
                    work_item.client_order_id,
                    error=f"{type(error).__name__}: {error}",
                    next_attempt_at=datetime.now(timezone.utc)
                    + timedelta(seconds=delay_seconds),
                )
            )
        except Exception as exc:
            retry_persistence_error = exc
        if not retry_persisted:
            self._request_pause()
            self._log(
                "error",
                {
                    "event": "authoritative_execution_retry_persistence_failed",
                    "client_order_id": work_item.client_order_id,
                    "error": (
                        str(retry_persistence_error)
                        if retry_persistence_error is not None
                        else "retry state update affected no row"
                    ),
                    "reconciliation_error": str(error),
                },
            )
        if startup or (terminal and count >= self.IMMEDIATE_RETRY_LIMIT):
            self._request_pause()
        self._log(
            "warning",
            {
                "event": "authoritative_execution_reconciliation_retry",
                "client_order_id": work_item.client_order_id,
                "attempt": count,
                "next_attempt_seconds": delay_seconds,
                "error": str(error),
            },
        )

    def _quarantine(self, client_order_id: str, reason: str) -> None:
        quarantine_persisted = False
        quarantine_persistence_error: Optional[Exception] = None
        try:
            quarantine_persisted = self._persistence.mark_execution_quarantined(
                client_order_id,
                reason=reason,
            )
        except Exception as exc:
            quarantine_persistence_error = exc
        self._request_pause()
        if not quarantine_persisted:
            self._log(
                "error",
                {
                    "event": "authoritative_execution_quarantine_persistence_failed",
                    "client_order_id": client_order_id,
                    "error": (
                        str(quarantine_persistence_error)
                        if quarantine_persistence_error is not None
                        else "quarantine state update affected no row"
                    ),
                    "reason": reason,
                },
            )
        self._log(
            "error",
            {
                "event": "authoritative_execution_quarantined",
                "client_order_id": client_order_id,
                "reason": reason,
            },
        )

    def _fetch_complete_pass(
        self,
        work_item: ExecutionWorkItem,
    ) -> tuple[AuthoritativeExecutionSummary, str, ExecutionWorkItem]:
        evidence = self._fetch_complete_evidence(work_item)
        after = evidence.after_order
        fills = evidence.fills
        venue_terms = evidence.venue_terms
        after_signature = evidence.order_signature
        accepted_size = venue_terms.accepted_base_size
        accepted_price = venue_terms.accepted_limit_price
        stored_size = (
            work_item.venue_accepted_size
            if work_item.venue_accepted_size is not None
            else work_item.intended_size
        )
        stored_price = work_item.venue_accepted_price

        effective_work_item = work_item
        revision_evidence: Optional[
            tuple[datetime, str, Mapping[str, Any]]
        ] = None
        if venue_terms.order_type is OrderType.MARKET:
            status = OrderStatus(str(after["status"]).upper())
            if not work_item.externally_created:
                raise ExecutionEvidenceConflict(
                    "internally owned order reported a market configuration"
                )
            if status not in _TERMINAL_STATUSES:
                raise IncompleteExecutionEvidence(
                    "external market order is not terminal"
                )
            if accepted_size != stored_size:
                raise ExecutionEvidenceConflict(
                    "external market order size changed from durable state"
                )
            if stored_price is not None:
                raise ExecutionEvidenceConflict(
                    "external market order has a durable accepted limit price"
                )
        elif stored_price is None:
            raise IncompleteExecutionEvidence(
                "local accepted venue price is unavailable"
            )

        if (
            venue_terms.order_type is not OrderType.MARKET
            and (
                accepted_size != stored_size
                or accepted_price != stored_price
            )
        ):
            if not work_item.externally_created:
                raise ExecutionEvidenceConflict(
                    ExecutionQuarantineReason
                    .INTERNAL_VENUE_TERMS_REVISION.value
                )
            if work_item.effect_status in {
                ExecutionEffectStatus.APPLIED,
                ExecutionEffectStatus.QUARANTINED,
            }:
                raise ExecutionEvidenceConflict(
                    "Coinbase terms changed after execution effects were finalized"
                )
            if accepted_price is None:
                raise IncompleteExecutionEvidence(
                    "changed limit order has no accepted price"
                )
            revision_evidence = self._accepted_revision_evidence(
                work_item,
                after,
                accepted_size=accepted_size,
                accepted_price=accepted_price,
            )
            effective_work_item = replace(
                work_item,
                venue_accepted_size=accepted_size,
                venue_accepted_price=accepted_price,
                venue_revision=work_item.venue_revision + 1,
            )

        summary = self._build_summary(
            effective_work_item,
            after,
            fills,
            venue_terms=venue_terms,
        )
        signature_payload = {
            "order": after_signature,
            "fill_set_digest": summary.fill_set_digest,
        }
        signature = hashlib.sha256(
            json.dumps(
                signature_payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        if revision_evidence is not None:
            accepted_at, evidence_digest, raw_revision = revision_evidence
            recorded = self._persistence.record_external_venue_order_revision(
                client_order_id=work_item.client_order_id,
                exchange_order_id=work_item.exchange_order_id,
                expected_venue_revision=work_item.venue_revision,
                expected_size=stored_size,
                expected_price=stored_price,
                accepted_size=accepted_size,
                accepted_price=accepted_price,
                replace_accept_timestamp=accepted_at,
                evidence_digest=evidence_digest,
                raw_revision=raw_revision,
            )
            if not recorded:
                raise IncompleteExecutionEvidence(
                    "local venue terms changed while revision evidence was committed"
                )
        return summary, signature, effective_work_item

    def _fetch_complete_evidence(
        self,
        work_item: ExecutionWorkItem,
    ) -> _CompleteExecutionEvidence:
        """Read one stable order aggregate around a complete fill page set."""

        before = self._fetch_order(work_item)
        fills = self._fetch_order_fills(work_item)
        after = self._fetch_order(work_item)
        before_signature = self._order_aggregate_signature(before)
        after_signature = self._order_aggregate_signature(after)
        if before_signature != after_signature:
            raise IncompleteExecutionEvidence(
                "Get Order aggregate changed while List Fills was paged"
            )
        venue_terms = _venue_order_terms(after)
        return _CompleteExecutionEvidence(
            before_order=before,
            after_order=after,
            fills=fills,
            venue_terms=venue_terms,
            order_signature=after_signature,
        )

    @staticmethod
    def _accepted_revision_evidence(
        work_item: ExecutionWorkItem,
        order: Mapping[str, Any],
        *,
        accepted_size: Decimal,
        accepted_price: Decimal,
    ) -> tuple[datetime, str, Mapping[str, Any]]:
        """Require one Coinbase-accepted edit matching the current REST terms."""

        raw_history = order.get("edit_history")
        if not isinstance(raw_history, list):
            raise ExecutionEvidenceConflict(
                "changed Coinbase terms have no accepted edit history"
            )
        matches: list[tuple[datetime, Mapping[str, Any]]] = []
        for raw_revision in raw_history:
            if not isinstance(raw_revision, Mapping):
                raise IncompleteExecutionEvidence(
                    "Get Order edit_history contains a non-object entry"
                )
            raw_size = raw_revision.get(
                "size",
                raw_revision.get("base_size"),
            )
            raw_price = raw_revision.get(
                "price",
                raw_revision.get("limit_price"),
            )
            if raw_size in (None, "") or raw_price in (None, ""):
                continue
            revision_size = _decimal(
                raw_size,
                label="order.edit_history.size",
                positive=True,
            )
            revision_price = _decimal(
                raw_price,
                label="order.edit_history.price",
                positive=True,
            )
            if (
                revision_size != accepted_size
                or revision_price != accepted_price
            ):
                continue
            accepted_at = _datetime(
                raw_revision.get("replace_accept_timestamp"),
                label="order.edit_history.replace_accept_timestamp",
            )
            if accepted_at is None:
                raise IncompleteExecutionEvidence(
                    "accepted edit history timestamp is unavailable"
                )
            matches.append((accepted_at, raw_revision))
        if not matches:
            raise ExecutionEvidenceConflict(
                "current Coinbase terms do not match accepted edit history"
            )
        accepted_at, raw_revision = max(matches, key=lambda item: item[0])
        evidence_payload = {
            "client_order_id": work_item.client_order_id,
            "exchange_order_id": work_item.exchange_order_id,
            "accepted_size": str(accepted_size),
            "accepted_price": str(accepted_price),
            "replace_accept_timestamp": accepted_at.isoformat(),
            "raw_revision": dict(raw_revision),
        }
        evidence_digest = hashlib.sha256(
            json.dumps(
                evidence_payload,
                default=str,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return accepted_at, evidence_digest, raw_revision

    def _fetch_order(self, work_item: ExecutionWorkItem) -> Dict[str, Any]:
        response = self._rest_client.get_order(work_item.exchange_order_id)
        payload = _mapping(response, label="Get Order response")
        order = payload.get("order", payload)
        order = _mapping(order, label="Get Order order")
        if str(order.get("order_id") or "") != work_item.exchange_order_id:
            raise ExecutionEvidenceConflict("Get Order exchange identity mismatch")
        reported_client_id = order.get("client_order_id")
        if (
            reported_client_id not in (None, "")
            and str(reported_client_id) != work_item.client_order_id
        ):
            raise ExecutionEvidenceConflict("Get Order client identity mismatch")
        if str(order.get("product_id") or "") != work_item.product_id:
            raise ExecutionEvidenceConflict("Get Order product identity mismatch")
        raw_side = order.get("side", order.get("order_side"))
        try:
            side = OrderSide(str(raw_side).upper())
        except ValueError as exc:
            raise IncompleteExecutionEvidence("Get Order side is invalid") from exc
        if side is not work_item.side:
            raise ExecutionEvidenceConflict("Get Order side identity mismatch")
        try:
            OrderStatus(str(order.get("status") or "").upper())
        except ValueError as exc:
            raise IncompleteExecutionEvidence("Get Order status is invalid") from exc
        return order

    def _fetch_order_fills(
        self,
        work_item: ExecutionWorkItem,
    ) -> tuple[AuthoritativeFill, ...]:
        by_entry: Dict[str, AuthoritativeFill] = {}
        cursor: Optional[str] = None
        seen_cursors: set[str] = set()
        for _page_number in range(1, self.FILL_PAGE_CEILING + 1):
            page = _mapping(
                self._rest_client.list_fills(
                    order_id=work_item.exchange_order_id,
                    cursor=cursor,
                    limit=self.FILL_PAGE_SIZE,
                ),
                label="List Fills page",
            )
            raw_fills = page.get("fills")
            if not isinstance(raw_fills, list):
                raise IncompleteExecutionEvidence(
                    "List Fills page omitted a valid fills list"
                )
            for raw_fill in raw_fills:
                fill = self._parse_fill(work_item, raw_fill)
                existing = by_entry.get(fill.exchange_entry_id)
                if existing is not None and existing != fill:
                    raise ExecutionEvidenceConflict(
                        "List Fills repeated an entry_id with different data"
                    )
                by_entry[fill.exchange_entry_id] = fill
            has_next = page.get("has_next", bool(raw_fills and page.get("cursor")))
            if not isinstance(has_next, bool):
                raise IncompleteExecutionEvidence(
                    "List Fills has_next is not a boolean"
                )
            if not has_next:
                break
            next_cursor = page.get("cursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                raise IncompleteExecutionEvidence(
                    "List Fills indicated another page without a cursor"
                )
            if next_cursor in seen_cursors:
                raise IncompleteExecutionEvidence(
                    "List Fills pagination repeated a cursor"
                )
            if not raw_fills:
                raise IncompleteExecutionEvidence(
                    "List Fills returned an empty intermediate page"
                )
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        else:
            raise IncompleteExecutionEvidence("List Fills hit its page ceiling")
        return tuple(by_entry[key] for key in sorted(by_entry))

    def _parse_fill(
        self,
        work_item: ExecutionWorkItem,
        raw_fill: Any,
    ) -> AuthoritativeFill:
        fill = _mapping(raw_fill, label="List Fills entry")
        entry_id = str(fill.get("entry_id") or "")
        trade_id = str(fill.get("trade_id") or "")
        exchange_order_id = str(fill.get("order_id") or "")
        if not entry_id or not trade_id:
            raise IncompleteExecutionEvidence("REST fill is missing entry/trade identity")
        if exchange_order_id != work_item.exchange_order_id:
            raise ExecutionEvidenceConflict("REST fill exchange order mismatch")
        if str(fill.get("product_id") or "") != work_item.product_id:
            raise ExecutionEvidenceConflict("REST fill product mismatch")
        try:
            side = OrderSide(str(fill.get("side") or "").upper())
        except ValueError as exc:
            raise IncompleteExecutionEvidence("REST fill side is invalid") from exc
        if side is not work_item.side:
            raise ExecutionEvidenceConflict("REST fill side mismatch")
        trade_type = fill.get("trade_type")
        if (
            trade_type not in (None, "")
            and str(trade_type).upper() != "FILL"
        ):
            raise ExecutionEvidenceConflict(
                "unsupported REST fill trade type"
            )
        size_in_quote = _boolean(
            fill.get("size_in_quote", False),
            label="fill.size_in_quote",
            default=False,
        )
        if size_in_quote:
            raise ExecutionEvidenceConflict(
                "Base-sized execution unexpectedly reports size_in_quote"
            )
        raw_commission = fill.get("commission")
        if raw_commission in (None, ""):
            raw_commission = fill.get("fee", 0)
        raw_liquidity = fill.get("liquidity_indicator")
        if raw_liquidity in (None, ""):
            raw_liquidity = fill.get("liquidity")
        return AuthoritativeFill(
            exchange_entry_id=entry_id,
            exchange_trade_id=trade_id,
            exchange_order_id=exchange_order_id,
            client_order_id=work_item.client_order_id,
            root_client_order_id=work_item.root_client_order_id,
            product_id=work_item.product_id,
            side=side,
            price=_decimal(fill.get("price"), label="fill.price", positive=True),
            size=_decimal(fill.get("size"), label="fill.size", positive=True),
            commission=_decimal(
                raw_commission,
                label="fill.commission",
                allow_negative=True,
            ),
            trade_time=_datetime(fill.get("trade_time"), label="fill.trade_time"),
            sequence_timestamp=_datetime(
                fill.get("sequence_timestamp"),
                label="fill.sequence_timestamp",
                required=False,
            ),
            liquidity_indicator=(
                str(raw_liquidity)
                if raw_liquidity not in (None, "")
                else None
            ),
            size_in_quote=False,
            raw_payload=fill,
        )

    def _build_summary(
        self,
        work_item: ExecutionWorkItem,
        order: Mapping[str, Any],
        fills: tuple[AuthoritativeFill, ...],
        *,
        venue_terms: _VenueOrderTerms,
    ) -> AuthoritativeExecutionSummary:
        accepted_size = (
            work_item.venue_accepted_size
            if work_item.venue_accepted_size is not None
            else work_item.intended_size
        )
        accepted_price = work_item.venue_accepted_price
        if (
            accepted_size != venue_terms.accepted_base_size
            or accepted_price != venue_terms.accepted_limit_price
        ):
            raise ExecutionEvidenceConflict(
                "REST venue terms changed before summary construction"
            )
        if (
            venue_terms.order_type is not OrderType.MARKET
            and accepted_price is None
        ):
            raise IncompleteExecutionEvidence(
                "local accepted venue price is unavailable"
            )
        status = OrderStatus(str(order["status"]).upper())
        filled_size = _decimal(
            order.get("filled_size", order.get("cumulative_quantity", 0)),
            label="order.filled_size",
        )
        fill_count = _nonnegative_int(
            order.get("number_of_fills", 0),
            label="order.number_of_fills",
        )
        outstanding_hold = _decimal(
            order.get("outstanding_hold_amount", 0),
            label="order.outstanding_hold_amount",
        )
        if len(fills) != fill_count:
            raise IncompleteExecutionEvidence(
                "REST order fill count does not match the complete fill page set"
            )
        exact_size = sum((fill.size for fill in fills), Decimal(0))
        if exact_size != filled_size:
            raise IncompleteExecutionEvidence(
                "REST order filled_size does not match exact fill sizes"
            )
        if status in _TERMINAL_STATUSES and outstanding_hold != 0:
            raise IncompleteExecutionEvidence(
                "terminal order still reports an outstanding hold"
            )

        weighted_average = Decimal(0)
        if exact_size > 0:
            weighted_average = sum(
                (fill.price * fill.size for fill in fills),
                Decimal(0),
            ) / exact_size
            reported_average = _decimal(
                order.get("average_filled_price", order.get("avg_price", 0)),
                label="order.average_filled_price",
            )
            tolerance = self._product_increment(
                work_item.product_id,
                "price_increment",
                Decimal("0.00000001"),
            )
            if reported_average > 0 and abs(reported_average - weighted_average) > tolerance:
                raise IncompleteExecutionEvidence(
                    "REST order average price disagrees with exact fill VWAP"
                )

        base_increment = self._product_increment(
            work_item.product_id,
            "base_increment",
            Decimal("0.00000001"),
        )
        if (
            accepted_size > 0
            and filled_size - accepted_size >= base_increment
        ):
            raise ExecutionEvidenceConflict(
                "exact filled size exceeds the accepted base size"
            )
        if (
            status is OrderStatus.FILLED
            and accepted_size > 0
            and abs(filled_size - accepted_size) >= base_increment
        ):
            raise IncompleteExecutionEvidence(
                "FILLED order size disagrees with the accepted base size"
            )
        remaining = max(Decimal(0), accepted_size - filled_size)
        total_commission = sum(
            (fill.commission for fill in fills),
            Decimal(0),
        )
        raw_reported_fees = order.get("total_fees")
        if raw_reported_fees in (None, ""):
            raw_reported_fees = order.get("fee", 0)
        reported_fees = _decimal(
            raw_reported_fees,
            label="order.total_fees",
            allow_negative=True,
        )
        if reported_fees != total_commission:
            raise IncompleteExecutionEvidence(
                "REST order total_fees does not match exact fill commissions"
            )
        fill_digest_payload = [
            {
                "entry_id": fill.exchange_entry_id,
                "trade_id": fill.exchange_trade_id,
                "price": str(fill.price),
                "size": str(fill.size),
                "commission": str(fill.commission),
                "trade_time": fill.trade_time.isoformat(),
                "sequence_timestamp": (
                    fill.sequence_timestamp.isoformat()
                    if fill.sequence_timestamp is not None
                    else None
                ),
                "liquidity_indicator": fill.liquidity_indicator,
                "size_in_quote": fill.size_in_quote,
            }
            for fill in fills
        ]
        fill_set_digest = hashlib.sha256(
            json.dumps(
                fill_digest_payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return AuthoritativeExecutionSummary(
            client_order_id=work_item.client_order_id,
            root_client_order_id=work_item.root_client_order_id,
            exchange_order_id=work_item.exchange_order_id,
            product_id=work_item.product_id,
            side=work_item.side,
            status=status,
            intended_size=accepted_size,
            filled_size=filled_size,
            remaining_size=remaining,
            fill_count=fill_count,
            weighted_average_price=weighted_average,
            total_commission=total_commission,
            outstanding_hold_amount=outstanding_hold,
            settled=_boolean(order.get("settled"), label="order.settled"),
            fill_set_digest=fill_set_digest,
            fills=fills,
            accepted_limit_price=accepted_price,
        )

    def _product_increment(
        self,
        product_id: str,
        field: str,
        fallback: Decimal,
    ) -> Decimal:
        try:
            metadata = self._product_metadata_reader(product_id)
            value = metadata.get(field) if isinstance(metadata, Mapping) else None
            if value not in (None, ""):
                parsed = _decimal(value, label=f"product.{field}", positive=True)
                return parsed
        except Exception:
            pass
        return fallback

    @staticmethod
    def _order_aggregate_signature(order: Mapping[str, Any]) -> Dict[str, Any]:
        venue_terms = _venue_order_terms(order)
        raw_total_fees = order.get("total_fees")
        if raw_total_fees in (None, ""):
            raw_total_fees = order.get("fee", 0)
        return {
            "order_id": str(order.get("order_id") or ""),
            "client_order_id": str(order.get("client_order_id") or ""),
            "status": str(order.get("status") or "").upper(),
            "filled_size": str(
                _decimal(
                    order.get("filled_size", order.get("cumulative_quantity", 0)),
                    label="order.filled_size",
                )
            ),
            "number_of_fills": _nonnegative_int(
                order.get("number_of_fills", 0),
                label="order.number_of_fills",
            ),
            "average_filled_price": str(
                _decimal(
                    order.get("average_filled_price", order.get("avg_price", 0)),
                    label="order.average_filled_price",
                )
            ),
            "total_fees": str(
                _decimal(
                    raw_total_fees,
                    label="order.total_fees",
                    allow_negative=True,
                )
            ),
            "outstanding_hold_amount": str(
                _decimal(
                    order.get("outstanding_hold_amount", 0),
                    label="order.outstanding_hold_amount",
                )
            ),
            "settled": _boolean(order.get("settled"), label="order.settled"),
            "order_type": venue_terms.order_type.value,
            "accepted_size": str(venue_terms.accepted_base_size),
            "accepted_price": (
                str(venue_terms.accepted_limit_price)
                if venue_terms.accepted_limit_price is not None
                else None
            ),
        }

    def _poll_loop(self) -> None:
        next_account_scan = datetime.now(timezone.utc) + timedelta(
            seconds=self.ACCOUNT_SCAN_SECONDS
        )
        while not self._shutdown.wait(self.DUE_POLL_SECONDS):
            now = datetime.now(timezone.utc)
            try:
                due = self._persistence.list_due_execution_work(now=now, limit=100)
                for work_item in due:
                    self.request(work_item.client_order_id, allow_automation=False)
            except Exception as exc:
                self._request_pause()
                self._log(
                    "error",
                    {
                        "event": "execution_reconciliation_due_scan_failed",
                        "error": str(exc),
                    },
                )
            if now >= next_account_scan:
                try:
                    self._scan_account_fills(now)
                except Exception as exc:
                    self._log(
                        "warning",
                        {
                            "event": "execution_reconciliation_account_scan_failed",
                            "error": str(exc),
                        },
                    )
                next_account_scan = now + timedelta(seconds=self.ACCOUNT_SCAN_SECONDS)

    def _scan_account_fills(self, now: datetime) -> None:
        if self._rest_client is None:
            return
        since = (
            self._last_account_scan - self.ACCOUNT_SCAN_OVERLAP
            if self._last_account_scan is not None
            else now - self.ACCOUNT_SCAN_LOOKBACK
        )
        cursor: Optional[str] = None
        seen_cursors: set[str] = set()
        owned: set[str] = set()
        for _page in range(self.FILL_PAGE_CEILING):
            page = _mapping(
                self._rest_client.list_fills(
                    start_date=since.isoformat(),
                    end_date=now.isoformat(),
                    cursor=cursor,
                    limit=self.FILL_PAGE_SIZE,
                ),
                label="account List Fills page",
            )
            fills = page.get("fills")
            if not isinstance(fills, list):
                raise IncompleteExecutionEvidence(
                    "account List Fills omitted a fills list"
                )
            for fill in fills:
                if not isinstance(fill, Mapping):
                    raise IncompleteExecutionEvidence(
                        "account List Fills contained a malformed entry"
                    )
                exchange_entry_id = str(fill.get("entry_id") or "")
                if not exchange_entry_id:
                    raise IncompleteExecutionEvidence(
                        "account List Fills entry omitted entry_id"
                    )
                if self._persistence.find_fill_by_exchange_entry_id(
                    exchange_entry_id
                ) is not None:
                    continue
                exchange_order_id = str(fill.get("order_id") or "")
                if not exchange_order_id:
                    continue
                client_order_id = (
                    self._persistence.find_client_order_id_by_exchange_order_id(
                        exchange_order_id
                    )
                )
                if client_order_id:
                    owned.add(client_order_id)
            has_next = page.get("has_next", bool(fills and page.get("cursor")))
            if has_next is False:
                break
            next_cursor = page.get("cursor")
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or next_cursor in seen_cursors
            ):
                raise IncompleteExecutionEvidence(
                    "account List Fills pagination was not complete"
                )
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        else:
            raise IncompleteExecutionEvidence(
                "account List Fills hit its page ceiling"
            )
        for client_order_id in owned:
            self._persistence.request_execution_reconciliation(
                client_order_id,
                reason=ExecutionReconciliationReason.PERIODIC_FILL.value,
            )
            self.request(client_order_id, allow_automation=False)
        self._last_account_scan = now
