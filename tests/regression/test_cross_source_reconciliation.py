"""Regression tests for authoritative REST execution reconciliation."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from business.execution_reconciliation import (
    ExecutionEvidenceConflict,
    ExecutionReconciler,
)
from core.enums import (
    ExecutionEffectStatus,
    ExecutionObservationSource,
    ExecutionQuarantineReason,
    ExecutionReconciliationReason,
    ExecutionSyncStatus,
    OrderSide,
    OrderStatus,
    StealthOrderStatus,
)
from core.models import (
    AuthoritativeExecutionSummary,
    AuthoritativeFill,
    ExecutionQuarantineContext,
    ExecutionQuarantineResolution,
    ExecutionWorkItem,
    HotpointAcceptedPlacement,
    OrderExecutionObservation,
    OrderObservationMetadata,
    ReconciliationPassCommit,
)
from core.periodic_reconciler import PeriodicReconciler
from database import order as order_db
from database.database import PostgresDB
from database.execution_persistence import DatabaseOrderPersistenceAdapter
from core.exceptions import DatabaseTransactionError


pytestmark = pytest.mark.regression


def _fill(
    client_order_id: str,
    *,
    entry_id: str = "entry-1",
    trade_id: str = "trade-1",
    size: str = "1",
    price: str = "100",
    commission: str = "0.25",
    trade_time: datetime | None = None,
    sequence_timestamp: datetime | None = None,
    liquidity_indicator: str | None = "MAKER",
) -> AuthoritativeFill:
    return AuthoritativeFill(
        exchange_entry_id=entry_id,
        exchange_trade_id=trade_id,
        exchange_order_id=f"exchange-{client_order_id}",
        client_order_id=client_order_id,
        root_client_order_id=client_order_id,
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        price=Decimal(price),
        size=Decimal(size),
        commission=Decimal(commission),
        trade_time=(
            trade_time
            if trade_time is not None
            else datetime(2026, 11, 28, tzinfo=timezone.utc)
        ),
        sequence_timestamp=sequence_timestamp,
        liquidity_indicator=liquidity_indicator,
        size_in_quote=False,
        raw_payload={"entry_id": entry_id},
    )


def _summary(
    client_order_id: str,
    *,
    status: OrderStatus = OrderStatus.FILLED,
    fills: tuple[AuthoritativeFill, ...] | None = None,
    digest: str = "digest-1",
) -> AuthoritativeExecutionSummary:
    exact_fills = fills if fills is not None else (_fill(client_order_id),)
    filled_size = sum((fill.size for fill in exact_fills), Decimal(0))
    total_commission = sum(
        (fill.commission for fill in exact_fills),
        Decimal(0),
    )
    weighted_price = Decimal(0)
    if filled_size:
        weighted_price = sum(
            (fill.price * fill.size for fill in exact_fills),
            Decimal(0),
        ) / filled_size
    return AuthoritativeExecutionSummary(
        client_order_id=client_order_id,
        root_client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        status=status,
        intended_size=Decimal("1"),
        filled_size=filled_size,
        remaining_size=max(Decimal(0), Decimal("1") - filled_size),
        fill_count=len(exact_fills),
        weighted_average_price=weighted_price,
        total_commission=total_commission,
        outstanding_hold_amount=Decimal(0),
        settled=True,
        fill_set_digest=digest,
        fills=exact_fills,
        accepted_limit_price=Decimal("100"),
    )


def _work_item(client_order_id: str) -> ExecutionWorkItem:
    return ExecutionWorkItem(
        client_order_id=client_order_id,
        root_client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        intended_size=Decimal("1"),
        observation_revision=1,
        provisional_status=OrderStatus.FILLED,
        sync_status=ExecutionSyncStatus.PENDING,
        effect_status=ExecutionEffectStatus.NONE,
        last_complete_signature=None,
        stable_pass_count=0,
        last_complete_pass_at=None,
        venue_accepted_size=Decimal("1"),
        venue_accepted_price=Decimal("100"),
    )


def _execution_quarantine_context(
    client_order_id: str,
) -> ExecutionQuarantineContext:
    work_item = replace(
        _work_item(client_order_id),
        provisional_status=OrderStatus.OPEN,
        sync_status=ExecutionSyncStatus.QUARANTINED,
        effect_status=ExecutionEffectStatus.QUARANTINED,
        sync_reason=ExecutionReconciliationReason.VENUE_TERMS_REVISION,
        quarantine_reason=(
            ExecutionQuarantineReason.INTERNAL_VENUE_TERMS_REVISION.value
        ),
    )
    return ExecutionQuarantineContext(
        work_item=work_item,
        parent_status=OrderStatus.OPEN,
        parent_size=Decimal("1"),
        parent_price=Decimal("100"),
        execution_owner_client_order_id=client_order_id,
        stealth_order_id=client_order_id,
        stealth_status=StealthOrderStatus.REVEALED,
        stealth_total_size=Decimal("1"),
        stealth_revealed_size=Decimal("1"),
        stealth_remaining_size=Decimal("0"),
        stealth_executed_size=Decimal("0"),
        stealth_limit_price=Decimal("100"),
        active_placement_client_order_id=client_order_id,
        active_exchange_order_id=f"exchange-{client_order_id}",
        active_exchange_price=Decimal("100"),
        pending_rearm=False,
        operator_cancel_requested=False,
        local_fill_count=0,
        venue_revision_audit_count=0,
        filled_follow_up_decision=None,
        updated_at=datetime(2026, 12, 1, 10, tzinfo=timezone.utc),
    )


class _ServicePersistence:
    def __init__(self, work_item: ExecutionWorkItem) -> None:
        self.work_item = work_item
        self.summary: AuthoritativeExecutionSummary | None = None
        self.marked_digest: str | None = None
        self.retry_errors: list[str] = []
        self.revision_calls: list[dict] = []
        self.quarantine_reasons: list[str] = []
        self.pass_work_item: ExecutionWorkItem | None = None
        self.quarantine_context: ExecutionQuarantineContext | None = None
        self.reviewed_revisions = []
        self.quarantine_resolution: ExecutionQuarantineResolution | None = None

    def get_execution_work_item(self, _client_order_id: str):
        return self.work_item

    def record_execution_reconciliation_pass(self, **kwargs):
        self.pass_work_item = kwargs["work_item"]
        self.summary = kwargs["summary"]
        return ReconciliationPassCommit(
            sync_status=ExecutionSyncStatus.CONVERGED,
            effect_status=ExecutionEffectStatus.PENDING,
            stable_pass_count=2,
            newly_inserted_fills=self.summary.fills,
            converged_summary=self.summary,
        )

    def mark_execution_effect_applied(self, _client_order_id, *, fill_set_digest):
        self.marked_digest = fill_set_digest
        return True

    def mark_execution_reconciliation_retry(
        self,
        _client_order_id,
        *,
        error,
        next_attempt_at,
    ):
        del next_attempt_at
        self.retry_errors.append(error)
        return True

    def record_external_venue_order_revision(self, **kwargs):
        self.revision_calls.append(kwargs)
        return True

    def mark_execution_quarantined(self, *_args, **kwargs):
        self.quarantine_reasons.append(kwargs["reason"])
        return True

    def get_execution_quarantine_context(self, _client_order_id):
        return self.quarantine_context

    def list_execution_recovery_contexts(self):
        return (
            ()
            if self.quarantine_context is None
            else (self.quarantine_context,)
        )

    def get_execution_quarantine_resolution(
        self,
        _client_order_id,
        *,
        review_digest,
    ):
        resolution = self.quarantine_resolution
        if resolution is None or resolution.review_digest != review_digest:
            return None
        return resolution

    def record_reviewed_internal_venue_order_revision(self, review):
        self.reviewed_revisions.append(review)
        resolution = ExecutionQuarantineResolution(
            client_order_id=review.context.work_item.client_order_id,
            review_digest=review.review_digest,
            changed=True,
            sync_status=ExecutionSyncStatus.PENDING,
            effect_status=ExecutionEffectStatus.NONE,
            venue_revision=(review.context.work_item.venue_revision + 1),
        )
        self.quarantine_resolution = resolution
        return resolution


class _PagedRest:
    def __init__(
        self,
        client_order_id: str,
        *,
        accepted_size: str = "1",
        accepted_price: str = "100",
        status: str = "FILLED",
        edit_history: list[dict] | None = None,
        total_fees: str = "0.25",
        commission: str = "0.125",
    ) -> None:
        self.client_order_id = client_order_id
        self.accepted_size = accepted_size
        self.accepted_price = accepted_price
        self.status = status
        self.edit_history = edit_history if edit_history is not None else []
        self.total_fees = total_fees
        self.commission = commission
        self.list_calls: list[dict] = []

    def get_order(self, order_id: str):
        return {
            "order": {
                "order_id": order_id,
                "client_order_id": self.client_order_id,
                "product_id": "BTC-USDC",
                "side": "BUY",
                "status": self.status,
                "filled_size": "1",
                "number_of_fills": 2,
                "average_filled_price": "100.6",
                "total_fees": self.total_fees,
                "outstanding_hold_amount": "0",
                "settled": self.status == "FILLED",
                "order_configuration": {
                    "limit_limit_gtc": {
                        "base_size": self.accepted_size,
                        "limit_price": self.accepted_price,
                    }
                },
                "edit_history": self.edit_history,
            }
        }

    def list_fills(self, **kwargs):
        self.list_calls.append(kwargs)
        cursor = kwargs.get("cursor")
        if cursor is None:
            return {
                "fills": [self._raw_fill("entry-1", "trade-1", "0.4", "100")],
                "cursor": "next-page",
                "has_next": True,
            }
        return {
            "fills": [self._raw_fill("entry-2", "trade-2", "0.6", "101")],
            "has_next": False,
        }

    def _raw_fill(self, entry_id, trade_id, size, price):
        return {
            "entry_id": entry_id,
            "trade_id": trade_id,
            "order_id": f"exchange-{self.client_order_id}",
            "product_id": "BTC-USDC",
            "side": "BUY",
            "price": price,
            "size": size,
            "commission": self.commission,
            "trade_type": "FILL",
            "trade_time": "2026-11-28T00:00:00Z",
            "size_in_quote": False,
        }


class _BaseSizedMarketRest(_PagedRest):
    """Return one base-sized market configuration through the same fill API."""

    def __init__(
        self,
        client_order_id: str,
        *,
        accepted_size: str = "1",
        status: str = "FILLED",
        configuration: dict | None = None,
    ) -> None:
        super().__init__(
            client_order_id,
            accepted_size=accepted_size,
            status=status,
        )
        self.configuration = configuration or {
            "market_market_ioc": {"base_size": accepted_size}
        }

    def get_order(self, order_id: str):
        response = super().get_order(order_id)
        response["order"]["order_type"] = "MARKET"
        response["order"]["order_configuration"] = self.configuration
        return response


def _external_market_work_item(
    client_order_id: str,
    *,
    accepted_size: str = "1",
    accepted_price: Decimal | None = None,
) -> ExecutionWorkItem:
    return replace(
        _work_item(client_order_id),
        intended_size=Decimal(accepted_size),
        venue_accepted_size=Decimal(accepted_size),
        venue_accepted_price=accepted_price,
        externally_created=True,
    )


def test_exact_service_pages_fills_and_delivers_only_committed_entries() -> None:
    client_order_id = "service-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    rest = _PagedRest(client_order_id)
    committed = Mock()
    terminal = Mock(return_value=True)
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=committed,
        on_execution_converged=terminal,
        product_metadata_reader=lambda _product_id: {
            "base_increment": "0.0001",
            "price_increment": "0.01",
        },
        request_pause=Mock(),
        log_callback=Mock(),
    )

    result = reconciler.reconcile_once(
        client_order_id,
        allow_automation=True,
        startup=False,
    )

    assert result is not None
    assert [call.get("cursor") for call in rest.list_calls] == [None, "next-page"]
    assert persistence.summary is not None
    assert persistence.summary.filled_size == Decimal("1.0")
    assert persistence.summary.weighted_average_price == Decimal("100.6")
    assert committed.call_count == 2
    assert all(call.args[1] is True for call in committed.call_args_list)
    terminal.assert_called_once_with(persistence.summary)
    assert persistence.marked_digest == persistence.summary.fill_set_digest


def test_exact_service_converges_external_base_sized_market_without_automation(
) -> None:
    client_order_id = "external-market-order"
    persistence = _ServicePersistence(
        _external_market_work_item(client_order_id)
    )
    committed = Mock()
    terminal = Mock(return_value=True)
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=_BaseSizedMarketRest(client_order_id),
        on_fill_committed=committed,
        on_execution_converged=terminal,
        product_metadata_reader=lambda _product_id: {
            "base_increment": "0.0001",
            "price_increment": "0.01",
        },
        request_pause=Mock(),
        log_callback=Mock(),
    )

    result = reconciler.reconcile_once(
        client_order_id,
        allow_automation=True,
        startup=False,
    )

    assert result is not None
    assert persistence.summary is not None
    assert persistence.summary.intended_size == Decimal("1")
    assert persistence.summary.accepted_limit_price is None
    assert persistence.summary.filled_size == Decimal("1.0")
    assert committed.call_count == 2
    assert all(call.args[1] is False for call in committed.call_args_list)
    terminal.assert_called_once_with(persistence.summary)


def test_internal_market_configuration_quarantines_without_effects() -> None:
    client_order_id = "internal-market-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    pause = Mock()
    committed = Mock()
    terminal = Mock(return_value=True)
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=_BaseSizedMarketRest(client_order_id),
        on_fill_committed=committed,
        on_execution_converged=terminal,
        product_metadata_reader=lambda _product_id: {},
        request_pause=pause,
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=True,
        startup=False,
    ) is None
    assert persistence.quarantine_reasons == [
        "internally owned order reported a market configuration"
    ]
    committed.assert_not_called()
    terminal.assert_not_called()
    pause.assert_called_once_with()


@pytest.mark.parametrize(
    ("work_item", "rest", "expected_error", "quarantined"),
    [
        (
            _external_market_work_item("nonterminal-market"),
            _BaseSizedMarketRest("nonterminal-market", status="OPEN"),
            "external market order is not terminal",
            False,
        ),
        (
            _external_market_work_item("quote-sized-market"),
            _BaseSizedMarketRest(
                "quote-sized-market",
                configuration={
                    "market_market_ioc": {"quote_size": "100"}
                },
            ),
            "exactly one base-sized configuration",
            False,
        ),
        (
            _external_market_work_item(
                "market-size-conflict",
                accepted_size="2",
            ),
            _BaseSizedMarketRest("market-size-conflict"),
            "external market order size changed from durable state",
            True,
        ),
        (
            _external_market_work_item(
                "market-price-conflict",
                accepted_price=Decimal("100"),
            ),
            _BaseSizedMarketRest("market-price-conflict"),
            "external market order has a durable accepted limit price",
            True,
        ),
    ],
)
def test_market_configuration_failures_remain_fail_closed(
    work_item,
    rest,
    expected_error,
    quarantined,
) -> None:
    persistence = _ServicePersistence(work_item)
    pause = Mock()
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=pause,
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        work_item.client_order_id,
        allow_automation=False,
        startup=False,
    ) is None
    if quarantined:
        assert persistence.quarantine_reasons == [expected_error]
        assert persistence.retry_errors == []
        pause.assert_called_once_with()
    else:
        assert persistence.quarantine_reasons == []
        assert len(persistence.retry_errors) == 1
        assert expected_error in persistence.retry_errors[0]


def test_external_market_quote_sized_fill_quarantines() -> None:
    client_order_id = "market-quote-sized-fill"
    persistence = _ServicePersistence(
        _external_market_work_item(client_order_id)
    )
    rest = _BaseSizedMarketRest(client_order_id)
    raw_fill = rest._raw_fill
    rest._raw_fill = lambda *args: {
        **raw_fill(*args),
        "size_in_quote": True,
    }
    pause = Mock()
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=pause,
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    ) is None
    assert persistence.quarantine_reasons == [
        "Base-sized execution unexpectedly reports size_in_quote"
    ]
    pause.assert_called_once_with()


def test_exact_service_preserves_signed_realized_commission() -> None:
    client_order_id = "signed-commission-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    rest = _PagedRest(
        client_order_id,
        total_fees="-0.25",
        commission="-0.125",
    )
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {
            "base_increment": "0.0001",
            "price_increment": "0.01",
        },
        request_pause=Mock(),
        log_callback=Mock(),
    )

    result = reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    )

    assert result is not None
    assert persistence.summary is not None
    assert persistence.summary.total_commission == Decimal("-0.250")
    assert {
        fill.commission for fill in persistence.summary.fills
    } == {Decimal("-0.125")}


def test_signed_order_total_must_match_exact_fill_commissions() -> None:
    client_order_id = "signed-commission-mismatch"
    persistence = _ServicePersistence(_work_item(client_order_id))
    rest = _PagedRest(
        client_order_id,
        total_fees="-0.20",
        commission="-0.125",
    )
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=Mock(),
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    ) is None
    assert persistence.summary is None
    assert persistence.retry_errors


@pytest.mark.parametrize("commission", ("NaN", "Infinity", "-Infinity"))
def test_nonfinite_signed_commission_remains_invalid(commission) -> None:
    client_order_id = f"nonfinite-commission-{commission}"
    persistence = _ServicePersistence(_work_item(client_order_id))
    rest = _PagedRest(
        client_order_id,
        total_fees=commission,
        commission=commission,
    )
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=Mock(),
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    ) is None
    assert persistence.summary is None
    assert persistence.retry_errors


def test_external_accepted_edit_revises_current_terms_without_changing_intent() -> None:
    client_order_id = "external-edited-order"
    original = replace(
        _work_item(client_order_id),
        intended_size=Decimal("10"),
        venue_accepted_size=Decimal("10"),
        venue_accepted_price=Decimal("100"),
        externally_created=True,
        provisional_status=OrderStatus.OPEN,
    )
    persistence = _ServicePersistence(original)
    rest = _PagedRest(
        client_order_id,
        accepted_size="5",
        accepted_price="101",
        status="OPEN",
        edit_history=[
            {
                "price": "101",
                "size": "5",
                "replace_accept_timestamp": "2026-12-01T10:10:22.705413986Z",
            }
        ],
    )
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {
            "base_increment": "0.0001",
            "price_increment": "0.01",
        },
        request_pause=Mock(),
        log_callback=Mock(),
    )

    result = reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    )

    assert result is not None
    assert original.intended_size == Decimal("10")
    assert len(persistence.revision_calls) == 1
    assert persistence.revision_calls[0]["expected_size"] == Decimal("10")
    assert persistence.revision_calls[0]["accepted_size"] == Decimal("5")
    assert persistence.revision_calls[0]["accepted_price"] == Decimal("101")
    assert persistence.pass_work_item is not None
    assert persistence.pass_work_item.intended_size == Decimal("10")
    assert persistence.pass_work_item.venue_accepted_size == Decimal("5")
    assert persistence.summary is not None
    assert persistence.summary.intended_size == Decimal("5")
    assert persistence.summary.remaining_size == Decimal("4.0")
    assert persistence.summary.accepted_limit_price == Decimal("101")


def test_internal_order_term_change_is_quarantined_without_revision() -> None:
    client_order_id = "internal-edited-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    rest = _PagedRest(
        client_order_id,
        accepted_size="2",
        accepted_price="100",
        status="OPEN",
        edit_history=[
            {
                "price": "100",
                "size": "2",
                "replace_accept_timestamp": "2026-12-01T10:10:22Z",
            }
        ],
    )
    pause = Mock()
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=pause,
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    ) is None
    assert persistence.revision_calls == []
    assert persistence.quarantine_reasons == [
        "Coinbase terms changed for an internally owned order"
    ]
    pause.assert_called_once_with()


def _review_reconciler(
    persistence: _ServicePersistence,
    rest: _PagedRest,
) -> ExecutionReconciler:
    return ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=Mock(),
        log_callback=Mock(),
    )


def test_reviewed_internal_price_edit_freezes_terminal_fill_evidence() -> None:
    client_order_id = "reviewed-internal-price-edit"
    persistence = _ServicePersistence(_work_item(client_order_id))
    persistence.quarantine_context = _execution_quarantine_context(
        client_order_id
    )
    rest = _PagedRest(
        client_order_id,
        accepted_price="99",
        edit_history=[{
            "price": "99",
            "size": "1",
            "replace_accept_timestamp": "2026-12-01T10:10:22Z",
        }],
    )
    reconciler = _review_reconciler(persistence, rest)

    review = reconciler.review_internal_price_revision(client_order_id)

    assert review.context is persistence.quarantine_context
    assert review.summary.status is OrderStatus.FILLED
    assert review.summary.settled is True
    assert review.summary.filled_size == Decimal("1.0")
    assert review.summary.accepted_limit_price == Decimal("99")
    assert len(review.review_digest) == 64
    assert persistence.reviewed_revisions == []
    assert persistence.revision_calls == []


def test_reviewed_internal_price_edit_rejects_size_change() -> None:
    client_order_id = "reviewed-size-change"
    persistence = _ServicePersistence(_work_item(client_order_id))
    persistence.quarantine_context = _execution_quarantine_context(
        client_order_id
    )
    rest = _PagedRest(
        client_order_id,
        accepted_size="2",
        accepted_price="99",
        edit_history=[{
            "price": "99",
            "size": "2",
            "replace_accept_timestamp": "2026-12-01T10:10:22Z",
        }],
    )
    reconciler = _review_reconciler(persistence, rest)

    with pytest.raises(
        ExecutionEvidenceConflict,
        match="price-only venue revision",
    ):
        reconciler.review_internal_price_revision(client_order_id)

    assert persistence.reviewed_revisions == []


def test_execution_quarantine_resolution_rejects_changed_review_digest() -> None:
    client_order_id = "review-digest-changed"
    persistence = _ServicePersistence(_work_item(client_order_id))
    persistence.quarantine_context = _execution_quarantine_context(
        client_order_id
    )
    rest = _PagedRest(
        client_order_id,
        accepted_price="99",
        edit_history=[{
            "price": "99",
            "size": "1",
            "replace_accept_timestamp": "2026-12-01T10:10:22Z",
        }],
    )
    reconciler = _review_reconciler(persistence, rest)
    review = reconciler.review_internal_price_revision(client_order_id)
    rest.accepted_price = "98"
    rest.edit_history = [{
        "price": "98",
        "size": "1",
        "replace_accept_timestamp": "2026-12-01T10:11:22Z",
    }]

    with pytest.raises(
        ExecutionEvidenceConflict,
        match="evidence changed after review",
    ):
        reconciler.resolve_internal_price_revision(
            client_order_id,
            expected_review_digest=review.review_digest,
        )

    assert persistence.reviewed_revisions == []


def test_execution_quarantine_resolution_queues_existing_reconciler_safely() -> None:
    client_order_id = "resolved-internal-price-edit"
    persistence = _ServicePersistence(_work_item(client_order_id))
    persistence.quarantine_context = _execution_quarantine_context(
        client_order_id
    )
    rest = _PagedRest(
        client_order_id,
        accepted_price="99",
        edit_history=[{
            "price": "99",
            "size": "1",
            "replace_accept_timestamp": "2026-12-01T10:10:22Z",
        }],
    )
    reconciler = _review_reconciler(persistence, rest)
    review = reconciler.review_internal_price_revision(client_order_id)
    reconciler.request = Mock(return_value=True)

    resolution = reconciler.resolve_internal_price_revision(
        client_order_id,
        expected_review_digest=review.review_digest,
    )

    assert resolution.changed is True
    assert resolution.sync_status is ExecutionSyncStatus.PENDING
    assert resolution.effect_status is ExecutionEffectStatus.NONE
    assert resolution.reconciliation_queued is True
    assert len(persistence.reviewed_revisions) == 1
    assert (
        persistence.reviewed_revisions[0].review_digest
        == review.review_digest
    )
    reconciler.request.assert_called_once_with(
        client_order_id,
        allow_automation=False,
    )


def test_external_unverified_term_change_is_quarantined() -> None:
    client_order_id = "unverified-external-edit"
    work_item = replace(
        _work_item(client_order_id),
        externally_created=True,
    )
    persistence = _ServicePersistence(work_item)
    rest = _PagedRest(
        client_order_id,
        accepted_size="2",
        accepted_price="100",
        status="OPEN",
        edit_history=[],
    )
    pause = Mock()
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=pause,
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    ) is None
    assert persistence.revision_calls == []
    assert persistence.quarantine_reasons == [
        "current Coinbase terms do not match accepted edit history"
    ]
    pause.assert_called_once_with()


def test_exact_service_retries_incomplete_page_without_delivering_effects() -> None:
    client_order_id = "incomplete-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    rest = _PagedRest(client_order_id)
    rest.list_fills = Mock(
        return_value={"fills": [], "cursor": None, "has_next": True}
    )
    committed = Mock()
    terminal = Mock(return_value=True)
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=committed,
        on_execution_converged=terminal,
        product_metadata_reader=lambda _product_id: {},
        request_pause=Mock(),
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=True,
        startup=False,
    ) is None
    assert persistence.retry_errors
    committed.assert_not_called()
    terminal.assert_not_called()


def test_quarantined_commit_delivers_fact_only_without_automation() -> None:
    client_order_id = "quarantined-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    rest = _PagedRest(client_order_id)
    committed = Mock()
    converged = Mock(return_value=True)
    pause = Mock()
    summary = _summary(client_order_id)
    persistence.record_execution_reconciliation_pass = Mock(
        return_value=ReconciliationPassCommit(
            sync_status=ExecutionSyncStatus.QUARANTINED,
            effect_status=ExecutionEffectStatus.QUARANTINED,
            stable_pass_count=1,
            newly_inserted_fills=summary.fills,
            converged_summary=None,
        )
    )
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=committed,
        on_execution_converged=converged,
        product_metadata_reader=lambda _product_id: {
            "base_increment": "0.0001",
            "price_increment": "0.01",
        },
        request_pause=pause,
        log_callback=Mock(),
    )

    result = reconciler.reconcile_once(
        client_order_id,
        allow_automation=True,
        startup=False,
    )

    assert result is not None
    assert result.sync_status is ExecutionSyncStatus.QUARANTINED
    assert committed.call_count == 1
    assert committed.call_args.args[1] is False
    converged.assert_not_called()
    pause.assert_called_once_with()


def test_retry_persistence_failure_pauses_instead_of_stranding_work() -> None:
    client_order_id = "retry-persistence-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    persistence.mark_execution_reconciliation_retry = Mock(return_value=False)
    rest = _PagedRest(client_order_id)
    rest.list_fills = Mock(
        return_value={"fills": [], "cursor": None, "has_next": True}
    )
    pause = Mock()
    log = Mock()
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=pause,
        log_callback=log,
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    ) is None
    pause.assert_called_once_with()
    assert any(
        call.args[1].get("event")
        == "authoritative_execution_retry_persistence_failed"
        for call in log.call_args_list
    )


def test_exact_service_accepts_documented_fee_field_aliases() -> None:
    client_order_id = "fee-alias-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    rest = _PagedRest(client_order_id)
    rest.get_order = Mock(
        return_value={
            "order": {
                "order_id": f"exchange-{client_order_id}",
                "client_order_id": client_order_id,
                "product_id": "BTC-USDC",
                "side": "BUY",
                "status": "FILLED",
                "filled_size": "1",
                "number_of_fills": 1,
                "average_filled_price": "100",
                "fee": "0.25",
                "outstanding_hold_amount": "0",
                "settled": True,
                "order_configuration": {
                    "limit_limit_gtc": {
                        "base_size": "1",
                        "limit_price": "100",
                    }
                },
                "edit_history": [],
            }
        }
    )
    rest.list_fills = Mock(
        return_value={
            "fills": [
                {
                    "entry_id": "entry-1",
                    "trade_id": "trade-1",
                    "order_id": f"exchange-{client_order_id}",
                    "product_id": "BTC-USDC",
                    "side": "BUY",
                    "price": "100",
                    "size": "1",
                    "fee": "0.25",
                    "liquidity": "TAKER",
                    "trade_time": "2026-11-28T00:00:00Z",
                    "size_in_quote": False,
                }
            ],
            "has_next": False,
        }
    )
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {
            "base_increment": "0.0001",
            "price_increment": "0.01",
        },
        request_pause=Mock(),
        log_callback=Mock(),
    )

    result = reconciler.reconcile_once(
        client_order_id,
        allow_automation=False,
        startup=False,
    )

    assert result is not None
    assert persistence.summary is not None
    assert persistence.summary.total_commission == Decimal("0.25")
    assert persistence.summary.fills[0].liquidity_indicator == "TAKER"


def test_unsupported_rest_fill_trade_type_quarantines_without_effects() -> None:
    client_order_id = "unsupported-trade-type-order"
    persistence = _ServicePersistence(_work_item(client_order_id))
    persistence.mark_execution_quarantined = Mock(return_value=True)
    rest = _PagedRest(client_order_id)
    raw_fill = rest._raw_fill
    rest._raw_fill = lambda *args: {
        **raw_fill(*args),
        "trade_type": "REVERSAL",
    }
    committed = Mock()
    converged = Mock(return_value=True)
    pause = Mock()
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=committed,
        on_execution_converged=converged,
        product_metadata_reader=lambda _product_id: {
            "base_increment": "0.0001",
            "price_increment": "0.01",
        },
        request_pause=pause,
        log_callback=Mock(),
    )

    assert reconciler.reconcile_once(
        client_order_id,
        allow_automation=True,
        startup=False,
    ) is None
    persistence.mark_execution_quarantined.assert_called_once_with(
        client_order_id,
        reason="unsupported REST fill trade type",
    )
    committed.assert_not_called()
    converged.assert_not_called()
    pause.assert_called_once_with()


def test_account_fill_scan_skips_exact_entries_already_in_ledger() -> None:
    """The overlap window schedules only previously unseen exact fills."""

    persistence = Mock()
    persistence.find_fill_by_exchange_entry_id.side_effect = (
        lambda entry_id: {"exchange_entry_id": entry_id}
        if entry_id == "known-entry"
        else None
    )
    persistence.find_client_order_id_by_exchange_order_id.return_value = (
        "owned-client-order"
    )
    rest = Mock()
    rest.list_fills.return_value = {
        "fills": [
            {"entry_id": "known-entry", "order_id": "known-order"},
            {"entry_id": "new-entry-1", "order_id": "owned-order"},
            {"entry_id": "new-entry-2", "order_id": "owned-order"},
        ],
        "has_next": False,
    }
    reconciler = ExecutionReconciler(
        persistence=persistence,
        rest_client=rest,
        on_fill_committed=Mock(),
        on_execution_converged=Mock(return_value=True),
        product_metadata_reader=lambda _product_id: {},
        request_pause=Mock(),
        log_callback=Mock(),
    )
    reconciler.request = Mock(return_value=True)
    observed_at = datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc)

    reconciler._scan_account_fills(observed_at)

    assert persistence.find_fill_by_exchange_entry_id.call_count == 3
    assert (
        persistence.find_client_order_id_by_exchange_order_id.call_count == 2
    )
    persistence.find_client_order_id_by_exchange_order_id.assert_any_call(
        "owned-order"
    )
    persistence.request_execution_reconciliation.assert_called_once_with(
        "owned-client-order",
        reason=ExecutionReconciliationReason.PERIODIC_FILL.value,
    )
    reconciler.request.assert_called_once_with(
        "owned-client-order",
        allow_automation=False,
    )
    assert reconciler._last_account_scan == observed_at


@pytest.fixture
def persisted_execution():
    client_order_id = f"exec-{uuid4().hex[:20]}"
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    persistence.insert_order_parent(
        client_order_id=client_order_id,
        product_id="BTC-USDC",
        side="BUY",
        size=1.0,
        price=100.0,
        target_movement=0.01,
        status="OPEN",
    )
    persistence.record_accepted_execution(
        client_order_id=client_order_id,
        root_client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        product_id="BTC-USDC",
        side="BUY",
        intended_size=Decimal("1"),
    )
    try:
        yield client_order_id, persistence, database
    finally:
        database.execute_update(
            "DELETE FROM order_parent WHERE client_order_id = %s",
            (client_order_id,),
        )
        database.disconnect()


def _insert_persisted_execution_quarantine(
    database: PostgresDB,
    persistence: DatabaseOrderPersistenceAdapter,
    client_order_id: str,
) -> None:
    exchange_order_id = f"exchange-{client_order_id}"
    persistence.insert_order_parent(
        client_order_id=client_order_id,
        product_id="BTC-USDC",
        side="BUY",
        size=1.0,
        price=100.0,
        target_movement=0.01,
        status=OrderStatus.OPEN.value,
        execution_owner_client_order_id=client_order_id,
        reject_existing=True,
    )
    assert order_db.insert_stealth_order(
        stealth_order_id=client_order_id,
        product_id="BTC-USDC",
        side="BUY",
        total_size=1.0,
        remaining_size=0.0,
        limit_price=100.0,
        status=StealthOrderStatus.REVEALED.value,
        reveal_condition_type="time_delay",
        reveal_condition_json=json.dumps(
            {"type": "time_delay", "delay_seconds": 0}
        ),
        reveal_pricing_policy="configured_limit",
        follow_up_reveal_direction="opposite",
        sizing_strategy_json=json.dumps({"strategy": "single"}),
        reason="execution_quarantine_regression",
        notes="execution quarantine regression",
        parent_order_id=None,
        anchor_repricing_policy_json="{}",
        anchor_repricing_state_json=json.dumps({
            "active_placement_client_order_id": client_order_id,
            "active_exchange_order_id": exchange_order_id,
            "active_exchange_price": 100,
        }),
        failure_reason=None,
        db_client=database,
    )
    database.execute_update(
        """
        UPDATE stealth_orders
           SET revealed_size = 1, executed_size = 0
         WHERE stealth_order_id = %s
        """,
        (client_order_id,),
    )
    persistence.record_accepted_execution(
        client_order_id=client_order_id,
        root_client_order_id=client_order_id,
        exchange_order_id=exchange_order_id,
        product_id="BTC-USDC",
        side="BUY",
        intended_size=Decimal("1"),
        accepted_price=Decimal("100"),
    )
    database.execute_update(
        """
        UPDATE order_execution_state
           SET provisional_status = 'OPEN',
               sync_status = 'QUARANTINED',
               effect_status = 'QUARANTINED',
               sync_reason = %s,
               quarantine_reason = %s
         WHERE client_order_id = %s
        """,
        (
            ExecutionReconciliationReason.VENUE_TERMS_REVISION.value,
            ExecutionQuarantineReason
            .INTERNAL_VENUE_TERMS_REVISION.value,
            client_order_id,
        ),
    )


def _delete_persisted_execution_quarantine(
    database: PostgresDB,
    client_order_id: str,
) -> None:
    database.execute_update(
        "DELETE FROM stealth_orders WHERE stealth_order_id = %s",
        (client_order_id,),
    )
    database.execute_update(
        "DELETE FROM order_parent WHERE client_order_id = %s",
        (client_order_id,),
    )


def _persisted_quarantine_review(
    persistence: DatabaseOrderPersistenceAdapter,
    client_order_id: str,
):
    rest = _PagedRest(
        client_order_id,
        accepted_price="99",
        edit_history=[{
            "price": "99",
            "size": "1",
            "replace_accept_timestamp": "2026-12-01T10:10:22Z",
        }],
    )
    return _review_reconciler(
        persistence,
        rest,
    ).review_internal_price_revision(client_order_id)


def test_reviewed_execution_revision_commits_audit_and_state_atomically() -> None:
    client_order_id = str(uuid4())
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    try:
        _insert_persisted_execution_quarantine(
            database,
            persistence,
            client_order_id,
        )
        context = persistence.get_execution_quarantine_context(
            client_order_id
        )
        assert context is not None
        assert context.work_item.sync_status is ExecutionSyncStatus.QUARANTINED
        review = _persisted_quarantine_review(
            persistence,
            client_order_id,
        )

        resolution = (
            persistence.record_reviewed_internal_venue_order_revision(review)
        )
        rows = database.execute_query(
            """
            SELECT state.sync_status, state.effect_status,
                   state.venue_accepted_size, state.venue_accepted_price,
                   state.venue_revision, state.quarantine_reason,
                   audit.evidence_digest, audit.raw_revision_json
              FROM order_execution_state AS state
              JOIN order_venue_revision_audit AS audit
                ON audit.client_order_id = state.client_order_id
               AND audit.venue_revision = state.venue_revision
             WHERE state.client_order_id = %s
            """,
            (client_order_id,),
        )

        assert resolution.changed is True
        assert resolution.venue_revision == 1
        assert rows[0]["sync_status"] == ExecutionSyncStatus.PENDING.value
        assert rows[0]["effect_status"] == ExecutionEffectStatus.NONE.value
        assert rows[0]["venue_accepted_size"] == Decimal("1")
        assert rows[0]["venue_accepted_price"] == Decimal("99")
        assert rows[0]["quarantine_reason"] == (
            ExecutionQuarantineReason
            .INTERNAL_VENUE_TERMS_REVISION.value
        )
        assert rows[0]["evidence_digest"] == review.review_digest
        assert rows[0]["raw_revision_json"]["source"] == (
            "OPERATOR_REVIEWED_INTERNAL_PRICE_EDIT"
        )

        replay = persistence.record_reviewed_internal_venue_order_revision(
            review
        )
        assert replay.changed is False
        assert replay.venue_revision == 1
    finally:
        _delete_persisted_execution_quarantine(
            database,
            client_order_id,
        )
        database.disconnect()


def test_reviewed_execution_revision_rolls_back_on_local_drift() -> None:
    client_order_id = str(uuid4())
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    try:
        _insert_persisted_execution_quarantine(
            database,
            persistence,
            client_order_id,
        )
        review = _persisted_quarantine_review(
            persistence,
            client_order_id,
        )
        database.execute_update(
            """
            UPDATE stealth_orders
               SET limit_price = 101
             WHERE stealth_order_id = %s
            """,
            (client_order_id,),
        )

        with pytest.raises(
            DatabaseTransactionError,
            match="stealth evidence changed",
        ):
            persistence.record_reviewed_internal_venue_order_revision(review)

        state = database.execute_query(
            """
            SELECT sync_status, effect_status, venue_revision,
                   venue_accepted_price
              FROM order_execution_state
             WHERE client_order_id = %s
            """,
            (client_order_id,),
        )[0]
        audits = database.execute_query(
            """
            SELECT venue_revision
              FROM order_venue_revision_audit
             WHERE client_order_id = %s
            """,
            (client_order_id,),
        )
        assert state == {
            "sync_status": ExecutionSyncStatus.QUARANTINED.value,
            "effect_status": ExecutionEffectStatus.QUARANTINED.value,
            "venue_revision": 0,
            "venue_accepted_price": Decimal("100"),
        }
        assert audits == []
    finally:
        _delete_persisted_execution_quarantine(
            database,
            client_order_id,
        )
        database.disconnect()


def test_hotpoint_acceptance_commits_root_and_execution_identity_atomically() -> None:
    client_order_id = f"hot-{uuid4().hex[:20]}"
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    placement = HotpointAcceptedPlacement(
        client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        size=Decimal("0.001"),
        price=Decimal("100.50"),
    )
    try:
        assert persistence.commit_accepted_hotpoint_placement(placement) is True

        rows = database.execute_query(
            """
            SELECT p.client_order_id, p.status,
                   p.enable_hotpoint_replication,
                   p.auto_placed_by_hotpoint,
                   p.parent_order_id,
                   s.exchange_order_id,
                   s.root_client_order_id,
                   s.sync_status
              FROM order_parent AS p
              JOIN order_execution_state AS s
                ON s.client_order_id = p.client_order_id
             WHERE p.client_order_id = %s
            """,
            (client_order_id,),
        )

        assert rows == [
            {
                "client_order_id": client_order_id,
                "status": OrderStatus.PENDING.value,
                "enable_hotpoint_replication": False,
                "auto_placed_by_hotpoint": True,
                "parent_order_id": None,
                "exchange_order_id": f"exchange-{client_order_id}",
                "root_client_order_id": client_order_id,
                "sync_status": ExecutionSyncStatus.PENDING.value,
            }
        ]
    finally:
        database.execute_update(
            "DELETE FROM order_parent WHERE client_order_id = %s",
            (client_order_id,),
        )
        database.disconnect()


def test_hotpoint_execution_conflict_rolls_back_new_parent() -> None:
    first_client_id = f"hot-{uuid4().hex[:20]}"
    second_client_id = f"hot-{uuid4().hex[:20]}"
    shared_exchange_id = f"exchange-{uuid4().hex[:20]}"
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)

    def placement(client_order_id: str) -> HotpointAcceptedPlacement:
        return HotpointAcceptedPlacement(
            client_order_id=client_order_id,
            exchange_order_id=shared_exchange_id,
            product_id="BTC-USDC",
            side=OrderSide.BUY,
            size=Decimal("0.001"),
            price=Decimal("100.50"),
        )

    try:
        assert persistence.commit_accepted_hotpoint_placement(
            placement(first_client_id)
        ) is True

        with pytest.raises(
            DatabaseTransactionError,
            match="identity already exists",
        ):
            persistence.commit_accepted_hotpoint_placement(
                placement(second_client_id)
            )

        assert database.execute_query(
            "SELECT client_order_id FROM order_parent "
            "WHERE client_order_id = %s",
            (second_client_id,),
        ) == []
    finally:
        database.execute_update(
            "DELETE FROM order_parent WHERE client_order_id IN (%s, %s)",
            (first_client_id, second_client_id),
        )
        database.disconnect()


def test_terminal_websocket_observation_is_only_provisional(
    persisted_execution,
) -> None:
    client_order_id, persistence, database = persisted_execution
    observation = OrderExecutionObservation(
        client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        root_client_order_id=client_order_id,
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        status=OrderStatus.FILLED,
        intended_size=Decimal("1"),
        cumulative_filled_size=Decimal("0"),
        filled_value=Decimal("0"),
        total_fees=Decimal("0"),
        number_of_fills=0,
        completion_percentage=Decimal("100"),
        outstanding_hold_amount=Decimal("0"),
        metadata=OrderObservationMetadata(
            source=ExecutionObservationSource.WS_USER,
            generation=1,
            sequence_num=10,
            exchange_timestamp="2026-11-28T00:00:00Z",
            wire_event_type="update",
        ),
        raw_payload={"status": "FILLED"},
    )

    commit = persistence.merge_order_execution_observation(observation)
    row = database.execute_query(
        "SELECT provisional_status, sync_status, effect_status "
        "FROM order_execution_state WHERE client_order_id = %s",
        (client_order_id,),
    )[0]

    assert commit.reconciliation_required is True
    assert row == {
        "provisional_status": "FILLED",
        "sync_status": "PENDING",
        "effect_status": "NONE",
    }
    assert database.execute_query(
        "SELECT COUNT(*) AS count FROM fill_ledger WHERE client_order_id = %s",
        (client_order_id,),
    )[0]["count"] == 0


def test_signed_provisional_fee_is_audited_without_reducing_high_watermark(
    persisted_execution,
) -> None:
    client_order_id, persistence, database = persisted_execution
    observation = OrderExecutionObservation(
        client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        root_client_order_id=client_order_id,
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        status=OrderStatus.OPEN,
        intended_size=Decimal("1"),
        cumulative_filled_size=Decimal("0"),
        filled_value=Decimal("0"),
        total_fees=Decimal("-0.125"),
        number_of_fills=0,
        completion_percentage=Decimal("0"),
        outstanding_hold_amount=Decimal("0"),
        metadata=OrderObservationMetadata(
            source=ExecutionObservationSource.WS_USER,
            generation=1,
            sequence_num=101,
            exchange_timestamp="2026-12-02T00:00:00Z",
            wire_event_type="update",
        ),
        raw_payload={"status": "OPEN", "total_fees": "-0.125"},
    )

    persistence.merge_order_execution_observation(observation)

    assert database.execute_query(
        "SELECT total_fees FROM order_observation_audit "
        "WHERE client_order_id = %s",
        (client_order_id,),
    ) == [{"total_fees": Decimal("-0.125")}]
    assert database.execute_query(
        "SELECT max_provisional_total_fees FROM order_execution_state "
        "WHERE client_order_id = %s",
        (client_order_id,),
    ) == [{"max_provisional_total_fees": Decimal("0")}]


def test_authoritative_signed_commission_persists_exactly(
    persisted_execution,
) -> None:
    client_order_id, persistence, database = persisted_execution
    fill = _fill(client_order_id, commission="-0.125")
    summary = _summary(
        client_order_id,
        fills=(fill,),
        digest="signed-commission-digest",
    )
    work_item = persistence.get_execution_work_item(client_order_id)
    assert work_item is not None

    commit = persistence.record_execution_reconciliation_pass(
        work_item=work_item,
        summary=summary,
        complete_signature="signed-commission-signature",
        observed_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
        minimum_stable_seconds=2.0,
    )

    assert commit.newly_inserted_fills == (fill,)
    assert database.execute_query(
        "SELECT fees FROM fill_ledger WHERE exchange_entry_id = %s",
        (fill.exchange_entry_id,),
    ) == [{"fees": Decimal("-0.125")}]
    assert database.execute_query(
        "SELECT rest_total_commission FROM order_execution_state "
        "WHERE client_order_id = %s",
        (client_order_id,),
    ) == [{"rest_total_commission": Decimal("-0.125")}]


def test_websocket_term_change_queues_rest_without_overwriting_accepted_terms(
    persisted_execution,
) -> None:
    client_order_id, persistence, database = persisted_execution
    observation = OrderExecutionObservation(
        client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        root_client_order_id=client_order_id,
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        status=OrderStatus.OPEN,
        intended_size=Decimal("0.5"),
        cumulative_filled_size=Decimal("0"),
        filled_value=Decimal("0"),
        total_fees=Decimal("0"),
        number_of_fills=0,
        completion_percentage=Decimal("0"),
        outstanding_hold_amount=Decimal("0"),
        metadata=OrderObservationMetadata(
            source=ExecutionObservationSource.WS_USER,
            generation=1,
            sequence_num=11,
            exchange_timestamp="2026-12-01T10:10:23Z",
            wire_event_type="update",
        ),
        raw_payload={"status": "OPEN", "leaves_quantity": "0.5"},
        accepted_limit_price=Decimal("100"),
    )

    commit = persistence.merge_order_execution_observation(observation)
    state = database.execute_query(
        """
        SELECT intended_size, venue_accepted_size, venue_accepted_price,
               sync_status, sync_reason
          FROM order_execution_state
         WHERE client_order_id = %s
        """,
        (client_order_id,),
    )[0]

    assert commit.reconciliation_required is True
    assert commit.reason is ExecutionReconciliationReason.VENUE_TERMS_REVISION
    assert state == {
        "intended_size": Decimal("1"),
        "venue_accepted_size": Decimal("1"),
        "venue_accepted_price": Decimal("100.0"),
        "sync_status": ExecutionSyncStatus.PENDING.value,
        "sync_reason": ExecutionReconciliationReason.VENUE_TERMS_REVISION.value,
    }


def test_first_external_websocket_observation_keeps_observed_limit_price() -> None:
    client_order_id = f"external-first-{uuid4().hex[:16]}"
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    persistence.insert_order_parent(
        client_order_id=client_order_id,
        product_id="BTC-USDC",
        side="BUY",
        size=10.0,
        price=100.0,
        target_movement=0.01,
        status="OPEN",
        externally_created=True,
    )
    observation = OrderExecutionObservation(
        client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        root_client_order_id=client_order_id,
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        status=OrderStatus.OPEN,
        intended_size=Decimal("5"),
        cumulative_filled_size=Decimal("0"),
        filled_value=Decimal("0"),
        total_fees=Decimal("0"),
        number_of_fills=0,
        completion_percentage=Decimal("0"),
        outstanding_hold_amount=Decimal("0"),
        metadata=OrderObservationMetadata(
            source=ExecutionObservationSource.WS_USER,
            generation=1,
            sequence_num=1,
            exchange_timestamp="2026-12-01T10:10:23Z",
            wire_event_type="snapshot",
        ),
        raw_payload={"status": "OPEN", "leaves_quantity": "5"},
        accepted_limit_price=Decimal("101"),
    )

    try:
        commit = persistence.merge_order_execution_observation(observation)
        state = database.execute_query(
            """
            SELECT intended_size, venue_accepted_size, venue_accepted_price,
                   sync_status, sync_reason
              FROM order_execution_state
             WHERE client_order_id = %s
            """,
            (client_order_id,),
        )[0]

        assert commit.reconciliation_required is True
        assert commit.reason is ExecutionReconciliationReason.VENUE_TERMS_REVISION
        assert state == {
            "intended_size": Decimal("10.0"),
            "venue_accepted_size": Decimal("10.0"),
            "venue_accepted_price": Decimal("101"),
            "sync_status": ExecutionSyncStatus.PENDING.value,
            "sync_reason": ExecutionReconciliationReason.VENUE_TERMS_REVISION.value,
        }
    finally:
        database.execute_update(
            "DELETE FROM order_parent WHERE client_order_id = %s",
            (client_order_id,),
        )
        database.disconnect()


def test_external_price_less_observation_initializes_nullable_venue_price() -> None:
    """An external average price is not accepted limit-price evidence."""

    client_order_id = f"external-price-less-{uuid4().hex[:12]}"
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    persistence.insert_order_parent(
        client_order_id=client_order_id,
        product_id="GOL-27JAN27-CDE",
        side="SELL",
        size=54.0,
        price=59576.17,
        target_movement=0.01,
        status="PENDING",
        externally_created=True,
    )
    observation = OrderExecutionObservation(
        client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        root_client_order_id=client_order_id,
        product_id="GOL-27JAN27-CDE",
        side=OrderSide.SELL,
        status=OrderStatus.PENDING,
        intended_size=Decimal("54"),
        cumulative_filled_size=Decimal("0"),
        filled_value=Decimal("0"),
        total_fees=Decimal("0"),
        number_of_fills=0,
        completion_percentage=Decimal("0"),
        outstanding_hold_amount=Decimal("0"),
        metadata=OrderObservationMetadata(
            source=ExecutionObservationSource.WS_USER,
            generation=1,
            sequence_num=1,
            exchange_timestamp="2026-12-01T14:59:08Z",
            wire_event_type="update",
        ),
        raw_payload={"status": "PENDING", "limit_price": "0"},
    )

    try:
        commit = persistence.merge_order_execution_observation(observation)
        state = database.execute_query(
            """
            SELECT intended_size, venue_accepted_size, venue_accepted_price,
                   provisional_status, sync_status
              FROM order_execution_state
             WHERE client_order_id = %s
            """,
            (client_order_id,),
        )[0]

        assert commit.reconciliation_required is False
        assert commit.reason is None
        assert state == {
            "intended_size": Decimal("54.0"),
            "venue_accepted_size": Decimal("54.0"),
            "venue_accepted_price": None,
            "provisional_status": OrderStatus.PENDING.value,
            "sync_status": ExecutionSyncStatus.IDLE.value,
        }
    finally:
        database.execute_update(
            "DELETE FROM order_parent WHERE client_order_id = %s",
            (client_order_id,),
        )
        database.disconnect()


def test_external_market_summary_persists_with_nullable_venue_price() -> None:
    client_order_id = f"external-market-{uuid4().hex[:12]}"
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    persistence.insert_order_parent(
        client_order_id=client_order_id,
        product_id="BTC-USDC",
        side="BUY",
        size=1.0,
        price=100.0,
        target_movement=0.01,
        status="FILLED",
        externally_created=True,
    )
    observation = OrderExecutionObservation(
        client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        root_client_order_id=client_order_id,
        product_id="BTC-USDC",
        side=OrderSide.BUY,
        status=OrderStatus.FILLED,
        intended_size=Decimal("1"),
        cumulative_filled_size=Decimal("1"),
        filled_value=Decimal("100"),
        total_fees=Decimal("0.25"),
        number_of_fills=1,
        completion_percentage=Decimal("100"),
        outstanding_hold_amount=Decimal("0"),
        metadata=OrderObservationMetadata(
            source=ExecutionObservationSource.WS_USER,
            generation=1,
            sequence_num=1,
            exchange_timestamp="2026-12-02T10:55:41Z",
            wire_event_type="update",
        ),
        raw_payload={
            "status": "FILLED",
            "order_type": "MARKET",
            "average_filled_price": "100",
        },
    )

    try:
        persistence.merge_order_execution_observation(observation)
        work_item = persistence.get_execution_work_item(client_order_id)
        assert work_item is not None
        assert work_item.venue_accepted_price is None
        fill = _fill(client_order_id)
        summary = replace(
            _summary(client_order_id, fills=(fill,)),
            accepted_limit_price=None,
        )
        first_at = datetime.now(timezone.utc)

        first = persistence.record_execution_reconciliation_pass(
            work_item=work_item,
            summary=summary,
            complete_signature="market-stable-signature",
            observed_at=first_at,
            minimum_stable_seconds=2.0,
        )
        second_work = persistence.get_execution_work_item(client_order_id)
        assert second_work is not None
        second = persistence.record_execution_reconciliation_pass(
            work_item=second_work,
            summary=summary,
            complete_signature="market-stable-signature",
            observed_at=first_at + timedelta(seconds=2),
            minimum_stable_seconds=2.0,
        )

        assert first.sync_status is ExecutionSyncStatus.STABILIZING
        assert first.newly_inserted_fills == (fill,)
        assert second.sync_status is ExecutionSyncStatus.CONVERGED
        assert second.converged_summary == summary
        assert second.newly_inserted_fills == ()
    finally:
        database.execute_update(
            "DELETE FROM order_parent WHERE client_order_id = %s",
            (client_order_id,),
        )
        database.disconnect()


def test_accepted_execution_identity_cannot_change_size(
    persisted_execution,
) -> None:
    client_order_id, persistence, _database = persisted_execution

    with pytest.raises(
        DatabaseTransactionError,
        match="intended-size identity conflict",
    ):
        persistence.record_accepted_execution(
            client_order_id=client_order_id,
            root_client_order_id=client_order_id,
            exchange_order_id=f"exchange-{client_order_id}",
            product_id="BTC-USDC",
            side="BUY",
            intended_size=Decimal("2"),
        )


def test_external_venue_revision_is_audited_without_mutating_strategy_intent() -> None:
    client_order_id = f"external-edit-{uuid4().hex[:16]}"
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    persistence.insert_order_parent(
        client_order_id=client_order_id,
        product_id="BTC-USDC",
        side="BUY",
        size=10.0,
        price=100.0,
        target_movement=0.01,
        status="OPEN",
        externally_created=True,
    )
    persistence.record_accepted_execution(
        client_order_id=client_order_id,
        root_client_order_id=client_order_id,
        exchange_order_id=f"exchange-{client_order_id}",
        product_id="BTC-USDC",
        side="BUY",
        intended_size=Decimal("10"),
        accepted_price=Decimal("100"),
    )
    accepted_at = datetime(2026, 12, 1, 10, 10, 22, tzinfo=timezone.utc)
    digest = "a" * 64
    revision = {
        "price": "101",
        "size": "5",
        "replace_accept_timestamp": accepted_at.isoformat(),
    }

    try:
        assert persistence.record_external_venue_order_revision(
            client_order_id=client_order_id,
            exchange_order_id=f"exchange-{client_order_id}",
            expected_venue_revision=0,
            expected_size=Decimal("10"),
            expected_price=Decimal("100"),
            accepted_size=Decimal("5"),
            accepted_price=Decimal("101"),
            replace_accept_timestamp=accepted_at,
            evidence_digest=digest,
            raw_revision=revision,
        ) is True
        assert persistence.record_external_venue_order_revision(
            client_order_id=client_order_id,
            exchange_order_id=f"exchange-{client_order_id}",
            expected_venue_revision=0,
            expected_size=Decimal("10"),
            expected_price=Decimal("100"),
            accepted_size=Decimal("5"),
            accepted_price=Decimal("101"),
            replace_accept_timestamp=accepted_at,
            evidence_digest=digest,
            raw_revision=revision,
        ) is True

        rows = database.execute_query(
            """
            SELECT p.size, p.price, s.intended_size,
                   s.venue_accepted_size, s.venue_accepted_price,
                   s.venue_revision, s.sync_reason,
                   COUNT(a.id) OVER () AS audit_count
              FROM order_parent AS p
              JOIN order_execution_state AS s
                ON s.client_order_id = p.client_order_id
              JOIN order_venue_revision_audit AS a
                ON a.client_order_id = p.client_order_id
             WHERE p.client_order_id = %s
            """,
            (client_order_id,),
        )
        assert rows == [
            {
                "size": Decimal("10.0"),
                "price": Decimal("100.0"),
                "intended_size": Decimal("10"),
                "venue_accepted_size": Decimal("5"),
                "venue_accepted_price": Decimal("101"),
                "venue_revision": 1,
                "sync_reason": "VENUE_TERMS_REVISION",
                "audit_count": 1,
            }
        ]
    finally:
        database.execute_update(
            "DELETE FROM order_parent WHERE client_order_id = %s",
            (client_order_id,),
        )
        database.disconnect()


def test_startup_rejects_exchange_open_local_order_without_execution_identity() -> None:
    client_order_id = f"missing-exec-{uuid4().hex[:16]}"
    database = PostgresDB()
    persistence = DatabaseOrderPersistenceAdapter(database)
    persistence.insert_order_parent(
        client_order_id=client_order_id,
        product_id="BTC-USDC",
        side="BUY",
        size=1.0,
        price=100.0,
        target_movement=0.01,
        status="OPEN",
    )
    try:
        with pytest.raises(
            DatabaseTransactionError,
            match="identity is missing at startup",
        ):
            persistence.list_strict_startup_execution_work([client_order_id])
    finally:
        database.execute_update(
            "DELETE FROM order_parent WHERE client_order_id = %s",
            (client_order_id,),
        )
        database.disconnect()


def test_startup_selects_exchange_open_order_with_local_terminal_status(
    persisted_execution,
) -> None:
    client_order_id, persistence, database = persisted_execution
    database.execute_update(
        """
        UPDATE order_execution_state
           SET sync_status = 'CONVERGED',
               effect_status = 'APPLIED',
               provisional_status = 'FILLED'
         WHERE client_order_id = %s
        """,
        (client_order_id,),
    )
    database.execute_update(
        "UPDATE order_parent SET status = 'FILLED' WHERE client_order_id = %s",
        (client_order_id,),
    )

    work = persistence.list_strict_startup_execution_work([client_order_id])

    selected_ids = {item.client_order_id for item in work}
    assert client_order_id in selected_ids


def test_two_stable_rest_passes_import_once_then_release_terminal_effect(
    persisted_execution,
) -> None:
    client_order_id, persistence, database = persisted_execution
    work_item = persistence.get_execution_work_item(client_order_id)
    assert work_item is not None
    summary = _summary(client_order_id)
    first_at = datetime.now(timezone.utc)

    first = persistence.record_execution_reconciliation_pass(
        work_item=work_item,
        summary=summary,
        complete_signature="stable-signature",
        observed_at=first_at,
        minimum_stable_seconds=2.0,
    )
    second_work = persistence.get_execution_work_item(client_order_id)
    assert second_work is not None
    second = persistence.record_execution_reconciliation_pass(
        work_item=second_work,
        summary=summary,
        complete_signature="stable-signature",
        observed_at=first_at + timedelta(seconds=2),
        minimum_stable_seconds=2.0,
    )

    assert first.sync_status is ExecutionSyncStatus.STABILIZING
    assert first.converged_summary is None
    assert len(first.newly_inserted_fills) == 1
    assert second.sync_status is ExecutionSyncStatus.CONVERGED
    assert second.effect_status is ExecutionEffectStatus.PENDING
    assert second.converged_summary == summary
    assert second.newly_inserted_fills == ()
    assert database.execute_query(
        "SELECT COUNT(*) AS count FROM fill_ledger WHERE client_order_id = %s",
        (client_order_id,),
    )[0]["count"] == 1

    assert persistence.mark_execution_effect_applied(
        client_order_id,
        fill_set_digest=summary.fill_set_digest,
    ) is True
    assert persistence.mark_execution_effect_applied(
        client_order_id,
        fill_set_digest=summary.fill_set_digest,
    ) is True


def test_new_exact_evidence_after_applied_effect_quarantines_order(
    persisted_execution,
) -> None:
    client_order_id, persistence, _database = persisted_execution
    work_item = persistence.get_execution_work_item(client_order_id)
    assert work_item is not None
    first_at = datetime.now(timezone.utc)
    summary = _summary(client_order_id)
    persistence.record_execution_reconciliation_pass(
        work_item=work_item,
        summary=summary,
        complete_signature="stable-signature",
        observed_at=first_at,
        minimum_stable_seconds=2.0,
    )
    work_item = persistence.get_execution_work_item(client_order_id)
    converged = persistence.record_execution_reconciliation_pass(
        work_item=work_item,
        summary=summary,
        complete_signature="stable-signature",
        observed_at=first_at + timedelta(seconds=2),
        minimum_stable_seconds=2.0,
    )
    assert converged.converged_summary is not None
    assert persistence.mark_execution_effect_applied(
        client_order_id,
        fill_set_digest=summary.fill_set_digest,
    )

    changed_fill = _fill(
        client_order_id,
        entry_id="entry-2",
        trade_id="trade-2",
        price="101",
    )
    changed = _summary(
        client_order_id,
        fills=(changed_fill,),
        digest="digest-2",
    )
    current = persistence.get_execution_work_item(client_order_id)
    result = persistence.record_execution_reconciliation_pass(
        work_item=current,
        summary=changed,
        complete_signature="changed-signature",
        observed_at=first_at + timedelta(seconds=4),
        minimum_stable_seconds=2.0,
    )

    assert result.sync_status is ExecutionSyncStatus.QUARANTINED
    assert result.effect_status is ExecutionEffectStatus.QUARANTINED
    assert result.converged_summary is None


def test_existing_entry_id_requires_all_immutable_fill_fields_to_match(
    persisted_execution,
) -> None:
    client_order_id, persistence, _database = persisted_execution
    work_item = persistence.get_execution_work_item(client_order_id)
    assert work_item is not None
    first_at = datetime.now(timezone.utc)
    original = _summary(client_order_id)
    persistence.record_execution_reconciliation_pass(
        work_item=work_item,
        summary=original,
        complete_signature="original-signature",
        observed_at=first_at,
        minimum_stable_seconds=2.0,
    )

    changed_fill = _fill(
        client_order_id,
        liquidity_indicator="TAKER",
    )
    changed = _summary(
        client_order_id,
        fills=(changed_fill,),
        digest="changed-metadata-digest",
    )
    current = persistence.get_execution_work_item(client_order_id)
    assert current is not None

    result = persistence.record_execution_reconciliation_pass(
        work_item=current,
        summary=changed,
        complete_signature="changed-signature",
        observed_at=first_at + timedelta(seconds=2),
        minimum_stable_seconds=2.0,
    )

    assert result.sync_status is ExecutionSyncStatus.QUARANTINED
    assert result.effect_status is ExecutionEffectStatus.QUARANTINED


def test_periodic_reconciler_routes_read_only_report() -> None:
    callback = Mock()
    rest_client = Mock()
    order_status_reader = Mock()
    reconciler = PeriodicReconciler(
        rest_client=rest_client,
        order_status_reader=order_status_reader,
        interval_seconds=1,
        on_report=callback,
    )
    report = SimpleNamespace(closed_on_exchange_open_locally=["order-1"])
    with patch(
        "core.periodic_reconciler.run_startup_reconciliation",
        return_value=report,
    ) as run_reconciliation, patch.object(
        reconciler._shutdown_event,
        "wait",
        side_effect=[False, True],
    ):
        reconciler._run()

    callback.assert_called_once_with(report)
    assert reconciler.iterations == 1
    run_reconciliation.assert_called_once_with(
        rest_client=rest_client,
        order_status_reader=order_status_reader,
        fail_on_drift=False,
    )
