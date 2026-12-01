"""Regression: 2026-04-30 ``list_fills`` parameter-name mismatch.

Background
==========

``CoinbaseRestClient.list_fills`` exposes a friendly API
(``product_id``, ``start_date``, ``end_date``, ``order_id``) that
internally must be remapped to the SDK's actual parameter names
(``product_ids`` list, ``start_sequence_timestamp``,
``end_sequence_timestamp``, ``order_ids`` list).

The Coinbase SDK's ``RESTClient.get_fills`` accepts ``**kwargs`` and
**silently drops** any unknown parameter names. When this wrapper
forwarded the friendly names verbatim, the date and product filters
became no-ops and the call returned ALL historical fills (back to
2022). Symptom on 2026-04-30: a 24h fee report summed 85,695 fills
(actual: 543) and reported 141,522 in commissions for products the
user had not traded recently (actual: 1,399 across two products).

The same wrapper is now used by authoritative execution reconciliation for
fully paginated per-order fill lookup and overlapping account scans. Silently
dropped order/date filters would return unscoped history instead of the
requested evidence; the wrapper therefore remains a strict transport boundary.

Fix
===

Map friendly names to the SDK names inside the wrapper (see
``external/coinbase_client.py::list_fills``).

These tests pin the contract:

1. The wrapper must call the SDK with the **SDK-side** parameter names.
2. A static-source guard prevents anyone from re-introducing the
   user-facing names as kwargs to ``self._client.get_fills(...)``.
"""
from __future__ import annotations

import ast
import queue
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from requests import Response
from requests.exceptions import HTTPError


@pytest.mark.regression
@pytest.mark.parametrize("sdk_object", [False, True])
@pytest.mark.parametrize(
    ("payload", "expected_has_next"),
    [
        ({"fills": [{"entry_id": "fill-1"}], "cursor": "next-page"}, True),
        ({"fills": [{"entry_id": "fill-1"}], "cursor": ""}, False),
        ({"fills": [{"entry_id": "fill-1"}]}, False),
        ({"fills": [], "cursor": "last-page"}, False),
        ({"fills": [], "cursor": ""}, False),
        (
            {"fills": [{"entry_id": "fill-1"}], "cursor": "last-page", "has_next": False},
            False,
        ),
    ],
)
def test_list_fills_normalizes_cursor_pagination_without_mutating_sdk_response(
    payload, expected_has_next, sdk_object
):
    from external.coinbase_client import CoinbaseRestClient

    sdk = MagicMock()
    if sdk_object:
        sdk.get_fills.return_value.to_dict.return_value = payload
    else:
        sdk.get_fills.return_value = payload
    original = dict(payload)

    result = CoinbaseRestClient(sdk).list_fills()

    assert result == {**original, "has_next": expected_has_next}
    assert result is not payload
    assert payload == original


@pytest.mark.regression
def test_list_fills_maps_friendly_names_to_sdk_param_names():
    """The wrapper must translate ``product_id`` → ``product_ids``,
    ``start_date`` → ``start_sequence_timestamp``,
    ``end_date`` → ``end_sequence_timestamp``,
    ``order_id`` → ``order_ids``. Otherwise the SDK silently drops
    the filters and returns all-time fills."""
    from external.coinbase_client import CoinbaseRestClient

    fake_sdk_response = MagicMock()
    fake_sdk_response.to_dict.return_value = {"fills": [], "cursor": ""}

    client = CoinbaseRestClient.__new__(CoinbaseRestClient)
    client._client = MagicMock()
    client._client.get_fills.return_value = fake_sdk_response

    client.list_fills(
        order_id="ord-1",
        product_id="BTC-USDC",
        start_date="2026-04-29T08:00:00Z",
        end_date="2026-04-30T08:00:00Z",
        cursor="cur-1",
        limit=42,
    )

    client._client.get_fills.assert_called_once()
    forwarded = client._client.get_fills.call_args.kwargs
    assert forwarded.get("product_ids") == ["BTC-USDC"], (
        f"product_id must be mapped to product_ids list; got {forwarded!r}"
    )
    assert forwarded.get("order_ids") == ["ord-1"], (
        f"order_id must be mapped to order_ids list; got {forwarded!r}"
    )
    assert forwarded.get("start_sequence_timestamp") == "2026-04-29T08:00:00Z", (
        f"start_date must be mapped to start_sequence_timestamp; got {forwarded!r}"
    )
    assert forwarded.get("end_sequence_timestamp") == "2026-04-30T08:00:00Z", (
        f"end_date must be mapped to end_sequence_timestamp; got {forwarded!r}"
    )
    assert forwarded.get("cursor") == "cur-1"
    assert forwarded.get("limit") == 42

    # And the user-facing names must NOT appear, since the SDK silently
    # ignores them and would mask any future regression.
    for forbidden in ("product_id", "order_id", "start_date", "end_date"):
        assert forbidden not in forwarded, (
            f"User-facing name {forbidden!r} leaked through to SDK kwargs "
            f"(SDK will silently drop it). Forwarded: {forwarded!r}"
        )


