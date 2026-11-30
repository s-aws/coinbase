"""Regression contract for retired unsupported operator tools."""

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

RETIRED_STAGE_2_TOOL_PATHS = (
    "genai_tools/__exchange_order_forensic_audit__.py",
    "genai_tools/_fees_last_24h.py",
    "genai_tools/_fees_last_30d.py",
    "genai_tools/_probe_all_dbs_schema.py",
    "genai_tools/_probe_schema.py",
    "genai_tools/_schema_dump.py",
    "genai_tools/_volume_notional.py",
    "genai_tools/analyze_placement_success.py",
    "genai_tools/analyze_revealed_orders.py",
    "genai_tools/audit_target_movement.py",
    "genai_tools/calculate_usdc_min_buy_sum.py",
    "genai_tools/check_actual_placements.py",
    "genai_tools/check_all_stealth.py",
    "genai_tools/check_db.py",
    "genai_tools/check_parent_orders.py",
    "genai_tools/check_stealth_db.py",
    "genai_tools/debug_futures_command_suite_serialization.py",
    "genai_tools/inspect_conditions.py",
    "genai_tools/inspect_db_snapshot.py",
    "genai_tools/inspect_lifecycle.py",
    "genai_tools/inspect_reveal_condition.py",
    "genai_tools/inspect_reveal_history_schema.py",
    "genai_tools/inspect_stealth_audit.py",
    "genai_tools/inspect_stealth_statuses.py",
    "genai_tools/profile_repricing_loop.py",
    "genai_tools/test_fee_calculation_fix.py",
    "genai_tools/test_order_placement_hooks.py",
    "genai_tools/test_websocket_hooks.py",
    "genai_tools/tmp_db_inspect_storyboard.py",
    "genai_tools/verify_enum_replacements.py",
    "genai_tools/verify_stealth_order_moves.py",
    "genai_tools/websocket_hook_examples.py",
)


def _assert_paths_remain_retired(paths: tuple[str, ...], expected_count: int) -> None:
    assert len(paths) == expected_count
    assert len(set(paths)) == expected_count

    restored = [
        relative_path
        for relative_path in paths
        if (PROJECT_ROOT / relative_path).exists()
    ]

    assert restored == []


def test_stage_1_high_risk_operator_tools_remain_retired() -> None:
    _assert_paths_remain_retired(RETIRED_STAGE_1_TOOL_PATHS, expected_count=32)


def test_stage_2_unsupported_operator_tools_remain_retired() -> None:
    assert set(RETIRED_STAGE_1_TOOL_PATHS).isdisjoint(RETIRED_STAGE_2_TOOL_PATHS)
    _assert_paths_remain_retired(RETIRED_STAGE_2_TOOL_PATHS, expected_count=32)
