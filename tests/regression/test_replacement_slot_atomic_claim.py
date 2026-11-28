"""Regression coverage for replacement-cap atomic claims.

Two related contracts pinned here.

1. Atomic ``claim_replacement_slots`` (2026-04-29 incident)
   ----------------------------------------------------------
   ``can_create_follow_up_order`` was a read-only gate; concurrent
   threads each saw the same stale ``current_order_replacement``
   snapshot and breached the cap. Fix: ``claim_replacement_slots``
   atomically reserves a slot under ``orderbook_lock`` and accounts
   for in-flight pending claims. This API is still used by the
   cancel/full-fill follow-up path (``handle_filled_order``).

"""
from __future__ import annotations

import threading
import pytest

from tests.order_engine_support import build_order_engine_test_double


# ---------------------------------------------------------------------------
# Engine-level: claim_replacement_slots atomicity
# ---------------------------------------------------------------------------


def _setup_parent(engine, parent_id, *, max_repl):
    engine.orderbook.parent_order_ids[parent_id] = {
        "orders": [],
        "target_movement": {"movement": 0.001, "type": "P"},
        "max_order_replacement": max_repl,
        "current_order_replacement": 0,
    }


@pytest.mark.regression
def test_claim_replacement_slots_caps_at_max():
    engine = build_order_engine_test_double()
    _setup_parent(engine, "p1", max_repl=3)

    assert engine.claim_replacement_slots("p1", 2) == 2
    assert engine.claim_replacement_slots("p1", 5) == 1   # only 1 left
    assert engine.claim_replacement_slots("p1", 10) == 0  # full


@pytest.mark.regression
def test_claim_replacement_slots_respects_existing_current():
    engine = build_order_engine_test_double()
    _setup_parent(engine, "p1", max_repl=5)
    engine.orderbook.parent_order_ids["p1"]["current_order_replacement"] = 3

    assert engine.claim_replacement_slots("p1", 10) == 2
    assert engine.claim_replacement_slots("p1", 1) == 0


@pytest.mark.regression
def test_release_replacement_slots_returns_capacity():
    engine = build_order_engine_test_double()
    _setup_parent(engine, "p1", max_repl=2)

    assert engine.claim_replacement_slots("p1", 2) == 2
    assert engine.claim_replacement_slots("p1", 1) == 0
    engine.release_replacement_slots("p1", 1)
    assert engine.claim_replacement_slots("p1", 5) == 1


@pytest.mark.regression
def test_register_child_order_consumes_pending_claim_no_double_count():
    """register_child_order must net-out the pending counter so the
    gate doesn't double-count the same slot once via pre-claim and
    again via the child registration."""
    engine = build_order_engine_test_double()
    _setup_parent(engine, "p1", max_repl=2)

    # Pre-claim 2 slots.
    assert engine.claim_replacement_slots("p1", 2) == 2

    # Mock the DB layer so register_child_order doesn't try to talk to PG.
    import database.order as dbo
    real_increment = dbo.increment_order_parent_replacement_count
    try:
        counts = {"calls": 0}
        def fake_increment(parent):
            counts["calls"] += 1
            return counts["calls"]
        dbo.increment_order_parent_replacement_count = fake_increment

        engine.register_child_order("c1", "p1")
        engine.register_child_order("c2", "p1")
    finally:
        dbo.increment_order_parent_replacement_count = real_increment

    parent = engine.orderbook.parent_order_ids["p1"]
    # current_order_replacement must equal exactly the number of
    # registered children (2), NOT 4 (which would be pre-claim 2 +
    # register 2 if the netting were missing).
    assert parent["current_order_replacement"] == 2
    # No pending claims left.
    assert engine._pending_replacement_claims.get("p1", 0) == 0
    # Cap is now full.
    assert engine.claim_replacement_slots("p1", 1) == 0


@pytest.mark.regression
def test_concurrent_claim_replacement_slots_never_exceeds_cap():
    """N threads racing to claim slots must collectively grant at
    most ``max_order_replacement`` slots â€” never one per thread.
    Pre-fix: every thread saw ``current=0`` snapshot and passed the
    can_create check, breaching the cap."""
    engine = build_order_engine_test_double()
    _setup_parent(engine, "p1", max_repl=1)

    n_threads = 16
    barrier = threading.Barrier(n_threads)
    granted = [0] * n_threads

    def worker(i):
        barrier.wait()
        granted[i] = engine.claim_replacement_slots("p1", 1)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    total = sum(granted)
    assert total == 1, (
        f"Concurrent claim_replacement_slots over-granted: {total} "
        f"slots awarded with max_order_replacement=1. Per-thread "
        f"grants: {granted}. This is the 2026-04-29 cap breach "
        f"regressing."
    )


# ---------------------------------------------------------------------------
# Post-fill profit-taking follow-up must BYPASS the replacement cap
# ---------------------------------------------------------------------------


@pytest.mark.regression
def test_post_fill_follow_up_bypasses_replacement_cap_in_source():
    """2026-05-04 incident: parent ``514563cc-607b-446f-b92f-c3714594fc44``
    was configured with ``max_order_replacement = 1``. Pre-fill stealth
    re-anchor cycles consumed the slot. When the placement finally filled
    9/9, the post-fill profit-taking SELL was blocked by
    ``follow_up_max_replacements_reached``, leaving 9 contracts un-hedged.

    Same root cause as the 2026-04-30 partial-fill incident: a single
    counter conflated *re-anchor* (new exposure) with *closing-leg*
    (completion) placements. Per
    /memories/budget-vs-completion-cap.md the closing leg must not be
    gated by the cap.

    Static-source guard (per /memories/duplicated-rule-pattern.md):
    pin the contract that ``handle_filled_order``'s post-fill stealth
    follow-up registration uses ``bypass_replacement_cap=True``. A
    runtime test here would require mocking the entire
    ``handle_filled_order`` call graph (profit validator, stealth
    manager, market cache, ws-derived progress tracker) which is
    brittle. The source guard is unambiguous.
    """
    import inspect

    from core import order_engine

    src = inspect.getsource(order_engine.OrderEngine.handle_filled_order)

    # The post-fill stealth follow-up registration is the only
    # ``register_child_order`` call inside ``handle_filled_order``.
    # It must pass ``bypass_replacement_cap=True``.
    assert "register_child_order(" in src, (
        "handle_filled_order no longer calls register_child_order; "
        "this guard needs to be re-pointed at the new call site."
    )
    assert "bypass_replacement_cap=True" in src, (
        "handle_filled_order's post-fill follow-up registration is "
        "no longer passing bypass_replacement_cap=True. The 2026-05-04 "
        "stranded-exposure regression is back: pre-fill anchor reprices "
        "can starve the cap and block the closing-leg follow-up. See "
        "/memories/budget-vs-completion-cap.md."
    )

    # And the gate itself must be advisory, not a hard return:
    # the old ``follow_up_max_replacements_reached`` log + return
    # branch must be gone.
    assert "follow_up_max_replacements_reached" not in src, (
        "handle_filled_order still hard-blocks on "
        "follow_up_max_replacements_reached. The post-fill closing leg "
        "must proceed regardless of the cap. See incident 2026-05-04."
    )
    assert "follow_up_replacement_cap_bypassed_post_fill" in src, (
        "handle_filled_order is not emitting the bypass audit event "
        "(follow_up_replacement_cap_bypassed_post_fill). Without it, "
        "operators lose visibility into when the cap would have "
        "blocked the closing leg."
    )