@pytest.mark.regression
def test_list_fills_omits_filter_kwargs_when_none():
    """When friendly args are None, the wrapper must NOT pass the
    SDK-side keys at all (so the SDK uses its own defaults)."""
    from external.coinbase_client import CoinbaseRestClient

    fake = MagicMock()
    fake.to_dict.return_value = {"fills": []}
    client = CoinbaseRestClient.__new__(CoinbaseRestClient)
    client._client = MagicMock()
    client._client.get_fills.return_value = fake

    client.list_fills()

    forwarded = client._client.get_fills.call_args.kwargs
    for key in (
        "product_ids", "order_ids",
        "start_sequence_timestamp", "end_sequence_timestamp",
        "cursor",
    ):
        assert key not in forwarded, (
            f"{key!r} must be omitted when caller did not supply a value; "
            f"got {forwarded!r}"
        )


@pytest.mark.regression
def test_list_fills_retries_429_through_shared_read_gate():
    """Read-only 429s retry without changing the scoped fill request."""
    from external.coinbase_client import CoinbaseRestClient

    response = Response()
    response.status_code = 429
    response.headers["Retry-After"] = "0"
    rate_limit_error = HTTPError("rate limited", response=response)
    sdk = MagicMock()
    sdk.get_fills.side_effect = [
        rate_limit_error,
        {"fills": [], "cursor": ""},
    ]
    client = CoinbaseRestClient(sdk)

    result = client.list_fills(order_id="exchange-order", limit=25)

    assert result == {"fills": [], "cursor": "", "has_next": False}
    assert sdk.get_fills.call_count == 2
    assert sdk.get_fills.call_args_list[0].kwargs == (
        sdk.get_fills.call_args_list[1].kwargs
    )
    assert sdk.get_fills.call_args.kwargs == {
        "limit": 25,
        "order_ids": ["exchange-order"],
    }


@pytest.mark.regression
def test_read_only_429_retries_are_bounded():
    """A persistent venue limit propagates after three total read attempts."""
    from external.coinbase_client import CoinbaseRestClient

    response = Response()
    response.status_code = 429
    response.headers["Retry-After"] = "0"
    sdk = MagicMock()
    sdk.get_fills.side_effect = [
        HTTPError("rate limited", response=response),
        HTTPError("rate limited", response=response),
        HTTPError("rate limited", response=response),
    ]
    client = CoinbaseRestClient(sdk)

    with pytest.raises(HTTPError, match="rate limited"):
        client.list_fills(order_id="exchange-order")

    assert sdk.get_fills.call_count == 3


@pytest.mark.regression
def test_read_rate_limit_gate_serializes_recovery_and_following_reads():
    """Only one recovery or normal read may hold adapter admission."""
    from external.coinbase_client import (
        _ReadOnlyRateLimitGate,
        _ReadRateLimitBudget,
    )

    gate = _ReadOnlyRateLimitGate(missing_budget_spacing_seconds=0.0)
    seed_admission = gate.enter()
    gate.rate_limited(seed_admission, 0.0)
    acquired: queue.Queue = queue.Queue()

    def enter_gate() -> None:
        admission = gate.enter()
        release = threading.Event()
        acquired.put((admission, release))
        if release.wait(timeout=1.0):
            gate.succeeded(
                admission,
                _ReadRateLimitBudget(
                    remaining=10.0,
                    reset_delay_seconds=None,
                ),
            )
        else:
            gate.abandoned(admission)

    workers = [threading.Thread(target=enter_gate) for _ in range(3)]
    for worker in workers:
        worker.start()

    first_admission, release_first = acquired.get(timeout=1.0)
    assert first_admission.recovery_probe is True
    with pytest.raises(queue.Empty):
        acquired.get(timeout=0.02)

    release_first.set()
    second_admission, release_second = acquired.get(timeout=1.0)
    assert second_admission.recovery_probe is False
    gate.abandoned(first_admission)  # A stale lease cannot release this read.
    with pytest.raises(queue.Empty):
        acquired.get(timeout=0.02)

    release_second.set()
    third_admission, release_third = acquired.get(timeout=1.0)
    assert third_admission.recovery_probe is False
    release_third.set()
    for worker in workers:
        worker.join(timeout=1.0)
        assert not worker.is_alive()


