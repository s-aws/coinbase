# Test Coverage Navigation

Reconciled on 2026-12-02. This is a source inventory, not a measured coverage
report. The repository does not publish a current coverage percentage here.
Run policy and environment are in [README.md](README.md); exact file counts
and module summaries are in [TEST_FILES_INDEX.md](TEST_FILES_INDEX.md).

| Domain | Representative checked-in tests |
| --- | --- |
| Runtime readiness/admission/drain | `regression/test_runtime_controller.py`, `regression/test_main_startup_gate.py`, `regression/test_dashboard_startup_admission.py` |
| Private stream sequencing/bootstrap/FIFO | `regression/test_user_channel_patch_dispatch.py`, `e2e/test_user_message_order_flow.py` |
| WebSocket factory/retry/cleanup boundary | `unit/test_coinbase_websocket_factory.py`, `regression/test_main_startup_gate.py`, `regression/test_user_channel_patch_dispatch.py` |
| Public ticker dedup/continuity | `regression/test_redundant_public_ticker_fanout.py`, `unit/test_order_engine_ticker_ingress.py` |
| Conditions/deadlines/durability | `unit/test_stealth_continuous_hold_semantics.py`, `unit/test_stealth_order_bridge_scheduler_contract.py`, `regression/test_triggered_snapshot_commit.py` |
| Reveal acceptance/pricing | `regression/test_stealth_placement_truth.py`, `regression/test_reveal_pricing_policy_post_only.py` |
| Confirmed rearm and Rehide | `regression/test_anchor_reprice_phantom_parent.py`, `regression/test_anchor_rearm_tombstone_replay.py`, `regression/test_manual_stealth_rehide.py`, `regression/test_dashboard_rehide.py` |
| Operator stop/withdrawal/recovery | `regression/test_operator_cancel_lifecycle.py`, `regression/test_operator_cancel_followups.py`, `regression/test_operator_cancel_deletion_guards.py`, `regression/test_operator_cancel_dashboard.py` |
| Operator JSON-RPC/authentication/build/static-delivery contracts | `regression/test_operator_protocol.py`, `regression/test_operator_access_security.py`, `regression/test_dashboard_startup_admission.py`, `regression/test_operator_static_assets.py`, `regression/test_deployment_automation.py` |
| Operator toolbox Stage 1/2 retired surfaces | `regression/test_operator_toolbox_safety.py` |
| Threshold offsets/composite edits | `regression/test_reveal_condition_price_tracking.py` |
| Flat hierarchy/terminal replay/caps | `regression/test_flat_hierarchy_stealth_placement.py`, `regression/test_replacement_slot_atomic_claim.py`, `regression/test_terminal_follow_up_recovery.py` |
| Provisional observations/exact execution | `regression/test_cross_source_reconciliation.py`, `regression/test_user_channel_patch_dispatch.py`, `regression/test_main_startup_gate.py` |
| Exact fill consumers and accounting | `unit/test_fill_ledger_persistence_adapter.py`, `unit/test_order_event_stream.py`, `test_lot_tracking_integration.py`, `regression/test_hotpoint_engine_integration.py` |
| Durable lifecycle-outbox delivery | `unit/test_stealth_lifecycle_outbox.py`, `unit/test_stealth_lifecycle_delivery.py`, `regression/test_database_schema_bootstrap.py`, `regression/test_operator_protocol.py`, `regression/test_deployment_automation.py`, `regression/test_main_startup_gate.py` |
| Hotpoint persistence/origination/decay | `unit/test_hotpoint_persistence_adapter.py`, `regression/test_hotpoint_placer.py`, `regression/test_hotpoint_engine_integration.py`, `regression/test_hotpoint_decay_sweeper.py`, `regression/test_hotpoint_rate_limiter.py`, `regression/test_cross_source_reconciliation.py` |
| Price/size/fee boundaries | `regression/test_price_normalization.py`, `regression/test_size_validation.py`, `regression/test_two_sided_fee_accounting.py`, `regression/test_filtered_fee_schedules.py` |
| Product classification | `regression/test_product_type_resolution.py`, `unit/test_product_type_profitability_fix.py` |
| Exchange-free performance baselines/reporting | `regression/test_performance_baseline.py`, `regression/test_performance_database_baseline.py`, `regression/test_cancel_burst_resource_bounds.py` |
| Operator UI visibility/composition safety | `../operator_console/tests/strategy-exposure.test.ts`, `../operator_console/tests/strategy-composer.test.ts`, `../operator_console/tests/strategy-composer-view.test.ts`, `../operator_console/tests/view-model.test.ts` |
| Graph freshness/review fingerprints | `unit/test_codex_repo_graph_lifecycle.py`, `unit/test_codex_repo_graph_evidence.py` |

External tests live in `external/test_coinbase_api.py` and are opt-in. They are
not part of the local pass. File presence and static graph call candidates do
not establish complete branch coverage or live exchange correctness.
