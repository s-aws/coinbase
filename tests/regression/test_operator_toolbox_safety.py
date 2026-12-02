"""Regression contracts for the reviewed operator-toolbox boundary."""

import ast
import hashlib
import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator


pytestmark = pytest.mark.regression

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TOOL_DIRECTORY = PROJECT_ROOT / "genai_tools"
CAPABILITY_MANIFEST_PATH = TOOL_DIRECTORY / "tool_capabilities.json"
CAPABILITY_SCHEMA_PATH = TOOL_DIRECTORY / "tool_capabilities.schema.json"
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

RETIRED_STAGE_3B_PATHS = (
    "genai_tools/generate_order_ladder.py",
    "genai_tools/measure_cross_venue_lead_lag.py",
    "genai_tools/probe_ticker_channel.py",
    "tests/unit/test_generate_order_ladder_random.py",
    "ui_order_span/BIP-20DEC30-CDE-buy-input.json",
    "ui_order_span/BIP-20DEC30-CDE-sell-input.json",
    "ui_order_span/BIT-29MAY26-CDE-buy-input.json",
    "ui_order_span/BIT-29MAY26-CDE-sell-input.json",
    "ui_order_span/output.json",
)

RETIRED_STAGE_3C_PATHS = (
    "genai_tools/__order_lineage_timeline_audit__.py",
    "genai_tools/inspect_order_id_correlation.py",
    "genai_tools/inspect_reveal_timing_correlation.py",
    "genai_tools/inspect_stealth_reveal_order.py",
)

EXPECTED_CAPABILITY_PATHS = {
    "coinbase_authenticated_rest_read": {
        "genai_tools/backfill_candles.py",
        "genai_tools/check_live_fee_tier.py",
        "genai_tools/lookup_order_fees.py",
    },
    "postgres_ddl": {
        "genai_tools/backfill_candles.py",
    },
    "postgres_read": {
        "genai_tools/audit_order_lifecycle.py",
    },
    "postgres_write": {
        "genai_tools/backfill_candles.py",
    },
}

EXPECTED_DEBT_PATHS = {}

ORDER_MUTATION_TOKENS = {
    "buy",
    "cancel",
    "create",
    "edit",
    "place",
    "replace",
    "sell",
    "submit",
}
SQL_MUTATION_PATTERN = re.compile(
    r"^\s*(?:ALTER|CREATE|DELETE|DROP|GRANT|INSERT|REVOKE|TRUNCATE|UPDATE)\b",
    re.IGNORECASE,
)
OUTPUT_CALL_NAMES = {
    "critical",
    "debug",
    "error",
    "exception",
    "info",
    "print",
    "warning",
}
SECRET_IDENTIFIERS = {
    "api_key",
    "api_secret",
    "private_key",
    "secret",
}


def _assert_paths_remain_retired(paths: tuple[str, ...], expected_count: int) -> None:
    assert len(paths) == expected_count
    assert len(set(paths)) == expected_count

    restored = [
        relative_path
        for relative_path in paths
        if (PROJECT_ROOT / relative_path).exists()
    ]

    assert restored == []


def _load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _manifest_tools() -> list[dict]:
    return _load_json(CAPABILITY_MANIFEST_PATH)["tools"]


def _manifest_paths_by_value(field: str) -> dict[str, set[str]]:
    paths_by_value: dict[str, set[str]] = {}
    for record in _manifest_tools():
        for value in record[field]:
            paths_by_value.setdefault(value, set()).add(record["path"])
    return paths_by_value


