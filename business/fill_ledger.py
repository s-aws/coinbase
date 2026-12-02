"""Read models for the append-only authoritative execution ledger.

Only Coinbase Advanced Trade REST historical-fill entries are stored. WebSocket
order observations never construct a :class:`FillLedger` row.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from core.enums import OrderSide
from core.execution_ports import FillLedgerReader
from logging_service import get_logger


logger = get_logger("FillLedger")


def _decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


@dataclass(frozen=True, slots=True)
class FillLedger:
    """One exact, immutable Coinbase REST fill with signed commission."""

    exchange_entry_id: str
    exchange_trade_id: str
    exchange_order_id: str
    client_order_id: str
    root_client_order_id: str
    instrument: str
    side: str
    quantity: Decimal
    price: Decimal
    timestamp: datetime
    fees: Decimal
    liquidity_indicator: Optional[str] = None
    size_in_quote: bool = False

    @property
    def order_side(self) -> OrderSide:
        return OrderSide(self.side)

    @property
    def product_id(self) -> str:
        return self.instrument

    @property
    def average_price(self) -> Decimal:
        return self.price

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FillLedger":
        timestamp = data.get("trade_time") or data.get("timestamp")
        if isinstance(timestamp, str):
            timestamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if not isinstance(timestamp, datetime):
            raise ValueError("fill ledger row is missing trade_time")
        return cls(
            exchange_entry_id=str(data["exchange_entry_id"]),
            exchange_trade_id=str(data["exchange_trade_id"]),
            exchange_order_id=str(data["exchange_order_id"]),
            client_order_id=str(data["client_order_id"]),
            root_client_order_id=str(data["root_client_order_id"]),
            instrument=str(data.get("instrument") or data["product_id"]),
            side=OrderSide(str(data["side"]).upper()).value,
            quantity=_decimal(data["quantity"]),
            price=_decimal(data["price"]),
            timestamp=timestamp,
            fees=_decimal(data.get("fees") or 0),
            liquidity_indicator=(
                str(data["liquidity_indicator"])
                if data.get("liquidity_indicator") is not None
                else None
            ),
            size_in_quote=bool(data.get("size_in_quote", False)),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "exchange_entry_id": self.exchange_entry_id,
            "exchange_trade_id": self.exchange_trade_id,
            "exchange_order_id": self.exchange_order_id,
            "client_order_id": self.client_order_id,
            "root_client_order_id": self.root_client_order_id,
            "instrument": self.instrument,
            "side": self.side,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "trade_time": self.timestamp.isoformat(),
            "fees": str(self.fees),
            "liquidity_indicator": self.liquidity_indicator,
            "size_in_quote": self.size_in_quote,
        }


class FillLedgerRepository:
    """Read-only exact-fill repository used for lot reconstruction."""

    def __init__(self, persistence: FillLedgerReader):
        if persistence is None:
            raise ValueError("FillLedgerRepository requires explicit persistence")
        self.persistence = persistence
        self.persistence.ensure_fill_ledger()

    @staticmethod
    def _rows_to_fills(rows: List[Dict[str, Any]]) -> List[FillLedger]:
        return [FillLedger.from_dict(row) for row in rows]

    def get_fills_by_instrument(self, instrument: str) -> List[FillLedger]:
        try:
            return self._rows_to_fills(
                self.persistence.list_fills_by_instrument(instrument)
            )
        except Exception as exc:
            logger.error(
                "Exact fills unavailable for %s: %s: %s",
                instrument,
                type(exc).__name__,
                exc,
            )
            return []

    def get_fills_by_product(
        self,
        product_id: str,
        side: Optional[str] = None,
    ) -> List[FillLedger]:
        try:
            return self._rows_to_fills(
                self.persistence.list_fills_by_instrument(
                    product_id,
                    side=OrderSide(side.upper()).value if side else None,
                )
            )
        except Exception as exc:
            logger.error(
                "Exact fills unavailable for %s: %s: %s",
                product_id,
                type(exc).__name__,
                exc,
            )
            return []

    def get_fill_by_entry_id(self, exchange_entry_id: str) -> Optional[FillLedger]:
        row = self.persistence.find_fill_by_exchange_entry_id(exchange_entry_id)
        return FillLedger.from_dict(row) if row else None

    def get_fills_by_order(self, client_order_id: str) -> List[FillLedger]:
        return self._rows_to_fills(
            self.persistence.list_fills_by_order(client_order_id)
        )

    def get_fills_since(
        self,
        instrument: str,
        since: datetime,
    ) -> List[FillLedger]:
        return self._rows_to_fills(
            self.persistence.list_fills_since(instrument, since)
        )
