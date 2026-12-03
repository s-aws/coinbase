# Test Files Index

Generated from the current checkout on 2026-12-03. Module summaries
describe test intent, not measured coverage. Case counts vary with parametrization.
Run the complete gate from [README.md](README.md); focused selections require
an explicit user request.

## tests/ root (2 files)

| File | Defined test functions | Module intent |
| --- | ---: | --- |
| [test_exceptions.py](test_exceptions.py) | 33 | Comprehensive tests for custom exception system. |
| [test_lot_tracking_integration.py](test_lot_tracking_integration.py) | 5 | Integration tests for exact-ledger lot-based profit-aware execution. |

## tests/unit (46 files)

| File | Defined test functions | Module intent |
| --- | ---: | --- |
| [test_audit_order_lifecycle.py](unit/test_audit_order_lifecycle.py) | 13 | Explicit-target, read-only lifecycle audit tool contracts. |
| [test_codex_repo_graph_evidence.py](unit/test_codex_repo_graph_evidence.py) | 15 | See test names in source. |
| [test_codex_repo_graph_lifecycle.py](unit/test_codex_repo_graph_lifecycle.py) | 3 | See test names in source. |
| [test_coinbase_api.py](unit/test_coinbase_api.py) | 16 | Unit tests for Coinbase API integration. |
| [test_coinbase_websocket_factory.py](unit/test_coinbase_websocket_factory.py) | 5 | Fresh Coinbase WebSocket clients, role retry policy, close translation, and no-I/O composition. |
| [test_condition_evaluators.py](unit/test_condition_evaluators.py) | 22 | Unit tests for condition evaluators. |
| [test_cross_venue_aggregator.py](unit/test_cross_venue_aggregator.py) | 14 | Unit tests for market_intel.cross_venue_aggregator. |
| [test_cancelled_order_move_persistence.py](unit/test_cancelled_order_move_persistence.py) | 4 | Contract tests for cancelled-parent move persistence composition. |
| [test_database.py](unit/test_database.py) | 18 | Unit tests for database operations and repositories. |
| [test_fee_regime_adaptation.py](unit/test_fee_regime_adaptation.py) | 7 | Unit tests for adaptive fee and target-movement regime integration. |
| [test_fee_diagnostic_tools.py](unit/test_fee_diagnostic_tools.py) | 10 | Authenticated read-only fee diagnostic contracts. |
| [test_fill_ledger_persistence_adapter.py](unit/test_fill_ledger_persistence_adapter.py) | 4 | Contracts for authoritative fill-ledger reads on the concrete persistence adapter. |
| [test_filled_followup_dedup.py](unit/test_filled_followup_dedup.py) | 1 | Unit test proving duplicate FILLED events do not create duplicate follow-up orders. |
| [test_formatter.py](unit/test_formatter.py) | 5 | Shared finite numeric and coherent bid/ask formatting contracts. |
| [test_hotpoint_persistence_adapter.py](unit/test_hotpoint_persistence_adapter.py) | 6 | Strict typed Hotpoint history/decay mapping and atomic-finalization delegation. |
| [test_market_continuity.py](unit/test_market_continuity.py) | 8 | Typed exact-versus-unknown continuity evidence and aggregate public-feed union-liveness contracts. |
| [test_models.py](unit/test_models.py) | 19 | Unit tests for data models and state management. |
| [test_order_calculator.py](unit/test_order_calculator.py) | 19 | Unit tests for OrderCalculator business logic. |
| [test_order_engine_ticker_ingress.py](unit/test_order_engine_ticker_ingress.py) | 9 | Focused contracts for the public component's bounded ticker-ingress lane. |
| [test_order_event_stream.py](unit/test_order_event_stream.py) | 7 | Focused tests for exact-fill, placement, and status event-stream auditing. |
| [test_order_event_stream_persistence_adapter.py](unit/test_order_event_stream_persistence_adapter.py) | 3 | Contracts for event-stream operations on the execution persistence adapter. |
| [test_order_helpers.py](unit/test_order_helpers.py) | 21 | Test the resolve_order_size and resolve_order_side helper functions. |
| [test_order_id_and_followup_rules.py](unit/test_order_id_and_followup_rules.py) | 3 | Unit tests for order ID contracts and stealth follow-up invariants. |
| [test_stealth_lifecycle_delivery.py](unit/test_stealth_lifecycle_delivery.py) | 4 | Owned-worker delivery, quarantine isolation, startup probe, and exact-requeue contracts. |
| [test_stealth_lifecycle_outbox.py](unit/test_stealth_lifecycle_outbox.py) | 8 | Versioned immutable transition-envelope, complete event-time context, delivery-record, and cursor-owned outbox contracts. |
| [test_order_moves.py](unit/test_order_moves.py) | 25 | Tests for the order move mechanism. |
| [test_orderbook_v2.py](unit/test_orderbook_v2.py) | 56 | Unit tests for the v2 :mod:core.orderbook module. |
| [test_parent_order_race_condition.py](unit/test_parent_order_race_condition.py) | 3 | Test for duplicate parent order insertion race condition fix. |
| [test_placement_response.py](unit/test_placement_response.py) | 14 | Unit tests for the pure exchange-placement response classifier. |
| [test_product_type_profitability_fix.py](unit/test_product_type_profitability_fix.py) | 8 | Regression tests for product-type-aware profitability validation (Option A). |
| [test_profit_validator.py](unit/test_profit_validator.py) | 5 | Unit tests for ProfitValidator shared target-to-price helpers. |
| [test_public_event_correlator.py](unit/test_public_event_correlator.py) | 8 | Bounded connection-aware occurrence correlation for redundant public feeds. |
| [test_public_feed_health.py](unit/test_public_feed_health.py) | 5 | Bounded passive public-replica generation, sequence, heartbeat, and staleness observations. |
| [test_span_parent_order_persistence_adapter.py](unit/test_span_parent_order_persistence_adapter.py) | 5 | Contracts for deterministic span parent-row persistence access. |
| [test_stealth_condition_deadline_helpers.py](unit/test_stealth_condition_deadline_helpers.py) | 17 | Deterministic tests for production stealth-condition schedule helpers. |
| [test_stealth_creation_policy.py](unit/test_stealth_creation_policy.py) | 7 | Creation-time strategy, condition, price-policy, and persistence normalization contracts. |
| [test_stealth_condition_transition_persistence.py](unit/test_stealth_condition_transition_persistence.py) | 3 | Fail-closed persistence contracts for stealth condition transitions. |
| [test_stealth_continuous_hold_semantics.py](unit/test_stealth_continuous_hold_semantics.py) | 18 | Behavioral contracts for continuous price/spread reveal holds. |
| [test_stealth_event_deadline_scheduler.py](unit/test_stealth_event_deadline_scheduler.py) | 21 | Focused tests for the manager/DB/REST-independent scheduler primitive. |
| [test_stealth_hydration_completion.py](unit/test_stealth_hydration_completion.py) | 3 | Startup must distinguish an empty stealth table from failed hydration. |
| [test_stealth_order_bridge_scheduler_contract.py](unit/test_stealth_order_bridge_scheduler_contract.py) | 79 | Focused contract tests for the event-driven stealth-order bridge. |
| [test_stealth_order_load_all_statuses.py](unit/test_stealth_order_load_all_statuses.py) | 4 | Test for verifying EXECUTED orders are loaded after engine restart. |
| [test_stealth_order_manager.py](unit/test_stealth_order_manager.py) | 25 | Unit tests for StealthOrderManager. |
| [test_stealth_order_persistence_adapter.py](unit/test_stealth_order_persistence_adapter.py) | 5 | Contracts for the stealth manager's typed persistence capabilities. |
| [test_stealth_reveal_strategy.py](unit/test_stealth_reveal_strategy.py) | 20 | Unit tests for the RevealStrategy interface and concrete strategies. |
| [test_stealth_target_movement_fix.py](unit/test_stealth_target_movement_fix.py) | 3 | Test to verify that stealth orders preserve their target_movement when revealed and filled. |

