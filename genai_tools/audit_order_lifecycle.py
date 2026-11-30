"""Explicit-target, read-only order lifecycle audit.

Run from the repository root so imports resolve without mutating ``sys.path``::

    python -m genai_tools.audit_order_lifecycle \
        --client-order-id <client_order_id>

The tool is intentionally separate from runtime behavior.  It discloses its
sanitized database and identifier scope before opening a connection, performs
all reads in one repeatable-read/read-only transaction, and emits only
allowlisted fields.  Presence in ``genai_tools`` does not grant execution
authority; an operator must still authorize each run.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, TextIO
from uuid import UUID

from core.enums import EventSourceChannel, EventStreamType, StealthOrderStatus
from database.database import PostgresDB


READ_ONLY_TRANSACTION_SQL = (
    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
)

AUDIT_SECTIONS = (
    "identifier_resolution",
    "strategy_lineage",
    "stealth_strategy_state",
    "canonical_submission_evidence",
    "exact_fills",
    "execution_state",
    "provisional_observations",
    "terminal_follow_up_decisions",
    "moves",
    "lifecycle_audit_projections",
    "market_context",
    "findings",
)


class AuditResolutionError(RuntimeError):
    """A requested identifier cannot be resolved to one safe flat strategy."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


def _jsonable(value: Any) -> Any:
    """Preserve exact numeric text and recursively normalize report values."""

    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _nonempty_identifier(raw_value: str) -> str:
    value = raw_value.strip()
    if not value:
        raise argparse.ArgumentTypeError("identifier cannot be empty")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Audit one owned order lifecycle from canonical PostgreSQL "
            "evidence without changing database or exchange state."
        )
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--client-order-id",
        type=_nonempty_identifier,
        help="Internal client_order_id to audit.",
    )
    target.add_argument(
        "--exchange-order-id",
        type=_nonempty_identifier,
        help=(
            "Exchange order_id to resolve only through order_submitted / "
            "rest_submit evidence."
        ),
    )
    parser.add_argument(
        "--include-market-context",
        action="store_true",
        help=(
            "Include nearest persisted market_tick context. This telemetry "
            "is best-effort and non-authoritative."
        ),
    )
    parser.add_argument(
        "--human",
        action="store_true",
        help="Emit sectioned human-readable output instead of default JSON.",
    )
    return parser


def _target_from_args(args: argparse.Namespace) -> dict[str, str]:
    if args.client_order_id is not None:
        return {"kind": "client_order_id", "value": args.client_order_id}
    return {"kind": "exchange_order_id", "value": args.exchange_order_id}


def _scope_disclosure(
    db: PostgresDB,
    target: Mapping[str, str],
    *,
    include_market_context: bool,
) -> dict[str, Any]:
    return {
        "database": {
            "host": db.host,
            "port": db.port,
            "name": db.database,
            "user": db.user,
        },
        "requested_identifier": dict(target),
        "transaction": "repeatable_read_read_only",
        "include_market_context": include_market_context,
        "sections": list(AUDIT_SECTIONS),
    }


def _emit_scope_disclosure(scope: Mapping[str, Any], stream: TextIO) -> None:
    stream.write(
        "ORDER LIFECYCLE AUDIT SCOPE "
        + json.dumps(_jsonable(scope), sort_keys=True)
        + "\n"
    )
    stream.flush()


def _fetch_rows(
    cursor: Any,
    query: str,
    params: Sequence[Any] = (),
) -> list[dict[str, Any]]:
    cursor.execute(query, tuple(params))
    columns = [description[0] for description in cursor.description or ()]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _fetch_one(
    cursor: Any,
    query: str,
    params: Sequence[Any] = (),
) -> dict[str, Any] | None:
    rows = _fetch_rows(cursor, query, params)
    return rows[0] if rows else None


def _finding(
    severity: str,
    code: str,
    message: str,
    **evidence: Any,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "severity": severity,
        "code": code,
        "message": message,
    }
    if evidence:
        result["evidence"] = evidence
    return result


def _is_uuid_text(value: Any) -> bool:
    try:
        UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return False
    return True


