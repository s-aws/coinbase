"""Explicit inert persistence capabilities for isolated stealth-manager tests."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional


class InertStealthPersistence:
    """Implement both required manager ports without external side effects."""

    def ensure_stealth_order_storage(self) -> None:
        return None

    def insert_stealth_order(self, **_kwargs: Any) -> bool:
        return True

    def update_stealth_order(self, **_kwargs: Any) -> bool:
        return True

    def get_stealth_order(
        self,
        stealth_order_id: str,
    ) -> Optional[Mapping[str, Any]]:
        del stealth_order_id
        return None

    def list_stealth_orders(self) -> List[Dict[str, Any]]:
        return []

    def list_active_stealth_order_ids(self) -> List[str]:
        return []

    def upsert_stealth_reveal_event(self, **_kwargs: Any) -> bool:
        return True

    def insert_stealth_order_move(self, **_kwargs: Any) -> Optional[int]:
        return 1

    def update_stealth_audit_exchange_order_id(self, **_kwargs: Any) -> bool:
        return True

    def get_parent_order(
        self,
        client_order_id: str,
    ) -> Optional[Mapping[str, Any]]:
        del client_order_id
        return None

    def insert_order_parent(self, **_kwargs: Any) -> Optional[int]:
        return 1

    def update_order_parent_price(
        self,
        client_order_id: str,
        price: float,
    ) -> bool:
        del client_order_id, price
        return True

    def update_order_parent_status(
        self,
        client_order_id: str,
        status: str,
    ) -> int:
        del client_order_id, status
        return 1

    def update_order_parent_execution_statuses(
        self,
        placement_client_order_id: str,
        placement_status: str,
        *,
        logical_status: Optional[str] = None,
        expected_execution_owner_client_order_id: Optional[str] = None,
    ) -> Mapping[str, Any]:
        del (
            placement_client_order_id,
            placement_status,
            logical_status,
            expected_execution_owner_client_order_id,
        )
        return {
            "placement_updated": True,
            "execution_owner_updated": True,
        }


def inert_stealth_persistence() -> InertStealthPersistence:
    """Return one object suitable for both manager persistence capabilities."""

    return InertStealthPersistence()