## tests/integration (7 files)

| File | Defined test functions | Module intent |
| --- | ---: | --- |
| [test_adaptive_follow_up_spacing_integration.py](integration/test_adaptive_follow_up_spacing_integration.py) | 1 | Integration test for adaptive follow-up spacing through OrderEngine flow. |
| [test_anchor_repricing_integration.py](integration/test_anchor_repricing_integration.py) | 12 | Integration tests for ticker-driven anchor repricing. |
| [test_anchor_repricing_phase2.py](integration/test_anchor_repricing_phase2.py) | 12 | Phase 2: Adaptive repricing with extended guardrails. |
| [test_bridges.py](integration/test_bridges.py) | 15 | Integration tests for bridge components and orchestration. |
| [test_order_engine_id_workflow.py](integration/test_order_engine_id_workflow.py) | 5 | Integration tests for OrderEngine ID handling and parent-child workflow. |
| [test_order_processing.py](integration/test_order_processing.py) | 13 | Integration tests for complete order processing workflows. |
| [test_stealth_order_workflow.py](integration/test_stealth_order_workflow.py) | 6 | Integration tests for stealth order workflows. |

## tests/regression (90 files)

| File | Defined test functions | Module intent |
| --- | ---: | --- |
| [test_anchor_rearm_tombstone_replay.py](regression/test_anchor_rearm_tombstone_replay.py) | 3 | Regression coverage for stale rows after authenticated anchor rearming. |
| [test_anchor_reprice_phantom_parent.py](regression/test_anchor_reprice_phantom_parent.py) | 23 | Regression coverage for revealed anchor repricing. |
| [test_cancel_burst_resource_bounds.py](regression/test_cancel_burst_resource_bounds.py) | 14 | Cancellation bursts and reconnect/restart recovery retain bounded dashboard and engine runtime state. |
| [test_cancel_followup_stealth_id_passthrough.py](regression/test_cancel_followup_stealth_id_passthrough.py) | 8 | Regression: 2026-05-04 phantom-child / stranded-exposure incident plus exact cancellation evidence. |
| [test_candle_backfill.py](regression/test_candle_backfill.py) | 20 | Bounded authenticated candle planning, pre-side-effect scope disclosure, exact-decimal persistence, sanitized failures, target-bound DDL, and best-effort reset containment. |
| [test_configuration_cloudflare_fallback.py](regression/test_configuration_cloudflare_fallback.py) | 3 | Regression coverage for transient malformed Coinbase gateway responses. |
| [test_core_functionality.py](regression/test_core_functionality.py) | 10 | Regression tests - Critical path tests that must always pass before deployment. |
| [test_create_limit_order_span_smoke.py](regression/test_create_limit_order_span_smoke.py) | 13 | Compatibility-adapter routing, admission rejection, and legacy response coverage. |
| [test_cross_source_reconciliation.py](regression/test_cross_source_reconciliation.py) | 16 | Authoritative REST execution convergence, exact-fill persistence, atomic Hotpoint acceptance, retry, quarantine, and drift-routing contracts. |
| [test_dashboard_move_revealed_handler.py](regression/test_dashboard_move_revealed_handler.py) | 6 | Regression tests for the move_revealed_stealth_order dashboard |
| [test_dashboard_rehide.py](regression/test_dashboard_rehide.py) | 6 | Manual Rehide uses the bridge and reports intent, never inferred exchange truth. |
| [test_dashboard_startup_admission.py](regression/test_dashboard_startup_admission.py) | 8 | Dashboard admission remains fail-closed through runtime startup. |
| [test_database_schema_bootstrap.py](regression/test_database_schema_bootstrap.py) | 19 | Complete schema provisioning, atomic lifecycle transactions/projection, and guarded fresh-runtime deployment validation. |
| [test_db_cursor_thread_safety.py](regression/test_db_cursor_thread_safety.py) | 2 | Regression: PostgresDB.get_cursor() must serialize cursor access across threads. |
| [test_deployment_automation.py](regression/test_deployment_automation.py) | 22 | Pinned frontend and private operator-access setup/release/deployment composition, exclusions, and stable paused-health contracts. |
| [test_execution_core_contract.py](regression/test_execution_core_contract.py) | 19 | Contract and composition coverage for the transport-neutral execution boundary. |
| [test_exception_kwargs_signature.py](regression/test_exception_kwargs_signature.py) | 11 | Regression: every exception class accepts the kwargs that real call sites use. |
| [test_fee_manager_lifecycle.py](regression/test_fee_manager_lifecycle.py) | 5 | Fee refresh publication remains stop-dominant during engine startup. |
| [test_fee_multiplier_by_product_type.py](regression/test_fee_multiplier_by_product_type.py) | 6 | Regression: fee schedule and cushion must both be product-type aware. |
| [test_filtered_fee_schedules.py](regression/test_filtered_fee_schedules.py) | 8 | Regression contract for filtered, isolated Coinbase fee schedules. |
| [test_flat_hierarchy_stealth_placement.py](regression/test_flat_hierarchy_stealth_placement.py) | 6 | Regression: flat-hierarchy rule must not be violated by stealth placements. |
| [test_follow_up_claim_api.py](regression/test_follow_up_claim_api.py) | 12 | Regression: follow-up claim API must work after the OrderBook v2 cleanup. |
| [test_follow_up_creation_retreat_wiring.py](regression/test_follow_up_creation_retreat_wiring.py) | 6 | Regression: create_follow_up_stealth_order actually applies the |
| [test_follow_up_retreat.py](regression/test_follow_up_retreat.py) | 14 | Regression: RepricingPolicy.compute_follow_up_price (post-fill |
| [test_hotpoint_decay_sweeper.py](regression/test_hotpoint_decay_sweeper.py) | 10 | Exchange-ID cancellation and requested/rejected/indeterminate decay outcomes. |
| [test_hotpoint_detector.py](regression/test_hotpoint_detector.py) | 14 | Tests for business.hotpoint_detector. |
| [test_hotpoint_engine_integration.py](regression/test_hotpoint_engine_integration.py) | 10 | Exact post-commit Hotpoint dispatch, strict startup hydration, and suppression integration. |
| [test_hotpoint_opt_in_plumbing.py](regression/test_hotpoint_opt_in_plumbing.py) | 3 | Regression: enable_hotpoint_replication is plumbed end-to-end. |
| [test_hotpoint_placer.py](regression/test_hotpoint_placer.py) | 15 | Accepted placement atomic-finalization, pause, and slot-safety contracts. |
| [test_hotpoint_rate_limiter.py](regression/test_hotpoint_rate_limiter.py) | 13 | Per-bucket caps, hydration, quarantine, and epoch-clock expiry. |
| [test_product_type_resolution.py](regression/test_product_type_resolution.py) | 5 | Canonical product-type resolution must not depend on month substrings. |
| [test_list_fills_param_mapping.py](regression/test_list_fills_param_mapping.py) | 3 | Regression: 2026-04-30 list_fills parameter-name mismatch. |
| [test_list_orders_param_mapping.py](regression/test_list_orders_param_mapping.py) | 3 | Regression coverage for paginated startup open-order reconciliation. |
| [test_main_startup_gate.py](regression/test_main_startup_gate.py) | 42 | Fail-closed startup ordering for stealth decision, exact-execution, and public-market activation. |
| [test_maker_taker_fee_selection.py](regression/test_maker_taker_fee_selection.py) | 5 | Regression: maker/taker selection is schedule-specific and post-only driven. |
| [test_manual_stealth_rehide.py](regression/test_manual_stealth_rehide.py) | 16 | Manual Rehide reuses authenticated rearm without repricing or duplication. |
| [test_market_metrics_tracker.py](regression/test_market_metrics_tracker.py) | 17 | Instance-owned market buckets, presets, injected replay, and monotonic latest-price regression coverage. |
| [test_market_tick_recorder.py](regression/test_market_tick_recorder.py) | 9 | Bounded telemetry queue, lifecycle, persistence failures, retention, and concrete market SQL adapter coverage. |
| [test_module_boundaries.py](regression/test_module_boundaries.py) | 4 | Source-only module direction, import-cycle, broad capability, and reflection-debt contracts. |
| [test_nonmanager_price_boundaries.py](regression/test_nonmanager_price_boundaries.py) | 4 | Regression coverage for exchange-bound prices outside the stealth manager. |
| [test_operator_cancel_dashboard.py](regression/test_operator_cancel_dashboard.py) | 6 | Operator commands retain cancellation truth until exchange confirmation. |
| [test_operator_cancel_deletion_guards.py](regression/test_operator_cancel_deletion_guards.py) | 2 | Destructive cleanup keeps durable cancellation and parent recovery evidence. |
| [test_operator_cancel_followups.py](regression/test_operator_cancel_followups.py) | 8 | An accepted project cancel stops new automation, not exchange accounting. |
| [test_operator_cancel_lifecycle.py](regression/test_operator_cancel_lifecycle.py) | 15 | Intentional stealth cancellation stops automation without losing venue truth. |
| [test_operator_access_security.py](regression/test_operator_access_security.py) | 8 | Strict loopback binding, Tailscale identity and exact-Origin authentication, per-method authorization, bootstrap enforcement, health isolation, and request-rate bounds. |
| [test_operator_protocol.py](regression/test_operator_protocol.py) | 29 | Complete operator JSON-RPC contracts, producer recovery, response-first bootstrap notification gating and catch-up, correlation, discriminants, formats, and backup versions. |
| [test_operator_static_assets.py](regression/test_operator_static_assets.py) | 4 | Production-build verification, authenticated same-listener delivery, exact WebSocket CSP, local console health, and WebSocket-upgrade preservation. |
| [test_operator_toolbox_safety.py](regression/test_operator_toolbox_safety.py) | 14 | Source-only exact Stage 1/2/3B retired-path absence plus schema-validated retained inventory, full-source digests, hardened Stage 3C-3E behavior, the Stage 3F reviewed-retained/debt-free final contract, sole database writer/reset caller, and known mutation/credential-output signatures. |
| [test_operator_transport_lifecycle.py](regression/test_operator_transport_lifecycle.py) | 5 | Operator transport lifecycle, isolation, bind failure, and in-flight response shutdown contracts. |
| [test_order_id_regression.py](regression/test_order_id_regression.py) | 3 | Regression guards for critical order ID and hierarchy behavior. |
| [test_parent_child_strategy_authority.py](regression/test_parent_child_strategy_authority.py) | 7 | Root-owned strategy definitions remain distinct from child execution ownership. |
| [test_parent_row_before_ws_delta.py](regression/test_parent_row_before_ws_delta.py) | 6 | Regression: order_parent row must exist BEFORE _process_ws_order_delta. |
| [test_performance_baseline.py](regression/test_performance_baseline.py) | 7 | Versioned exchange-free performance reporting, attributable workload correctness, measurement-window isolation, and baseline repetition-floor contracts. |
| [test_performance_database_baseline.py](regression/test_performance_database_baseline.py) | 4 | Isolated-database shared-cursor, lifecycle-delivery, private durable-quiescence, restart-recovery, cleanup, and safety contracts. |
| [test_performance_gate.py](regression/test_performance_gate.py) | 5 | Fixed reference-host budgets, fail-closed report evaluation, bounded evidence parsing, and single-attempt deploy-gate contracts. |
| [test_per_side_mandatory_fee.py](regression/test_per_side_mandatory_fee.py) | 7 | Regression: Coinbase Derivatives per-side mandatory fee schedule. |
| [test_place_limit_order_returns_dict.py](regression/test_place_limit_order_returns_dict.py) | 7 | Regression: CoinbaseClient.place_limit_order must return the SDK's |
| [test_placement_response_truth.py](regression/test_placement_response_truth.py) | 2 | Regression guards for false-positive REST placement success. |
| [test_post_only_guard_fire_preservation.py](regression/test_post_only_guard_fire_preservation.py) | 4 | Regression: post_only is preserved when the configured-limit guard |
| [test_post_only_propagation.py](regression/test_post_only_propagation.py) | 7 | Regression: post_only propagation across profitability call sites. |
| [test_post_only_retry.py](regression/test_post_only_retry.py) | 16 | Regression: post-only retry loop with 1-tick safer reprice. |
| [test_post_only_retry_no_orphan.py](regression/test_post_only_retry_no_orphan.py) | 5 | Regression: post-only retry must not orphan the placement from |
| [test_price_camouflage.py](regression/test_price_camouflage.py) | 14 | Regression tests for calculation.price_camouflage. |
| [test_price_normalization.py](regression/test_price_normalization.py) | 9 | Regression coverage for the canonical exchange-price grid boundary. |
| [test_process_user_order_per_coid_lock.py](regression/test_process_user_order_per_coid_lock.py) | 5 | Regression: per-COID serialisation in process_user_order. |
| [test_profitability_failure_throttling.py](regression/test_profitability_failure_throttling.py) | 16 | Regression: profitability-validation failures must be log-throttled |
| [test_profitability_fee_quote_consistency.py](regression/test_profitability_fee_quote_consistency.py) | 2 | Regression coverage for atomic profitability fee sampling. |
| [test_public_market_data_component.py](regression/test_public_market_data_component.py) | 10 | Public component worker, recorder, sticky-stop, partial-start cleanup, stable replica generation, passive anomaly/failure isolation, and health ownership contracts. |
| [test_quantize_to_increment.py](regression/test_quantize_to_increment.py) | 11 | Regression tests for the canonical quantize_to_increment. |
| [test_reconciliation_boundary.py](regression/test_reconciliation_boundary.py) | 7 | Injected read-only reconciliation capability, adapter, malformed-evidence, retired-audit, and debt-sentinel contracts. |
| [test_redundant_public_ticker_fanout.py](regression/test_redundant_public_ticker_fanout.py) | 1 | Regression guard for redundant public websocket ticker fan-out. |
| [test_replacement_slot_atomic_claim.py](regression/test_replacement_slot_atomic_claim.py) | 6 | Durable terminal replay, atomic child rollback, and database-serialized cancellation-cap coverage. |
| [test_repricing_policy.py](regression/test_repricing_policy.py) | 14 | Regression: RepricingPolicy dataclass + static-source guard. |
| [test_reveal_condition_price_tracking.py](regression/test_reveal_condition_price_tracking.py) | 13 | Repricing offsets follow operator edits and identify each composite field. |
| [test_reveal_pricing_policy_post_only.py](regression/test_reveal_pricing_policy_post_only.py) | 7 | Regression: RevealPricingPolicy.implies_post_only is the single |
| [test_reveal_slice_exception_messaging.py](regression/test_reveal_slice_exception_messaging.py) | 4 | Regression: reveal_order_slice must distinguish REST-failure from |
| [test_runtime_controller.py](regression/test_runtime_controller.py) | 43 | Regression tests for the runtime lifecycle controller. |
| [test_seed_child_placement_from_db.py](regression/test_seed_child_placement_from_db.py) | 14 | Regression: stealth reveal-placement persistence, identity, and exact-work seeding. |
| [test_shutdown_followups.py](regression/test_shutdown_followups.py) | 6 | Regression tests for graceful-shutdown follow-up pieces. |
| [test_size_validation.py](regression/test_size_validation.py) | 16 | Regression tests for calculation.size_validation. |
| [test_stealth_order_span.py](regression/test_stealth_order_span.py) | 10 | Canonical planning, resumable bridge coordination, and dashboard span result contracts. |
| [test_stealth_move_revealed.py](regression/test_stealth_move_revealed.py) | 24 | Regression test pinning the v1 contract for "move REVEALED stealth order". |
| [test_stealth_placement_truth.py](regression/test_stealth_placement_truth.py) | 38 | Regression coverage for canonical stealth placement, lifecycle, and hydration truth. |
| [test_stealth_placement_recovery.py](regression/test_stealth_placement_recovery.py) | 8 | Stage 9.2A startup placement-attempt recovery contracts. |
| [test_tranche_iceberg_pacing.py](regression/test_tranche_iceberg_pacing.py) | 9 | Regression: tranche stealth orders must not burst-post slices. |
| [test_transaction_summary_param_mapping.py](regression/test_transaction_summary_param_mapping.py) | 4 | Regression coverage for Coinbase transaction-summary filter forwarding. |
| [test_terminal_follow_up_recovery.py](regression/test_terminal_follow_up_recovery.py) | 4 | Durable-claim disposal, post-commit hydration retry, and external terminal ownership-before-decision ordering. |
| [test_triggered_snapshot_commit.py](regression/test_triggered_snapshot_commit.py) | 5 | Regression: TRIGGERED stealth orders must commit on the next bridge tick. |
| [test_two_sided_fee_accounting.py](regression/test_two_sided_fee_accounting.py) | 6 | Regression: percentage fees must be charged on BOTH sides. |
| [test_user_channel_patch_dispatch.py](regression/test_user_channel_patch_dispatch.py) | 57 | Regression contracts for Coinbase authenticated user-channel dispatch and provisional observation routing. |

## tests/e2e (2 files)

| File | Defined test functions | Module intent |
| --- | ---: | --- |
| [test_trading_workflows.py](e2e/test_trading_workflows.py) | 10 | End-to-end tests for complete system workflows. |
| [test_user_message_order_flow.py](e2e/test_user_message_order_flow.py) | 1 | E2E-style tests for user message order flow and ID semantics. |

## tests/external (1 files)

| File | Defined test functions | Module intent |
| --- | ---: | --- |
| [test_coinbase_api.py](external/test_coinbase_api.py) | 11 | External Coinbase API integration tests. |
