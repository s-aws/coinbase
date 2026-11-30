"""Regression contract for retired high-risk operator tools."""

from pathlib import Path

import pytest


pytestmark = pytest.mark.regression

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RETIRED_STAGE_1_TOOL_PATHS = (
    "genai_tools/_inspect_unexpected_fills.py",
    "genai_tools/audit_69e69467.py",
    "genai_tools/audit_parent_514563cc.py",
    "genai_tools/audit_stuck_stealth_orders.py",
    "genai_tools/backfill_orphaned_reveal_placements.py",
    "genai_tools/bump_low_target_movement.py",
    "genai_tools/check_target_movement_db.py",
    "genai_tools/debug_max_order_replacement.py",
    "genai_tools/debug_replacement_counts.py",
    "genai_tools/debug_zero_replacement.py",
    "genai_tools/disable_cursor_lock_conftest.py",
    "genai_tools/execute_usdc_min_quote_buys.py",
    "genai_tools/fix_replacement_counts.py",
    "genai_tools/fix_stealth_root_status.py",
    "genai_tools/inspect_stealth_4b6d.py",
    "genai_tools/scan_id_across_tables.py",
    "genai_tools/sync_test_db.ps1",
    "genai_tools/test_direction_enum_after.py",
    "genai_tools/test_direction_enum_before.py",
    "genai_tools/test_enum_opportunities_after.py",
    "genai_tools/test_enum_opportunities_before.py",
    "genai_tools/test_event_stream_hook_integration.py",
    "genai_tools/test_max_order_replacement_fix.py",
    "genai_tools/test_replacement_fix.py",
    "genai_tools/test_reveal_event_upsert_fix.py",
    "genai_tools/test_schema_migration_fix.py",
    "genai_tools/test_stealth_event_stream_hooks.py",
    "genai_tools/test_stealth_follow_up.py",
    "genai_tools/test_stealth_target_movement.py",
    "genai_tools/update_stealth_parent_child.py",
    "genai_tools/verify_db_values.py",
    "genai_tools/verify_schema_migration.py",
)


def test_stage_1_high_risk_operator_tools_remain_retired() -> None:
    assert len(RETIRED_STAGE_1_TOOL_PATHS) == 32
    assert len(set(RETIRED_STAGE_1_TOOL_PATHS)) == 32

    restored = [
        relative_path
        for relative_path in RETIRED_STAGE_1_TOOL_PATHS
        if (PROJECT_ROOT / relative_path).exists()
    ]

    assert restored == []
