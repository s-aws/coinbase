# Profit Tracking and Validation

Reconciled on 2026-12-02. Profit validation is a pre-placement estimate; it does
not guarantee profitable realized trades. Current implementation lives in
`calculation/fee_manager.py`, `calculation/profit_validator.py`, and
`business/profit_threshold_engine.py`.

## Fee selection

FeeManager maintains independent immutable SPOT/CBE and
FUTURE/EXPIRING/FCM transaction-summary snapshots under its RLock. A maker rate
must be finite and may be signed; a taker rate must be finite and nonnegative.
Maker rates are selected only for `post_only=True`; other placements use taker
rates. A failed filtered refresh preserves that schedule's
last-known-good/default snapshot. Futures refresh requires
`has_cost_plus_commission=true`.

Current pre-fetch defaults are 0.001 taker and 0.0005 maker. Base validation
multipliers are SPOT 1.1 and FUTURE 1.0, with bounded volume/margin regime
adaptation. Raw quote telemetry preserves a negative maker schedule, but
pre-trade validation floors the selected exchange rate at zero before applying
product and regime cushions. It therefore never credits an unrealized rebate;
the resulting validation rate is nonnegative. These are code defaults, not a
statement of the account's live tier. Public inspection uses
`get_fee_schedule_snapshot`,
`get_profit_validation_fee_quote`, and `get_fee_info`.

## Round-trip profitability

ProfitValidator prices both the opening fill and proposed closing fill. For
spot, percentage fees apply to each leg's notional; futures also account for
contract size and fixed cost on each contract side. `core/constants.py` owns the
fixed-cost resolver: default/BIP 0.12 per contract side and the explicitly
retained legacy full-size BTI/ETI/SLC/XRL 0.27 assumption. Actual ledger fees
remain signed exchange-reported evidence; a negative exact commission is a
realized rebate. Calculation defaults never rewrite them, and a prospective
schedule rebate never offsets the fixed futures charge.

A placement quote must use one atomic fee sample, the actual normalized
submitted price, product classification/contract metadata, and the resolved
parent target movement. `P` is a fractional percentage target; `A` is absolute
quote-unit movement. Position opening/closing classification does not make
an opening fill fee-free.

## Fill accounting

Authenticated WebSocket order rows are cumulative provisional observations;
they never create ledger entries. Their `total_fees` field may carry a finite
signed value; immutable observation audit retains it while the conservative
provisional high-watermark remains nonnegative. All other private-feed numeric
admission rules remain unchanged. `business/execution_reconciliation.py`
validates fully paginated REST historical fills, including finite signed
commission, against a matching finite signed stable Get Order aggregate. Then
`business/fill_ledger.py` exposes only committed exact rows.
`fill_ledger.exchange_entry_id` is the idempotency key and the signed
exchange-reported commission on each entry is the realized fee evidence. The
schema initializer idempotently removes only the former nonnegative fee check;
it does not rewrite existing rows. Submission ownership remains anchored to
internal accepted-placement state and
`order_event_stream` `order_submitted`/`rest_submit` rows.

Lot helpers in `business/position_lot.py`, `business/lot_builder.py`, and
`integration/fill_event_hooks.py` support lot accounting. Signed realized
commission flows into lot cost basis, so a negative commission reduces exact
cost. The post-commit fill hook receives the exchange entry ID; recovered fills
update accounting but do not replay Hotpoint automation.

## Validation navigation

Relevant checked-in coverage includes `test_two_sided_fee_accounting.py`,
`test_profitability_fee_quote_consistency.py`, `test_filtered_fee_schedules.py`,
`test_per_side_mandatory_fee.py`, and `test_cross_source_reconciliation.py` in
`tests/regression/`. Run the complete local gate in `TESTING_STRATEGY.md`;
focused selections require an explicit user request.
