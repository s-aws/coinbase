"""Regression: post-only retry must not orphan the placement from
its stealth chain.

Background (2026-05-01 production incident)
============================================

The first deploy of the post-only retry loop generated a fresh COID
on every POST_ONLY rejection but left the order_parent admission
OUTSIDE the retry loop. The pre-insert ran once with the original
COID; when the original COID equalled ``stealth_order_id`` (the
no-reprice policy path) the pre-insert was skipped entirely.

Result: when the retry succeeded with a new COID, the WS user-channel
handler arrived first, found no chain-linked row, and inserted the
placement as a NEW ROOT in ``order_parent`` — orphaning it from the
stealth chain root. Concretely (from production logs):

    16:07:21,895 - post_only_retry: rejected=c88c3aed, next=b4b772bb
    16:07:22,116 - parent_order_entry_created (b4b772bb)  [WS]
    16:07:22,120 - WARNING - No parent order found to update status
    16:07:22,128 - ✓ Root parent order inserted: b4b772bb (DB ID: 64)
                   ^^^^ should have been a CHILD of e30d58d8

Contract under test
====================

1. The durable admission helper exists and is called from inside the retry
   loop, before REST.
2. Each retry attempt with a fresh COID gets one atomic parent+journal
   admission.
3. POST_ONLY rejections finalize that same attempt durably, atomically marking
   its placement parent failed.
4. The success log reports the ACTUAL submitted price (post-retry),
   not the stale ``reveal_plan.submitted_limit_price``.
"""
from __future__ import annotations

from pathlib import Path

import pytest


_STEALTH_MANAGER_SRC = (
    Path(__file__).resolve().parents[2]
    / "core"
    / "stealth_order_manager.py"
).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Static-source guards
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_atomic_admission_helper_exists():
    """A per-attempt durable admission boundary must own pre-REST writes."""
    assert "def _prepare_durable_placement_attempt" in _STEALTH_MANAGER_SRC


@pytest.mark.regression
def test_atomic_admission_called_from_inside_retry_loop():
    """Admission must run inside the loop before each attempt's REST call."""
    # Find the retry loop.
    loop_marker = "for attempt_num in range(1, max_attempts + 1):"
    assert loop_marker in _STEALTH_MANAGER_SRC, (
        "Retry loop marker missing — test needs updating"
    )
    loop_start = _STEALTH_MANAGER_SRC.index(loop_marker)
    # Find the next REST call after the loop start.
    rest_call_marker = "rest_client.place_limit_order("
    rest_idx = _STEALTH_MANAGER_SRC.index(rest_call_marker, loop_start)
    # Atomic parent+journal admission must appear before REST.
    body = _STEALTH_MANAGER_SRC[loop_start:rest_idx]
    assert "self._prepare_durable_placement_attempt(" in body, (
        "Atomic admission must run before place_limit_order inside the retry "
        "loop or a retry can reach Coinbase without durable ownership."
    )
    assert "placement_client_order_id=attempt_coid" in body


@pytest.mark.regression
def test_rejected_attempt_is_durably_finalized():
    """A rejection must finalize the same journal/parent transaction."""
    loop_start = _STEALTH_MANAGER_SRC.index(
        "for attempt_num in range(1, max_attempts + 1):"
    )
    loop_end = _STEALTH_MANAGER_SRC.index(
        "if classification is None or not classification.accepted:",
        loop_start,
    )
    loop_body = _STEALTH_MANAGER_SRC[loop_start:loop_end]
    assert "self._finalize_durable_placement_attempt(" in loop_body
    assert "placement_client_order_id=attempt_coid" in loop_body
    assert "outcome=classification.outcome" in loop_body


@pytest.mark.regression
def test_success_log_uses_actual_submitted_price_not_plan():
    """The placed-successfully log must report the ACTUAL submitted
    price (post-retry), not the stale plan price. Pre-fix: every
    retry-success log mis-reported the original ticker price."""
    assert "actual_submitted_price = float(order_for_submission" in _STEALTH_MANAGER_SRC
    # The stale pattern (reading directly from reveal_plan in the
    # success log) must be gone from the success log block.
    success_log_marker = '"event": "stealth_order_slice_placed_successfully"'
    assert success_log_marker in _STEALTH_MANAGER_SRC
    success_log_idx = _STEALTH_MANAGER_SRC.index(success_log_marker)
    # Look at a window around the success log.
    window = _STEALTH_MANAGER_SRC[success_log_idx:success_log_idx + 1500]
    assert '"submitted_limit_price": actual_submitted_price' in window, (
        "Success log must use actual_submitted_price (post-retry), "
        "not reveal_plan.submitted_limit_price (pre-retry)."
    )


@pytest.mark.regression
def test_admission_and_finalization_use_the_same_attempt_coid():
    """Admission, REST, and outcome finalization share one internal ID."""
    loop_start = _STEALTH_MANAGER_SRC.index(
        "for attempt_num in range(1, max_attempts + 1):"
    )
    loop_end = _STEALTH_MANAGER_SRC.index(
        "if classification is None or not classification.accepted:",
        loop_start,
    )
    loop_body = _STEALTH_MANAGER_SRC[loop_start:loop_end]
    assert "placement_client_order_id=attempt_coid" in loop_body
    assert "client_order_id=attempt_coid" in loop_body
    assert loop_body.count("placement_client_order_id=attempt_coid") >= 2