@pytest.mark.regression
def test_successful_zero_budget_closes_admission_until_reset():
    """A successful response can proactively close admission before a 429."""
    from external.coinbase_client import (
        _ReadOnlyRateLimitGate,
        _ReadRateLimitBudget,
    )

    gate = _ReadOnlyRateLimitGate(missing_budget_spacing_seconds=0.0)
    initial_admission = gate.enter()
    gate.succeeded(
        initial_admission,
        _ReadRateLimitBudget(remaining=0.0, reset_delay_seconds=0.1),
    )
    acquired: queue.Queue = queue.Queue()
    release = threading.Event()

    def enter_gate() -> None:
        admission = gate.enter()
        acquired.put(admission)
        if release.wait(timeout=1.0):
            gate.succeeded(
                admission,
                _ReadRateLimitBudget(
                    remaining=5.0,
                    reset_delay_seconds=None,
                ),
            )
        else:
            gate.abandoned(admission)

    worker = threading.Thread(target=enter_gate)
    worker.start()
    with pytest.raises(queue.Empty):
        acquired.get(timeout=0.02)

    recovery_admission = acquired.get(timeout=1.0)
    assert recovery_admission.recovery_probe is True
    release.set()
    worker.join(timeout=1.0)
    assert not worker.is_alive()


@pytest.mark.regression
@pytest.mark.parametrize(
    "response",
    [
        {
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": "0.25",
        },
        SimpleNamespace(
            rate_limit_remaining="0",
            rate_limit_reset="0.25",
        ),
    ],
)
def test_successful_rate_limit_budget_reads_raw_and_sdk_header_fields(response):
    """Raw response keys and SDK-normalized attributes have one interpretation."""
    from external.coinbase_client import _successful_rate_limit_budget

    budget = _successful_rate_limit_budget(response)

    assert budget.remaining == 0.0
    assert budget.reset_delay_seconds == pytest.approx(0.25)


@pytest.mark.regression
def test_missing_success_headers_use_conservative_inter_read_spacing():
    """Headerless successes retain a bounded fallback between reads."""
    from external.coinbase_client import (
        _ReadOnlyRateLimitGate,
        _ReadRateLimitBudget,
    )

    gate = _ReadOnlyRateLimitGate(missing_budget_spacing_seconds=0.1)
    initial_admission = gate.enter()
    gate.succeeded(
        initial_admission,
        _ReadRateLimitBudget(remaining=None, reset_delay_seconds=None),
    )
    acquired = threading.Event()
    release = threading.Event()

    def enter_gate() -> None:
        admission = gate.enter()
        acquired.set()
        if release.wait(timeout=1.0):
            gate.succeeded(
                admission,
                _ReadRateLimitBudget(
                    remaining=5.0,
                    reset_delay_seconds=None,
                ),
            )
        else:
            gate.abandoned(admission)

    worker = threading.Thread(target=enter_gate)
    worker.start()
    assert acquired.wait(timeout=0.02) is False
    assert acquired.wait(timeout=1.0) is True
    release.set()
    worker.join(timeout=1.0)
    assert not worker.is_alive()


@pytest.mark.regression
def test_list_fills_body_does_not_pass_user_facing_names_to_sdk():
    """Static-source guard: ensure the user-facing names ``product_id``,
    ``start_date``, ``end_date``, ``order_id`` are not assigned into
    the kwargs dict that ``self._client.get_fills`` is called with.
    The SDK accepts ``**kwargs`` and silently drops unknowns, so a
    future refactor that re-introduces them would not raise — only
    this static guard catches it."""
    repo_root = Path(__file__).resolve().parents[2]
    src = (repo_root / "external" / "coinbase_client.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    target_func = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "list_fills":
            target_func = node
            break

    assert target_func is not None, (
        "list_fills not found in external/coinbase_client.py; "
        "did you rename it? Update this test."
    )

    offenders: list[tuple[int, str]] = []
    for sub in ast.walk(target_func):
        # Look for subscript assignments like  kwargs["product_id"] = ...
        if (
            isinstance(sub, ast.Assign)
            and len(sub.targets) == 1
            and isinstance(sub.targets[0], ast.Subscript)
        ):
            slice_node = sub.targets[0].slice
            key = None
            if isinstance(slice_node, ast.Constant):
                key = slice_node.value
            if key in ("product_id", "start_date", "end_date", "order_id"):
                offenders.append((getattr(sub, "lineno", -1), key))

    assert not offenders, (
        f"list_fills assigns user-facing kwarg name(s) into the SDK call "
        f"dict: {offenders}. The SDK silently drops these — use the "
        f"SDK-side names (product_ids, order_ids, "
        f"start_sequence_timestamp, end_sequence_timestamp) instead. "
        f"This is the 2026-04-30 silent-filter-drop bug regressing."
    )