def _tool_source(relative_path: str) -> str:
    return (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")


def _tool_tree(relative_path: str) -> ast.Module:
    return ast.parse(_tool_source(relative_path), filename=relative_path)


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = _dotted_name(node.value)
        return f"{owner}.{node.attr}" if owner else node.attr
    return None


def _call_name(node: ast.Call) -> str:
    return _dotted_name(node.func) or ""


def _module_scope_calls(tree: ast.Module) -> list[ast.Call]:
    calls: list[ast.Call] = []

    def visit(node: ast.AST) -> None:
        if isinstance(
            node,
            (ast.AsyncFunctionDef, ast.ClassDef, ast.FunctionDef, ast.Lambda),
        ):
            return
        if isinstance(node, ast.Call):
            calls.append(node)
        for child in ast.iter_child_nodes(node):
            visit(child)

    for statement in tree.body:
        visit(statement)
    return calls


def _has_main_guard(tree: ast.Module) -> bool:
    for node in tree.body:
        if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
            continue
        comparison = node.test
        if (
            isinstance(comparison.left, ast.Name)
            and comparison.left.id == "__name__"
            and len(comparison.ops) == 1
            and isinstance(comparison.ops[0], ast.Eq)
            and len(comparison.comparators) == 1
            and isinstance(comparison.comparators[0], ast.Constant)
            and comparison.comparators[0].value == "__main__"
        ):
            return True
    return False


def _literal_strings(node: ast.AST) -> list[str]:
    return [
        child.value
        for child in ast.walk(node)
        if isinstance(child, ast.Constant) and isinstance(child.value, str)
    ]


def _contains_secret_identifier(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id.lower() in SECRET_IDENTIFIERS:
            return True
        if (
            isinstance(child, ast.Attribute)
            and child.attr.lower() in SECRET_IDENTIFIERS
        ):
            return True
    return False


def test_stage_1_high_risk_operator_tools_remain_retired() -> None:
    _assert_paths_remain_retired(RETIRED_STAGE_1_TOOL_PATHS, expected_count=32)


def test_stage_2_unsupported_operator_tools_remain_retired() -> None:
    assert set(RETIRED_STAGE_1_TOOL_PATHS).isdisjoint(RETIRED_STAGE_2_TOOL_PATHS)
    _assert_paths_remain_retired(RETIRED_STAGE_2_TOOL_PATHS, expected_count=32)


def test_stage_3b_retired_tools_and_artifacts_remain_absent() -> None:
    earlier_retired = set(RETIRED_STAGE_1_TOOL_PATHS) | set(
        RETIRED_STAGE_2_TOOL_PATHS
    )
    assert earlier_retired.isdisjoint(RETIRED_STAGE_3B_PATHS)
    _assert_paths_remain_retired(RETIRED_STAGE_3B_PATHS, expected_count=9)


def test_stage_3c_superseded_database_probes_remain_absent() -> None:
    earlier_retired = (
        set(RETIRED_STAGE_1_TOOL_PATHS)
        | set(RETIRED_STAGE_2_TOOL_PATHS)
        | set(RETIRED_STAGE_3B_PATHS)
    )
    assert earlier_retired.isdisjoint(RETIRED_STAGE_3C_PATHS)
    _assert_paths_remain_retired(RETIRED_STAGE_3C_PATHS, expected_count=4)


def test_stage_3_capability_manifest_is_valid_and_exact() -> None:
    schema = _load_json(CAPABILITY_SCHEMA_PATH)
    manifest = _load_json(CAPABILITY_MANIFEST_PATH)

    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(manifest)

    records = manifest["tools"]
    manifest_paths = [record["path"] for record in records]
    tracked_python_paths = sorted(
        path.relative_to(PROJECT_ROOT).as_posix()
        for path in TOOL_DIRECTORY.glob("*.py")
    )

    assert manifest_paths == sorted(manifest_paths)
    assert len(manifest_paths) == len(set(manifest_paths)) == 4
    assert manifest_paths == tracked_python_paths
    assert manifest["contract"]["limitations"] == sorted(
        manifest["contract"]["limitations"]
    )

    for record in records:
        assert record["capabilities"] == sorted(record["capabilities"])
        assert record["observable_debt"] == sorted(record["observable_debt"])
        assert record["supported_callers"] == sorted(record["supported_callers"])


def test_stage_3f_capability_contract_is_final_and_debt_free() -> None:
    schema = _load_json(CAPABILITY_SCHEMA_PATH)
    manifest = _load_json(CAPABILITY_MANIFEST_PATH)

    assert schema["$id"].endswith("genai-tool-capabilities-v2.json")
    assert manifest["schema_version"] == 2
    assert manifest["contract"] == {
        "analysis_scope": "static_source_governance",
        "execution_authority": "not_granted",
        "runtime_enforcement": "pre_side_effect_scope_disclosure_only",
        "pre_side_effect_scope_disclosure": "enforced",
        "limitations": [
            "credential_isolation",
            "dynamic_dispatch",
            "reflection",
            "runtime_target_identity",
            "transitive_side_effects",
        ],
    }

    serialized_schema = json.dumps(schema, sort_keys=True)
    assert "stage_3_candidate" not in serialized_schema
    assert "not_enforced" not in serialized_schema
    assert "implicit_database_client" not in serialized_schema
    assert "sys_path_mutation" not in serialized_schema

    for record in manifest["tools"]:
        assert record["review_state"] == "reviewed_retained"
        assert record["pre_side_effect_scope_disclosure"] == "enforced"
        assert record["execution_authority"] == "not_granted"
        assert record["observable_debt"] == []


def test_stage_3_tool_sources_match_reviewed_manifest_and_have_main_guards() -> None:
    for record in _manifest_tools():
        tool_path = PROJECT_ROOT / record["path"]
        source_digest = hashlib.sha256(tool_path.read_bytes()).hexdigest()

        assert source_digest == record["source_sha256"]
        assert _has_main_guard(_tool_tree(record["path"]))


def test_stage_3c_lifecycle_audit_has_hardened_static_contract() -> None:
    audit_path = "genai_tools/audit_order_lifecycle.py"
    audit_record = next(
        record for record in _manifest_tools() if record["path"] == audit_path
    )
    source = _tool_source(audit_path)
    module_call_names = {
        _call_name(call) for call in _module_scope_calls(_tool_tree(audit_path))
    }

    assert audit_record["target_scope"] == "database_order_lifecycle"
    assert audit_record["pre_side_effect_scope_disclosure"] == "enforced"
    assert audit_record["execution_authority"] == "not_granted"
    assert audit_record["capabilities"] == ["postgres_read"]
    assert audit_record["observable_debt"] == []
    assert audit_record["supported_callers"] == []
    assert "PostgresDB" not in module_call_names
    assert "sys.path.insert" not in module_call_names
    assert "SELECT *" not in source
    assert "WITH RECURSIVE" not in source
    assert "raw_payload_json" not in source
    assert "context_json" not in source
    assert "decision_context" not in source
    assert (
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY" in source
    )


def test_stage_3d_fee_diagnostics_have_hardened_static_contract() -> None:
    records = {
        record["path"]: record
        for record in _manifest_tools()
        if record["path"]
        in {
            "genai_tools/check_live_fee_tier.py",
            "genai_tools/lookup_order_fees.py",
        }
    }
    assert set(records) == {
        "genai_tools/check_live_fee_tier.py",
        "genai_tools/lookup_order_fees.py",
    }

    for path, record in records.items():
        module_call_names = {
            _call_name(call) for call in _module_scope_calls(_tool_tree(path))
        }
        assert record["pre_side_effect_scope_disclosure"] == "enforced"
        assert record["execution_authority"] == "not_granted"
        assert record["capabilities"] == ["coinbase_authenticated_rest_read"]
        assert record["observable_debt"] == []
        assert record["supported_callers"] == []
        assert "load_runtime_settings" not in module_call_names
        assert "build_rest_client" not in module_call_names
        assert "sys.path.insert" not in module_call_names

    schedule_source = _tool_source("genai_tools/check_live_fee_tier.py")
    schedule_calls = {
        _call_name(node)
        for node in ast.walk(_tool_tree("genai_tools/check_live_fee_tier.py"))
        if isinstance(node, ast.Call)
    }
    assert '"--spot-product-id"' in schedule_source
    assert '"--future-product-id"' in schedule_source
    assert "manager.refresh_now" in schedule_calls
    assert "manager.start" not in schedule_calls
    assert "manager.start_periodic_refresh" not in schedule_calls

    order_source = _tool_source("genai_tools/lookup_order_fees.py")
    assert '"--exchange-order-id"' in order_source
    assert '"--expected-product-id"' in order_source
    assert '"--expected-client-order-id"' in order_source
    assert "._client" not in order_source
    assert "float(" not in order_source
    assert "_FILL_PAGE_SIZE = 100" in order_source
    assert "_FILL_PAGE_CEILING = 1_000" in order_source


def test_stage_3e_candle_backfill_has_hardened_static_contract() -> None:
    backfill_path = "genai_tools/backfill_candles.py"
    backfill_record = next(
        record for record in _manifest_tools() if record["path"] == backfill_path
    )
    source = _tool_source(backfill_path)
    tree = _tool_tree(backfill_path)
    module_call_names = {
        _call_name(call) for call in _module_scope_calls(tree)
    }
    all_call_names = {
        _call_name(call) for call in ast.walk(tree) if isinstance(call, ast.Call)
    }

    assert backfill_record["target_scope"] == (
        "configured_or_explicit_product_candles"
    )
    assert backfill_record["pre_side_effect_scope_disclosure"] == "enforced"
    assert backfill_record["execution_authority"] == "not_granted"
    assert backfill_record["capabilities"] == [
        "coinbase_authenticated_rest_read",
        "postgres_ddl",
        "postgres_write",
    ]
    assert backfill_record["observable_debt"] == []
    assert backfill_record["supported_callers"] == [
        "__dangerous_delete_all_tables__.py"
    ]
    assert "load_runtime_settings" not in module_call_names
    assert "build_rest_client" not in module_call_names
    assert "PostgresDB" not in module_call_names
    assert "MarketCandleStore" not in module_call_names
    assert "sys.path.insert" not in module_call_names
    assert "rest_client.get_candles" in all_call_names
    assert "candle_store.ensure_storage" in all_call_names
    assert "candle_store.upsert_candles" in all_call_names
    assert "_REQUEST_CEILING = 1_000" in source
    assert 'nargs="+"' in source
    assert "database.order" not in source


def test_stage_3_observable_capability_and_debt_baseline_is_frozen() -> None:
    assert _manifest_paths_by_value("capabilities") == EXPECTED_CAPABILITY_PATHS
    assert _manifest_paths_by_value("observable_debt") == EXPECTED_DEBT_PATHS

    module_path_mutators = set()
    import_time_settings = set()
    import_time_clients = set()
    for record in _manifest_tools():
        path = record["path"]
        module_call_names = {
            _call_name(call) for call in _module_scope_calls(_tool_tree(path))
        }
        if "sys.path.insert" in module_call_names:
            module_path_mutators.add(path)
        if "load_runtime_settings" in module_call_names:
            import_time_settings.add(path)
        if "build_rest_client" in module_call_names:
            import_time_clients.add(path)

    assert module_path_mutators == EXPECTED_DEBT_PATHS.get(
        "sys_path_mutation",
        set(),
    )
    assert import_time_settings == EXPECTED_DEBT_PATHS.get(
        "import_time_runtime_settings",
        set(),
    )
    assert import_time_clients == EXPECTED_DEBT_PATHS.get(
        "import_time_authenticated_client",
        set(),
    )


def test_stage_3_only_backfill_declares_database_mutation_and_reset_calls_it() -> None:
    manifest_tools = _manifest_tools()
    database_writers = {
        record["path"]
        for record in manifest_tools
        if {"postgres_ddl", "postgres_write"} & set(record["capabilities"])
    }
    backfill_path = "genai_tools/backfill_candles.py"

    assert database_writers == {backfill_path}
    backfill_record = next(
        record for record in manifest_tools if record["path"] == backfill_path
    )
    assert backfill_record["supported_callers"] == [
        "__dangerous_delete_all_tables__.py"
    ]

    reset_tree = ast.parse(
        (PROJECT_ROOT / "__dangerous_delete_all_tables__.py").read_text(
            encoding="utf-8"
        )
    )
    reset_call_names = {
        _call_name(node)
        for node in ast.walk(reset_tree)
        if isinstance(node, ast.Call)
    }
    assert "backfill_candles.main" in reset_call_names


def test_stage_3_tools_have_no_known_order_or_literal_database_mutation() -> None:
    direct_sql_mutators: set[str] = set()
    indirect_database_mutators: set[str] = set()
    order_mutators: dict[str, set[str]] = {}

    for record in _manifest_tools():
        path = record["path"]
        for node in ast.walk(_tool_tree(path)):
            if not isinstance(node, ast.Call):
                continue
            call_name = _call_name(node)
            terminal_name = call_name.rsplit(".", 1)[-1].lower()

            if terminal_name == "upsert_candles":
                indirect_database_mutators.add(path)

            if terminal_name in {"execute", "executemany"}:
                if any(
                    SQL_MUTATION_PATTERN.match(literal)
                    for literal in _literal_strings(node)
                ):
                    direct_sql_mutators.add(path)

            if (
                "order" in terminal_name
                and any(token in terminal_name for token in ORDER_MUTATION_TOKENS)
            ):
                order_mutators.setdefault(path, set()).add(terminal_name)

    assert direct_sql_mutators == set()
    assert indirect_database_mutators == {"genai_tools/backfill_candles.py"}
    assert order_mutators == {}


def test_stage_3_tools_do_not_directly_emit_credential_identifiers() -> None:
    offenders: dict[str, set[str]] = {}
    for record in _manifest_tools():
        path = record["path"]
        for node in ast.walk(_tool_tree(path)):
            if not isinstance(node, ast.Call):
                continue
            terminal_name = _call_name(node).rsplit(".", 1)[-1].lower()
            if terminal_name not in OUTPUT_CALL_NAMES:
                continue
            if any(
                _contains_secret_identifier(argument)
                for argument in (
                    *node.args,
                    *(keyword.value for keyword in node.keywords),
                )
            ):
                offenders.setdefault(path, set()).add(terminal_name)

    assert offenders == {}
