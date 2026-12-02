"""Integration tests for exact-fill lot reconstruction and profit targets."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from business.fill_ledger import FillLedgerRepository
from business.lot_builder import PositionLotBuilder
from business.position_lot import LotPosition, PositionLot
from business.profit_threshold_engine import ProfitThresholdEngine
from core.enums import OrderSide


class _ExactFillReader:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.storage_checked = False

    def ensure_fill_ledger(self):
        self.storage_checked = True

    def list_fills_by_instrument(self, instrument, side=None):
        return [
            row
            for row in self.rows
            if row["instrument"] == instrument
            and (side is None or row["side"] == side)
        ]

    def find_fill_by_exchange_entry_id(self, exchange_entry_id):
        return next(
            (
                row
                for row in self.rows
                if row["exchange_entry_id"] == exchange_entry_id
            ),
            None,
        )

    def list_fills_by_order(self, client_order_id):
        return [
            row for row in self.rows if row["client_order_id"] == client_order_id
        ]

    def list_fills_since(self, instrument, since):
        return [
            row
            for row in self.rows
            if row["instrument"] == instrument and row["trade_time"] >= since
        ]


def _row(index, *, side="BUY", quantity="0.1", price="50000", fees="3"):
    timestamp = datetime(2026, 11, 28, tzinfo=timezone.utc) + timedelta(
        hours=index
    )
    return {
        "exchange_entry_id": f"entry-{index}",
        "exchange_trade_id": f"trade-{index}",
        "exchange_order_id": f"exchange-{index}",
        "client_order_id": f"client-{index}",
        "root_client_order_id": "root-1",
        "instrument": "BTC-USDC",
        "side": side,
        "quantity": Decimal(quantity),
        "price": Decimal(price),
        "fees": Decimal(fees),
        "trade_time": timestamp,
        "liquidity_indicator": "MAKER",
        "size_in_quote": False,
    }


def test_exact_fill_repository_reads_entry_identity() -> None:
    reader = _ExactFillReader([_row(1)])
    repository = FillLedgerRepository(reader)

    fill = repository.get_fill_by_entry_id("entry-1")

    assert reader.storage_checked is True
    assert fill is not None
    assert fill.exchange_trade_id == "trade-1"
    assert fill.quantity == Decimal("0.1")
    assert fill.price == Decimal("50000")


def test_get_fills_by_product_preserves_chronological_exact_rows() -> None:
    reader = _ExactFillReader([_row(0), _row(1, side="SELL"), _row(2)])
    repository = FillLedgerRepository(reader)

    fills = repository.get_fills_by_product("BTC-USDC")
    buys = repository.get_fills_by_product("BTC-USDC", side="BUY")

    assert [fill.exchange_entry_id for fill in fills] == [
        "entry-0",
        "entry-1",
        "entry-2",
    ]
    assert [fill.exchange_entry_id for fill in buys] == ["entry-0", "entry-2"]


def test_position_lot_builder_uses_exact_entry_ids() -> None:
    reader = _ExactFillReader(
        [
            _row(0, price="50000"),
            _row(1, price="50100"),
            _row(2, quantity="0.05", price="50050", fees="1.5"),
        ]
    )
    position = PositionLotBuilder(
        FillLedgerRepository(reader)
    ).build_position_by_product("BTC-USDC")

    assert len(position.lots) == 3
    assert position.total_quantity == 0.25
    assert [lot.source_fills for lot in position.lots] == [
        ["entry-0"],
        ["entry-1"],
        ["entry-2"],
    ]


def test_profit_threshold_computation() -> None:
    lot = PositionLot(
        lot_id="test-lot",
        instrument="BTC-USDC",
        side=OrderSide.BUY,
        quantity=0.1,
        entry_price=50000.0,
        entry_timestamp=datetime.now(timezone.utc),
        fees=3.0,
        target_profit_percentage=0.5,
    )
    assert round(lot.min_profitable_exit_price, 2) == 50280.15


def test_realized_rebate_lowers_exact_lot_cost_basis() -> None:
    reader = _ExactFillReader([_row(1, fees="-3")])

    position = PositionLotBuilder(
        FillLedgerRepository(reader)
    ).build_position_by_product("BTC-USDC")

    assert len(position.lots) == 1
    lot = position.lots[0]
    assert lot.fees == -3.0
    assert round(lot.min_profitable_exit_price, 2) == 50219.85


def test_profit_threshold_engine_selects_fifo_targets() -> None:
    position = LotPosition(instrument="BTC-USDC")
    for lot_id, price in (("lot-1", 50000.0), ("lot-2", 50100.0)):
        position.add_lot(
            PositionLot(
                lot_id=lot_id,
                instrument="BTC-USDC",
                side=OrderSide.BUY,
                quantity=0.1,
                entry_price=price,
                entry_timestamp=datetime.now(timezone.utc),
                fees=3.0,
                target_profit_percentage=0.5,
            )
        )

    targets, metadata = ProfitThresholdEngine(
        profit_margin_pct=0.5
    ).compute_execution_targets(
        position=position,
        exit_quantity=0.15,
        market_price=50500.0,
        strategy="FIFO",
    )

    assert len(targets) == 2
    assert metadata["total_quantity"] == 0.15
    assert metadata["all_profitable"] is True