def _resolve_requested_client_id(
    cursor: Any,
    target: Mapping[str, str],
    findings: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    if target["kind"] == "client_order_id":
        return target["value"], {
            "requested_identifier": dict(target),
            "resolution_method": "direct_internal_identifier",
            "submission_matches": [],
            "resolved_client_order_id": target["value"],
        }

    matches = _fetch_rows(
        cursor,
        """
        SELECT
            event_id::text AS event_id,
            created_at,
            event_time_exchange,
            event_time_ingested,
            client_order_id,
            order_id AS exchange_order_id,
            product_id,
            side,
            price,
            size
        FROM order_event_stream
        WHERE order_id = %s
          AND event_type = %s
          AND source_channel = %s
          AND client_order_id IS NOT NULL
        ORDER BY COALESCE(event_time_exchange, event_time_ingested, created_at), id
        """,
        (
            target["value"],
            EventStreamType.ORDER_SUBMITTED.value,
            EventSourceChannel.REST_SUBMIT.value,
        ),
    )
    client_ids = sorted(
        {str(row["client_order_id"]) for row in matches if row.get("client_order_id")}
    )
    resolution = {
        "requested_identifier": dict(target),
        "resolution_method": "canonical_rest_submission_evidence",
        "submission_matches": matches,
        "resolved_client_order_id": client_ids[0] if len(client_ids) == 1 else None,
    }
    if not matches:
        raise AuditResolutionError(
            "exchange_order_not_owned",
            "No canonical REST-submission evidence owns the requested exchange order_id.",
            details=resolution,
        )
    if len(client_ids) != 1:
        raise AuditResolutionError(
            "ambiguous_exchange_order_mapping",
            "The exchange order_id maps to multiple internal client_order_id values.",
            details={**resolution, "candidate_client_order_ids": client_ids},
        )
    if len(matches) > 1:
        findings.append(
            _finding(
                "warning",
                "duplicate_submission_evidence",
                "Multiple canonical submission rows support the same identifier mapping.",
                exchange_order_id=target["value"],
                client_order_id=client_ids[0],
                row_count=len(matches),
            )
        )
    return client_ids[0], resolution


def _load_parent_row(cursor: Any, client_order_id: str) -> dict[str, Any] | None:
    return _fetch_one(
        cursor,
        """
        SELECT
            id,
            client_order_id,
            parent_order_id,
            execution_owner_client_order_id,
            product_id,
            side,
            size,
            price,
            status,
            target_movement,
            target_movement_type,
            max_order_replacement,
            current_order_replacement,
            externally_created,
            enable_hotpoint_replication,
            auto_placed_by_hotpoint,
            created_at
        FROM order_parent
        WHERE client_order_id = %s
        """,
        (client_order_id,),
    )


def _resolve_flat_lineage(
    cursor: Any,
    client_order_id: str,
    findings: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    target_row = _load_parent_row(cursor, client_order_id)
    if target_row is None:
        raise AuditResolutionError(
            "client_order_not_tracked",
            "The resolved client_order_id has no order_parent row.",
            details={"resolved_client_order_id": client_order_id},
        )

    root_client_order_id = str(
        target_row.get("parent_order_id") or target_row["client_order_id"]
    )
    root_row = _load_parent_row(cursor, root_client_order_id)
    if root_row is None:
        raise AuditResolutionError(
            "strategy_root_missing",
            "The target points to a missing strategy root.",
            details={
                "target_parent_row": target_row,
                "root_client_order_id": root_client_order_id,
            },
        )
    if root_row.get("parent_order_id") is not None:
        raise AuditResolutionError(
            "strategy_root_is_linked_child",
            "One parent hop resolved to another child; recursive normalization is forbidden.",
            details={
                "target_parent_row": target_row,
                "root_candidate_row": root_row,
            },
        )

    lineage_rows = _fetch_rows(
        cursor,
        """
        SELECT
            id,
            client_order_id,
            parent_order_id,
            execution_owner_client_order_id,
            product_id,
            side,
            size,
            price,
            status,
            target_movement,
            target_movement_type,
            max_order_replacement,
            current_order_replacement,
            externally_created,
            enable_hotpoint_replication,
            auto_placed_by_hotpoint,
            created_at
        FROM order_parent
        WHERE client_order_id = %s
           OR parent_order_id = %s
        ORDER BY
            CASE WHEN client_order_id = %s THEN 0 ELSE 1 END,
            created_at,
            id
        """,
        (root_client_order_id, root_client_order_id, root_client_order_id),
    )

    nested_rows = _fetch_rows(
        cursor,
        """
        SELECT
            nested.client_order_id,
            nested.parent_order_id,
            direct_child.parent_order_id AS expected_root_client_order_id,
            nested.execution_owner_client_order_id,
            nested.product_id,
            nested.side,
            nested.status,
            nested.created_at
        FROM order_parent AS nested
        JOIN order_parent AS direct_child
          ON direct_child.client_order_id = nested.parent_order_id
        WHERE direct_child.parent_order_id = %s
        ORDER BY nested.created_at, nested.id
        """,
        (root_client_order_id,),
    )
    for row in nested_rows:
        findings.append(
            _finding(
                "error",
                "nested_order_parent_link",
                "A row links to a child instead of directly to the strategy root.",
                client_order_id=row.get("client_order_id"),
                parent_order_id=row.get("parent_order_id"),
                expected_root_client_order_id=root_client_order_id,
            )
        )

    for row in lineage_rows:
        row_id = row.get("client_order_id")
        if not _is_uuid_text(row_id):
            findings.append(
                _finding(
                    "error",
                    "invalid_internal_identifier_format",
                    "A tracked client_order_id is not a canonical UUID string.",
                    client_order_id=row_id,
                )
            )
        parent_id = row.get("parent_order_id")
        if parent_id and not _is_uuid_text(parent_id):
            findings.append(
                _finding(
                    "error",
                    "invalid_parent_identifier_format",
                    "A parent_order_id is not a canonical UUID string.",
                    client_order_id=row_id,
                    parent_order_id=parent_id,
                )
            )
        if parent_id and str(parent_id) != root_client_order_id:
            findings.append(
                _finding(
                    "error",
                    "nonflat_parent_link",
                    "A scoped child does not point directly to the resolved root.",
                    client_order_id=row_id,
                    parent_order_id=parent_id,
                    expected_root_client_order_id=root_client_order_id,
                )
            )

    return root_client_order_id, lineage_rows, nested_rows


def _load_stealth_strategy_rows(
    cursor: Any,
    root_client_order_id: str,
    findings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = _fetch_rows(
        cursor,
        """
        SELECT
            stealth_order_id::text AS stealth_order_id,
            parent_order_id::text AS parent_order_id,
            product_id,
            side,
            total_size,
            revealed_size,
            remaining_size,
            executed_size,
            limit_price,
            status,
            reveal_condition_type,
            reveal_condition_json,
            reveal_pricing_policy,
            follow_up_reveal_direction,
            condition_first_met_at,
            condition_confirmed_at,
            sizing_strategy_json,
            target_movement,
            target_movement_type,
            reason,
            last_lifecycle_event,
            failure_reason,
            anchor_repricing_policy_json,
            anchor_repricing_state_json -> 'pending_rearm' AS pending_rearm,
            anchor_repricing_state_json ->> 'active_placement_client_order_id'
                AS active_placement_client_order_id,
            anchor_repricing_state_json ->> 'active_exchange_order_id'
                AS active_exchange_order_id,
            anchor_repricing_state_json ->> 'operator_cancel_requested_at'
                AS operator_cancel_requested_at,
            anchor_repricing_state_json -> 'reveal_condition_price_offsets'
                AS reveal_condition_price_offsets,
            created_at,
            updated_at
        FROM stealth_orders
        WHERE stealth_order_id::text = %s
           OR parent_order_id::text = %s
        ORDER BY
            CASE WHEN stealth_order_id::text = %s THEN 0 ELSE 1 END,
            created_at,
            id
        """,
        (root_client_order_id, root_client_order_id, root_client_order_id),
    )
    nested_rows = _fetch_rows(
        cursor,
        """
        SELECT
            nested.stealth_order_id::text AS stealth_order_id,
            nested.parent_order_id::text AS parent_order_id,
            direct_child.parent_order_id::text AS expected_root_client_order_id,
            nested.product_id,
            nested.side,
            nested.status,
            nested.created_at
        FROM stealth_orders AS nested
        JOIN stealth_orders AS direct_child
          ON direct_child.stealth_order_id = nested.parent_order_id
        WHERE direct_child.parent_order_id::text = %s
        ORDER BY nested.created_at, nested.id
        """,
        (root_client_order_id,),
    )
    for row in nested_rows:
        findings.append(
            _finding(
                "error",
                "nested_stealth_strategy_link",
                "A stealth strategy row links to another child instead of the root.",
                stealth_order_id=row.get("stealth_order_id"),
                parent_order_id=row.get("parent_order_id"),
                expected_root_client_order_id=root_client_order_id,
            )
        )
    return rows, nested_rows


def _validate_execution_ownership(
    lineage_rows: Sequence[Mapping[str, Any]],
    stealth_rows: Sequence[Mapping[str, Any]],
    archived_terminal_stealth_ids: Sequence[str],
    root_client_order_id: str,
    findings: list[dict[str, Any]],
) -> None:
    lineage_by_id = {
        str(row["client_order_id"]): row
        for row in lineage_rows
        if row.get("client_order_id")
    }
    stealth_by_id = {
        str(row["stealth_order_id"]): row
        for row in stealth_rows
        if row.get("stealth_order_id")
    }
    archived_terminal_ids = set(archived_terminal_stealth_ids)

    for row in lineage_rows:
        owner_id = row.get("execution_owner_client_order_id")
        if not owner_id:
            continue
        owner_id = str(owner_id)
        owner = stealth_by_id.get(owner_id)
        if owner is None:
            archived_owner = lineage_by_id.get(owner_id)
            if owner_id in archived_terminal_ids and archived_owner is not None:
                archived_root = str(
                    archived_owner.get("parent_order_id") or owner_id
                )
                if archived_root != root_client_order_id:
                    findings.append(
                        _finding(
                            "error",
                            "execution_owner_crosses_strategy_root",
                            "Archived execution ownership points outside the "
                            "resolved flat strategy.",
                            client_order_id=row.get("client_order_id"),
                            execution_owner_client_order_id=owner_id,
                            owner_root_client_order_id=archived_root,
                            expected_root_client_order_id=(
                                root_client_order_id
                            ),
                        )
                    )
                elif str(
                    archived_owner.get("execution_owner_client_order_id")
                    or ""
                ) != owner_id:
                    findings.append(
                        _finding(
                            "error",
                            "logical_stealth_owner_mismatch",
                            "An archived logical stealth owner does not own "
                            "its lifecycle projection.",
                            stealth_order_id=owner_id,
                            execution_owner_client_order_id=(
                                archived_owner.get(
                                    "execution_owner_client_order_id"
                                )
                            ),
                        )
                    )
                continue
            findings.append(
                _finding(
                    "error",
                    "execution_owner_missing",
                    "A tracked placement names a missing logical stealth owner.",
                    client_order_id=row.get("client_order_id"),
                    execution_owner_client_order_id=owner_id,
                )
            )
            continue
        owner_root = str(owner.get("parent_order_id") or owner_id)
        if owner_root != root_client_order_id:
            findings.append(
                _finding(
                    "error",
                    "execution_owner_crosses_strategy_root",
                    "Execution ownership points outside the resolved flat strategy.",
                    client_order_id=row.get("client_order_id"),
                    execution_owner_client_order_id=owner_id,
                    owner_root_client_order_id=owner_root,
                    expected_root_client_order_id=root_client_order_id,
                )
            )

    for stealth_id in stealth_by_id:
        parent_row = lineage_by_id.get(stealth_id)
        if parent_row is None:
            findings.append(
                _finding(
                    "error",
                    "stealth_strategy_parent_row_missing",
                    "A logical stealth strategy has no matching order_parent row.",
                    stealth_order_id=stealth_id,
                )
            )
            continue
        if str(parent_row.get("execution_owner_client_order_id") or "") != stealth_id:
            findings.append(
                _finding(
                    "error",
                    "logical_stealth_owner_mismatch",
                    "A logical stealth row does not own its own lifecycle projection.",
                    stealth_order_id=stealth_id,
                    execution_owner_client_order_id=parent_row.get(
                        "execution_owner_client_order_id"
                    ),
                )
            )


def _audit_stealth_ids(
    lineage_rows: Sequence[Mapping[str, Any]],
    stealth_rows: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Return live and retained logical owner IDs for audit projection reads."""

    identifiers = {
        str(row["stealth_order_id"])
        for row in stealth_rows
        if row.get("stealth_order_id")
    }
    identifiers.update(
        str(owner_id)
        for row in lineage_rows
        if (owner_id := row.get("execution_owner_client_order_id"))
        and _is_uuid_text(owner_id)
    )
    return sorted(identifiers)


def _terminal_archived_stealth_ids(
    lifecycle_rows: Sequence[Mapping[str, Any]],
    live_stealth_ids: Sequence[str],
) -> list[str]:
    """Classify absent canonical rows only from their latest durable status."""

    latest_status: dict[str, tuple[int, str]] = {}
    for row in lifecycle_rows:
        stealth_order_id = row.get("stealth_order_id")
        status_to = row.get("status_to")
        outbox_id = row.get("outbox_id")
        if not stealth_order_id or not status_to or outbox_id is None:
            continue
        candidate = (int(outbox_id), str(status_to))
        existing = latest_status.get(str(stealth_order_id))
        if existing is None or candidate[0] > existing[0]:
            latest_status[str(stealth_order_id)] = candidate

    live_ids = set(live_stealth_ids)
    terminal_statuses = {
        StealthOrderStatus.CANCELLED.value,
        StealthOrderStatus.EXECUTED.value,
        StealthOrderStatus.ERROR.value,
    }
    return sorted(
        stealth_order_id
        for stealth_order_id, (_outbox_id, status) in latest_status.items()
        if stealth_order_id not in live_ids and status in terminal_statuses
    )


def _load_submission_evidence(
    cursor: Any,
    lineage_ids: Sequence[str],
    findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = _fetch_rows(
        cursor,
        """
        SELECT
            event_id::text AS event_id,
            created_at,
            event_time_exchange,
            event_time_ingested,
            client_order_id,
            order_id AS exchange_order_id,
            parent_client_order_id,
            stealth_order_id,
            product_id,
            side,
            price,
            size,
            event_status_to
        FROM order_event_stream
        WHERE client_order_id = ANY(%s)
          AND event_type = %s
          AND source_channel = %s
        ORDER BY COALESCE(event_time_exchange, event_time_ingested, created_at), id
        """,
        (
            list(lineage_ids),
            EventStreamType.ORDER_SUBMITTED.value,
            EventSourceChannel.REST_SUBMIT.value,
        ),
    )
    mappings: dict[str, set[str]] = {}
    pair_counts: Counter[tuple[str, str]] = Counter()
    for row in rows:
        exchange_order_id = row.get("exchange_order_id")
        client_order_id = row.get("client_order_id")
        if not exchange_order_id or not client_order_id:
            continue
        exchange_text = str(exchange_order_id)
        client_text = str(client_order_id)
        mappings.setdefault(exchange_text, set()).add(client_text)
        pair_counts[(exchange_text, client_text)] += 1
    for exchange_order_id, client_ids in sorted(mappings.items()):
        if len(client_ids) > 1:
            findings.append(
                _finding(
                    "error",
                    "ambiguous_submission_mapping",
                    "One exchange order_id has canonical submissions for multiple client IDs.",
                    exchange_order_id=exchange_order_id,
                    client_order_ids=sorted(client_ids),
                )
            )
    for (exchange_order_id, client_order_id), count in sorted(pair_counts.items()):
        if count > 1:
            findings.append(
                _finding(
                    "warning",
                    "duplicate_submission_pair",
                    "A canonical client/exchange submission pair appears more than once.",
                    exchange_order_id=exchange_order_id,
                    client_order_id=client_order_id,
                    row_count=count,
                )
            )
    return rows


def _canonical_submission_map(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for row in rows:
        exchange_order_id = row.get("exchange_order_id")
        client_order_id = row.get("client_order_id")
        if exchange_order_id and client_order_id:
            result.setdefault(str(exchange_order_id), set()).add(
                str(client_order_id)
            )
    return result


def _load_exact_fills(
    cursor: Any,
    root_client_order_id: str,
    lineage_ids: Sequence[str],
    submission_map: Mapping[str, set[str]],
    findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = _fetch_rows(
        cursor,
        """
        SELECT
            exchange_entry_id,
            exchange_trade_id,
            exchange_order_id,
            client_order_id,
            root_client_order_id,
            instrument,
            side,
            quantity,
            price,
            fees,
            trade_time,
            sequence_timestamp,
            liquidity_indicator,
            size_in_quote,
            created_at
        FROM fill_ledger
        WHERE root_client_order_id = %s
           OR client_order_id = ANY(%s)
        ORDER BY trade_time, exchange_entry_id
        """,
        (root_client_order_id, list(lineage_ids)),
    )
    lineage_set = set(lineage_ids)
    for row in rows:
        client_order_id = str(row.get("client_order_id") or "")
        stored_root = str(row.get("root_client_order_id") or "")
        exchange_order_id = str(row.get("exchange_order_id") or "")
        if client_order_id not in lineage_set:
            findings.append(
                _finding(
                    "error",
                    "fill_client_outside_flat_lineage",
                    "An exact fill names a client ID outside root/direct-child membership.",
                    exchange_entry_id=row.get("exchange_entry_id"),
                    client_order_id=client_order_id,
                    expected_root_client_order_id=root_client_order_id,
                )
            )
        if stored_root != root_client_order_id:
            findings.append(
                _finding(
                    "error",
                    "fill_root_mismatch",
                    "An exact fill stores a different root_client_order_id.",
                    exchange_entry_id=row.get("exchange_entry_id"),
                    stored_root_client_order_id=stored_root,
                    expected_root_client_order_id=root_client_order_id,
                )
            )
        mapped_clients = submission_map.get(exchange_order_id, set())
        if client_order_id not in mapped_clients:
            findings.append(
                _finding(
                    "error",
                    "fill_missing_canonical_submission",
                    "An exact fill lacks matching canonical REST-submission ownership evidence.",
                    exchange_entry_id=row.get("exchange_entry_id"),
                    exchange_order_id=exchange_order_id,
                    client_order_id=client_order_id,
                    canonical_client_order_ids=sorted(mapped_clients),
                )
            )
    return rows


def _load_execution_state(
    cursor: Any,
    root_client_order_id: str,
    lineage_ids: Sequence[str],
    submission_map: Mapping[str, set[str]],
    findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = _fetch_rows(
        cursor,
        """
        SELECT
            client_order_id,
            root_client_order_id,
            exchange_order_id,
            product_id,
            side,
            intended_size,
            provisional_status,
            max_provisional_filled_size,
            max_provisional_filled_value,
            max_provisional_total_fees,
            max_provisional_number_of_fills,
            max_completion_percentage,
            outstanding_hold_amount,
            observation_revision,
            sync_status,
            sync_reason,
            effect_status,
            rest_status,
            rest_filled_size,
            rest_fill_count,
            rest_weighted_average_price,
            rest_total_commission,
            rest_outstanding_hold_amount,
            rest_settled,
            stable_pass_count,
            last_complete_pass_at,
            converged_fill_set_digest,
            next_attempt_at,
            retry_count,
            last_error,
            quarantine_reason,
            effect_applied_at,
            created_at,
            updated_at
        FROM order_execution_state
        WHERE root_client_order_id = %s
           OR client_order_id = ANY(%s)
        ORDER BY created_at, client_order_id
        """,
        (root_client_order_id, list(lineage_ids)),
    )
    lineage_set = set(lineage_ids)
    for row in rows:
        client_order_id = str(row.get("client_order_id") or "")
        stored_root = str(row.get("root_client_order_id") or "")
        if client_order_id not in lineage_set or stored_root != root_client_order_id:
            findings.append(
                _finding(
                    "error",
                    "execution_state_lineage_mismatch",
                    "Durable execution state disagrees with flat strategy membership.",
                    client_order_id=client_order_id,
                    stored_root_client_order_id=stored_root,
                    expected_root_client_order_id=root_client_order_id,
                )
            )
        exchange_order_id = row.get("exchange_order_id")
        if exchange_order_id:
            mapped_clients = submission_map.get(str(exchange_order_id), set())
            if client_order_id not in mapped_clients:
                findings.append(
                    _finding(
                        "error",
                        "execution_state_missing_canonical_submission",
                        "Accepted execution identity lacks matching canonical submission evidence.",
                        client_order_id=client_order_id,
                        exchange_order_id=exchange_order_id,
                        canonical_client_order_ids=sorted(mapped_clients),
                    )
                )
    return rows


def _load_provisional_observations(
    cursor: Any,
    lineage_ids: Sequence[str],
) -> list[dict[str, Any]]:
    return _fetch_rows(
        cursor,
        """
        SELECT
            id,
            client_order_id,
            exchange_order_id,
            source,
            generation,
            sequence_num,
            exchange_timestamp,
            wire_event_type,
            status,
            cumulative_filled_size,
            filled_value,
            total_fees,
            number_of_fills,
            completion_percentage,
            outstanding_hold_amount,
            observed_at
        FROM order_observation_audit
        WHERE client_order_id = ANY(%s)
        ORDER BY observed_at, id
        """,
        (list(lineage_ids),),
    )


def _load_terminal_decisions(
    cursor: Any,
    root_client_order_id: str,
    lineage_ids: Sequence[str],
) -> list[dict[str, Any]]:
    return _fetch_rows(
        cursor,
        """
        SELECT
            source_client_order_id,
            follow_up_kind,
            source_exchange_order_id,
            source_stealth_order_id::text AS source_stealth_order_id,
            root_client_order_id,
            decision,
            follow_up_client_order_id::text AS follow_up_client_order_id,
            root_replacement_count,
            created_at,
            updated_at
        FROM terminal_follow_up_decisions
        WHERE root_client_order_id = %s
           OR source_client_order_id = ANY(%s)
           OR follow_up_client_order_id::text = ANY(%s)
        ORDER BY created_at, source_client_order_id, follow_up_kind
        """,
        (root_client_order_id, list(lineage_ids), list(lineage_ids)),
    )


def _load_moves(
    cursor: Any,
    lineage_ids: Sequence[str],
    stealth_ids: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    parent_moves = _fetch_rows(
        cursor,
        """
        SELECT
            id,
            original_parent_client_order_id,
            new_parent_client_order_id,
            manual_move_command_id::text AS manual_move_command_id,
            manual_move_command_fingerprint,
            move_on_cancel,
            moved_at,
            reason,
            created_at
        FROM order_moves
        WHERE original_parent_client_order_id = ANY(%s)
           OR new_parent_client_order_id = ANY(%s)
        ORDER BY created_at, id
        """,
        (list(lineage_ids), list(lineage_ids)),
    )
    stealth_moves: list[dict[str, Any]] = []
    if stealth_ids:
        stealth_moves = _fetch_rows(
            cursor,
            """
            SELECT
                id,
                stealth_order_id,
                old_placement_client_order_id,
                old_exchange_order_id,
                old_submitted_price,
                new_placement_client_order_id,
                new_exchange_order_id,
                new_submitted_price,
                reason,
                status,
                error_message IS NOT NULL AS has_error,
                market_bid,
                market_ask,
                moved_at
            FROM stealth_order_moves
            WHERE stealth_order_id = ANY(%s)
            ORDER BY moved_at, id
            """,
            (list(stealth_ids),),
        )
    return {"order_moves": parent_moves, "stealth_order_moves": stealth_moves}


def _load_lifecycle_audit_projections(
    cursor: Any,
    root_client_order_id: str,
    lineage_ids: Sequence[str],
    stealth_ids: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    lifecycle_rows: list[dict[str, Any]] = []
    snapshot_rows: list[dict[str, Any]] = []
    if stealth_ids:
        lifecycle_rows = _fetch_rows(
            cursor,
            """
            SELECT
                id,
                event_id::text AS event_id,
                outbox_id,
                created_at,
                stealth_order_id::text AS stealth_order_id,
                lifecycle_event,
                previous_lifecycle_event,
                status_from,
                status_to,
                event_time,
                product_id,
                side,
                size,
                total_size,
                limit_price,
                reason,
                parent_order_id::text AS parent_order_id,
                placed_order_id::text AS placed_order_id,
                exchange_order_id,
                failure_reason
            FROM stealth_order_lifecycle_history
            WHERE stealth_order_id::text = ANY(%s)
            ORDER BY COALESCE(event_time, created_at), id
            """,
            (list(stealth_ids),),
        )
        snapshot_rows = _fetch_rows(
            cursor,
            """
            SELECT
                id,
                created_at,
                stealth_order_id::text AS stealth_order_id,
                status,
                revealed_size,
                remaining_size,
                executed_size,
                condition_met,
                condition_first_met_at,
                market_price,
                market_bid,
                market_ask,
                market_spread,
                market_volume_1m
            FROM stealth_order_snapshots
            WHERE stealth_order_id::text = ANY(%s)
            ORDER BY created_at, id
            """,
            (list(stealth_ids),),
        )

    reveal_rows = _fetch_rows(
        cursor,
        """
        SELECT
            id,
            created_at,
            stealth_order_id::text AS stealth_order_id,
            reveal_number,
            revealed_size,
            placement_price,
            placed_order_id::text AS placed_order_id,
            placement_client_order_id::text AS placement_client_order_id,
            exchange_order_id,
            placement_status,
            placement_success,
            cancelled_for_reprice,
            reprice_reason,
            reveal_event_type,
            anchor_target_price,
            anchor_max_price,
            reference_price_source,
            reference_price,
            reference_bid,
            reference_ask,
            market_price,
            market_bid,
            market_ask,
            market_spread,
            market_volume_1m,
            market_source,
            reveal_trigger_reason,
            reveal_trigger_data ->> 'reveal_time' AS reveal_time
        FROM stealth_order_reveal_history
        WHERE stealth_order_id::text = ANY(%s)
           OR placed_order_id::text = ANY(%s)
           OR placement_client_order_id::text = ANY(%s)
        ORDER BY created_at, id
        """,
        (list(stealth_ids), list(lineage_ids), list(lineage_ids)),
    )

    event_rows = _fetch_rows(
        cursor,
        """
        SELECT
            id,
            event_id::text AS event_id,
            created_at,
            event_time_exchange,
            event_time_ingested,
            product_id,
            client_order_id,
            order_id AS exchange_order_id,
            parent_client_order_id,
            stealth_order_id,
            event_type,
            event_status_from,
            event_status_to,
            side,
            price,
            size,
            cumulative_filled_size,
            leaves_size,
            fee,
            fee_currency,
            trigger_type,
            source_channel,
            idempotency_key
        FROM order_event_stream
        WHERE client_order_id = ANY(%s)
           OR parent_client_order_id = %s
           OR stealth_order_id = ANY(%s)
        ORDER BY COALESCE(event_time_exchange, event_time_ingested, created_at), id
        """,
        (list(lineage_ids), root_client_order_id, list(stealth_ids)),
    )
    return {
        "lifecycle_history": lifecycle_rows,
        "reveal_history": reveal_rows,
        "snapshots": snapshot_rows,
        "event_stream": event_rows,
    }


def _nearest_tick(row: Mapping[str, Any]) -> dict[str, Any] | None:
    reveal_time = row.get("reveal_recorded_at")
    candidates: list[tuple[float, str, dict[str, Any]]] = []
    if isinstance(reveal_time, datetime):
        for prefix, relation in (("before", "at_or_before"), ("after", "at_or_after")):
            tick_time = row.get(f"{prefix}_tick_time")
            if not isinstance(tick_time, datetime):
                continue
            candidates.append(
                (
                    abs((tick_time - reveal_time).total_seconds()),
                    relation,
                    {
                        "timestamp": tick_time,
                        "price": row.get(f"{prefix}_tick_price"),
                        "best_bid": row.get(f"{prefix}_tick_best_bid"),
                        "best_ask": row.get(f"{prefix}_tick_best_ask"),
                        "source_product_id": row.get(
                            f"{prefix}_tick_source_product_id"
                        ),
                        "trading_product_id": row.get(
                            f"{prefix}_tick_trading_product_id"
                        ),
                    },
                )
            )
    if not candidates:
        return None
    delta_seconds, relation, tick = min(candidates, key=lambda item: item[0])
    return {**tick, "relation": relation, "absolute_delta_seconds": delta_seconds}


def _load_market_context(
    cursor: Any,
    reveal_rows: Sequence[Mapping[str, Any]],
    findings: list[dict[str, Any]],
) -> dict[str, Any]:
    relation = _fetch_one(
        cursor,
        "SELECT to_regclass('public.market_tick')::text AS relation_name",
    )
    if not relation or relation.get("relation_name") is None:
        findings.append(
            _finding(
                "warning",
                "market_tick_unavailable",
                "Optional market_tick telemetry is not present in this database.",
            )
        )
        return {"available": False, "rows": []}

    reveal_ids = [row["id"] for row in reveal_rows if row.get("id") is not None]
    if not reveal_ids:
        return {"available": True, "rows": []}

    rows = _fetch_rows(
        cursor,
        """
        SELECT
            rh.id AS reveal_history_id,
            rh.created_at AS reveal_recorded_at,
            so.product_id,
            before_tick.ts AS before_tick_time,
            before_tick.price AS before_tick_price,
            before_tick.best_bid AS before_tick_best_bid,
            before_tick.best_ask AS before_tick_best_ask,
            before_tick.source_product_id AS before_tick_source_product_id,
            before_tick.trading_product_id AS before_tick_trading_product_id,
            after_tick.ts AS after_tick_time,
            after_tick.price AS after_tick_price,
            after_tick.best_bid AS after_tick_best_bid,
            after_tick.best_ask AS after_tick_best_ask,
            after_tick.source_product_id AS after_tick_source_product_id,
            after_tick.trading_product_id AS after_tick_trading_product_id
        FROM stealth_order_reveal_history AS rh
        JOIN stealth_orders AS so
          ON so.stealth_order_id = rh.stealth_order_id
        LEFT JOIN LATERAL (
            SELECT
                tick.ts,
                tick.price,
                tick.best_bid,
                tick.best_ask,
                tick.product_id AS source_product_id,
                COALESCE(
                    NULLIF(
                        to_jsonb(tick)->>'trading_product_id',
                        ''
                    ),
                    tick.product_id
                ) AS trading_product_id
            FROM market_tick AS tick
            WHERE COALESCE(
                    NULLIF(
                        to_jsonb(tick)->>'trading_product_id',
                        ''
                    ),
                    tick.product_id
                  ) = so.product_id
              AND ts <= rh.created_at
            ORDER BY ts DESC
            LIMIT 1
        ) AS before_tick ON TRUE
        LEFT JOIN LATERAL (
            SELECT
                tick.ts,
                tick.price,
                tick.best_bid,
                tick.best_ask,
                tick.product_id AS source_product_id,
                COALESCE(
                    NULLIF(
                        to_jsonb(tick)->>'trading_product_id',
                        ''
                    ),
                    tick.product_id
                ) AS trading_product_id
            FROM market_tick AS tick
            WHERE COALESCE(
                    NULLIF(
                        to_jsonb(tick)->>'trading_product_id',
                        ''
                    ),
                    tick.product_id
                  ) = so.product_id
              AND ts >= rh.created_at
            ORDER BY ts ASC
            LIMIT 1
        ) AS after_tick ON TRUE
        WHERE rh.id = ANY(%s)
        ORDER BY rh.created_at, rh.id
        """,
        (reveal_ids,),
    )
    normalized = [
        {
            "reveal_history_id": row.get("reveal_history_id"),
            "reveal_recorded_at": row.get("reveal_recorded_at"),
            "product_id": row.get("product_id"),
            "nearest_tick": _nearest_tick(row),
        }
        for row in rows
    ]
    return {"available": True, "rows": normalized}


def _section(evidence_class: str, rows: Any) -> dict[str, Any]:
    return {"evidence_class": evidence_class, "rows": rows}


def _summarize_findings(
    findings: Sequence[Mapping[str, Any]],
    *,
    completed: bool,
) -> dict[str, Any]:
    counts = Counter(str(finding.get("severity")) for finding in findings)
    return {
        "completed": completed,
        "finding_counts": {
            "error": counts.get("error", 0),
            "warning": counts.get("warning", 0),
            "info": counts.get("info", 0),
        },
        "has_errors": counts.get("error", 0) > 0,
    }


def _resolution_error_payload(
    scope: Mapping[str, Any],
    error: AuditResolutionError,
) -> dict[str, Any]:
    finding = _finding("error", error.code, str(error), **error.details)
    return {
        "schema_version": 1,
        "audit_scope": dict(scope),
        "summary": _summarize_findings([finding], completed=False),
        "identifier_resolution": error.details,
        "findings": [finding],
    }


def _collect_audit(
    cursor: Any,
    target: Mapping[str, str],
    scope: Mapping[str, Any],
    *,
    include_market_context: bool,
) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    resolved_client_order_id, resolution = _resolve_requested_client_id(
        cursor,
        target,
        findings,
    )
    root_client_order_id, lineage_rows, nested_parent_rows = _resolve_flat_lineage(
        cursor,
        resolved_client_order_id,
        findings,
    )
    lineage_ids = [
        str(row["client_order_id"])
        for row in lineage_rows
        if row.get("client_order_id")
    ]

    stealth_rows, nested_stealth_rows = _load_stealth_strategy_rows(
        cursor,
        root_client_order_id,
        findings,
    )
    live_stealth_ids = [
        str(row["stealth_order_id"])
        for row in stealth_rows
        if row.get("stealth_order_id")
    ]
    audit_stealth_ids = _audit_stealth_ids(lineage_rows, stealth_rows)
    projections = _load_lifecycle_audit_projections(
        cursor,
        root_client_order_id,
        lineage_ids,
        audit_stealth_ids,
    )
    archived_terminal_stealth_ids = _terminal_archived_stealth_ids(
        projections["lifecycle_history"],
        live_stealth_ids,
    )
    _validate_execution_ownership(
        lineage_rows,
        stealth_rows,
        archived_terminal_stealth_ids,
        root_client_order_id,
        findings,
    )

    submissions = _load_submission_evidence(cursor, lineage_ids, findings)
    submission_map = _canonical_submission_map(submissions)
    fills = _load_exact_fills(
        cursor,
        root_client_order_id,
        lineage_ids,
        submission_map,
        findings,
    )
    execution_state = _load_execution_state(
        cursor,
        root_client_order_id,
        lineage_ids,
        submission_map,
        findings,
    )
    observations = _load_provisional_observations(cursor, lineage_ids)
    decisions = _load_terminal_decisions(
        cursor,
        root_client_order_id,
        lineage_ids,
    )
    moves = _load_moves(cursor, lineage_ids, audit_stealth_ids)
    market_context = {
        "requested": include_market_context,
        "available": None,
        "rows": [],
    }
    if include_market_context:
        market_context.update(
            _load_market_context(
                cursor,
                projections["reveal_history"],
                findings,
            )
        )

    completed_scope = {
        **dict(scope),
        "resolved_client_order_id": resolved_client_order_id,
        "root_client_order_id": root_client_order_id,
    }
    return {
        "schema_version": 1,
        "audit_scope": completed_scope,
        "summary": _summarize_findings(findings, completed=True),
        "identifier_resolution": resolution,
        "strategy_lineage": {
            "evidence_class": "durable_strategy_membership",
            "root_client_order_id": root_client_order_id,
            "rows": lineage_rows,
            "nested_rows_excluded_from_lineage": nested_parent_rows,
        },
        "stealth_strategy_state": {
            "evidence_class": "durable_strategy_state",
            "rows": stealth_rows,
            "archived_terminal_order_ids": archived_terminal_stealth_ids,
            "nested_rows_excluded_from_lineage": nested_stealth_rows,
        },
        "canonical_submission_evidence": _section(
            "canonical_ownership_evidence",
            submissions,
        ),
        "exact_fills": _section("authoritative_exact_execution", fills),
        "execution_state": _section(
            "durable_reconciliation_state",
            execution_state,
        ),
        "provisional_observations": _section(
            "provisional_cumulative_observation",
            observations,
        ),
        "terminal_follow_up_decisions": _section(
            "durable_first_decision_ledger",
            decisions,
        ),
        "moves": {
            "evidence_class": "durable_move_audit",
            **moves,
        },
        "lifecycle_audit_projections": {
            "evidence_class": (
                "mixed_durability_non_authoritative_projection"
            ),
            "durability": {
                "lifecycle_history": "durable_outbox_projection",
                "snapshots": "durable_outbox_projection",
                "reveal_history": "secondary_best_effort_projection",
                "event_stream": "mixed_source_projection",
            },
            **projections,
        },
        "market_context": {
            "evidence_class": (
                "best_effort_non_authoritative_market_context"
            ),
            **market_context,
        },
        "findings": findings,
    }


def run_audit(
    db: PostgresDB,
    target: Mapping[str, str],
    scope: Mapping[str, Any],
    *,
    include_market_context: bool,
) -> dict[str, Any]:
    """Run one consistent read-only audit after caller scope disclosure."""

    with db.get_cursor() as cursor:
        cursor.execute(READ_ONLY_TRANSACTION_SQL)
        try:
            return _collect_audit(
                cursor,
                target,
                scope,
                include_market_context=include_market_context,
            )
        except AuditResolutionError as error:
            # Convert expected resolution failures inside the cursor context so
            # PostgresDB can close the read-only transaction normally.
            return _resolution_error_payload(scope, error)


def _emit_json(payload: Mapping[str, Any], stream: TextIO) -> None:
    json.dump(_jsonable(payload), stream, sort_keys=True, indent=2)
    stream.write("\n")


def _emit_human(payload: Mapping[str, Any], stream: TextIO) -> None:
    ordered_sections = (
        "audit_scope",
        "summary",
        "identifier_resolution",
        "strategy_lineage",
        "stealth_strategy_state",
        "canonical_submission_evidence",
        "exact_fills",
        "execution_state",
        "provisional_observations",
        "terminal_follow_up_decisions",
        "moves",
        "lifecycle_audit_projections",
        "market_context",
        "findings",
    )
    for section_name in ordered_sections:
        if section_name not in payload:
            continue
        stream.write(f"\n=== {section_name} ===\n")
        stream.write(
            json.dumps(
                _jsonable(payload[section_name]),
                sort_keys=True,
                indent=2,
            )
            + "\n"
        )


def main(
    argv: Sequence[str] | None = None,
    *,
    db_factory: Callable[[], PostgresDB] = PostgresDB,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    args = _build_parser().parse_args(argv)
    output = stdout if stdout is not None else sys.stdout
    errors = stderr if stderr is not None else sys.stderr
    target = _target_from_args(args)

    db = db_factory()
    scope = _scope_disclosure(
        db,
        target,
        include_market_context=args.include_market_context,
    )
    _emit_scope_disclosure(scope, errors)

    try:
        payload = run_audit(
            db,
            target,
            scope,
            include_market_context=args.include_market_context,
        )
    finally:
        db.disconnect()

    if args.human:
        _emit_human(payload, output)
    else:
        _emit_json(payload, output)

    summary = payload.get("summary") or {}
    return 1 if summary.get("has_errors") or not summary.get("completed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
