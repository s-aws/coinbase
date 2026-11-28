"""Move manager for handling cancelled order moves.

This module provides business logic for the "move" mechanism where a cancelled
parent order is replaced with a new parent order. Unlike the regular child order
mechanism, moved orders replace the parent/child relationship entirely.

Key Concepts:
- When a parent order is cancelled and marked for move, a new parent order is created
- The new parent order has similar configuration to the original (product, side, etc.)
- The original parent order remains in the database for audit purposes
- The move relationship is tracked in the order_moves table
- All child orders of the original parent are NOT automatically moved

Example:
    >>> manager = MoveManager(orderbook, persistence=MOVE_PERSISTENCE)
    >>> 
    >>> # Move a cancelled parent order to a new one
    >>> result = manager.move_order(
    ...     original_parent_client_order_id="old_parent_uuid",
    ...     manual_move_command_id="b388b8b9-c4f0-4ac9-ae66-4aee9d4f4248",
    ...     new_order_details={
    ...         "product_id": "BTC-USDC",
    ...         "side": "BUY",
    ...         "size": 1.0,
    ...         "price": 42500.0,
    ...         "target_movement": 0.005,
    ...         "target_movement_type": "P"
    ...     },
    ...     reason="cancelled_user_request"
    ... )
    >>> if result["success"]:
    ...     print(f"New parent order: {result['new_parent_client_order_id']}")
"""

import hashlib
import json
import uuid
from typing import Dict, Any, Optional, Tuple

from core.constants import DEFAULT_MAX_ORDER_REPLACEMENT
from core.execution_ports import CancelledOrderMovePersistence
from core.orderbook import OrderBook
from calculation.price_validation import normalize_price_for_product
from core.enums import ManualMoveCommitOutcome, OrderStatus, PriceRoundingPolicy


class MoveManager:
    """Manages the move mechanism for cancelled parent orders.
    
    A "move" replaces a cancelled parent order with a new parent order,
    breaking the parent-child relationship and starting fresh with a new parent.
    
    Attributes:
        orderbook: Reference to the OrderBook for state management.
        persistence: Required cancelled-parent move persistence capability.
    """

    def __init__(
        self,
        orderbook: OrderBook,
        *,
        persistence: CancelledOrderMovePersistence,
    ) -> None:
        """Initialize MoveManager.
        
        Args:
            orderbook: The runtime's shared OrderBook instance.
        """
        if orderbook is None:
            raise ValueError("MoveManager requires an explicit orderbook")
        if persistence is None:
            raise ValueError("MoveManager requires explicit persistence")
        self.orderbook = orderbook
        self._persistence = persistence

    def _normalize_new_order_details(
        self,
        new_order_details: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Return a copy with the configured price on the product tick grid."""
        normalized = dict(new_order_details)
        price_check = normalize_price_for_product(
            normalized.get("price"),
            product_id=normalized.get("product_id"),
            side=normalized.get("side"),
            policy=PriceRoundingPolicy.SIDE_CONSERVATIVE,
            metadata_reader=self.orderbook.get_product_metadata,
        )
        if not price_check.ok or price_check.effective_price is None:
            raise ValueError(
                f"Move order rejected at price boundary: {price_check.reason}"
            )
        normalized["price"] = float(price_check.effective_price)
        return normalized

    def _cache_new_parent(
        self,
        *,
        client_order_id: str,
        product_id: str,
        side: str,
        max_order_replacement: int,
        target_movement: float,
        target_movement_type: str,
    ) -> None:
        """Publish a committed replacement root without clobbering live state."""

        try:
            with self.orderbook.lock:
                if self.orderbook.is_parent(client_order_id):
                    return
                self.orderbook.register_parent(
                    client_order_id,
                    {
                        "client_order_id": client_order_id,
                        "product_id": product_id,
                        "side": side,
                        "max_order_replacement": max_order_replacement,
                        "current_order_replacement": 0,
                        "target_movement": target_movement,
                        "target_movement_type": target_movement_type,
                        "orders": [],
                    },
                )
        except Exception as exc:
            print(f"Warning: Failed to update orderbook state: {exc}")
            # Persistence remains authoritative; restart hydration can recover
            # the committed root if this best-effort publication fails.

    @staticmethod
    def _canonical_manual_move_command_id(command_id: str) -> str:
        """Require one lowercase canonical UUID for durable replay identity."""

        if not isinstance(command_id, str) or not command_id:
            raise ValueError("manual_move_command_id must be a canonical UUID")
        try:
            canonical = str(uuid.UUID(command_id))
        except (ValueError, AttributeError) as exc:
            raise ValueError(
                "manual_move_command_id must be a canonical UUID"
            ) from exc
        if canonical != command_id:
            raise ValueError("manual_move_command_id must be a canonical UUID")
        return canonical

    @staticmethod
    def _manual_move_command_fingerprint(
        *,
        original_parent_client_order_id: str,
        product_id: str,
        side: str,
        size: float,
        price: float,
        target_movement: float,
        target_movement_type: str,
        max_order_replacement: int,
        reason: str,
        notes: Optional[str],
    ) -> str:
        """Fingerprint the normalized immutable command request."""

        payload = {
            "max_order_replacement": max_order_replacement,
            "notes": notes,
            "original_parent_client_order_id": original_parent_client_order_id,
            "price": price,
            "product_id": product_id,
            "reason": reason,
            "side": side,
            "size": size,
            "target_movement": target_movement,
            "target_movement_type": target_movement_type,
        }
        serialized = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def can_move_order(self, original_parent_client_order_id: str) -> Tuple[bool, str]:
        """Check if an order can be moved.
        
        This is a structural/idempotency preflight, not lifecycle proof:
        - The supplied move target must exist in ``order_parent``.
        - The supplied move target must not already have a completed move.

        ``order_parent.status`` belongs to one execution unit; the original
        root's status is not an aggregate status for its flat child chain.
        Trigger and lineage eligibility must therefore be established by the
        calling workflow rather than inferred here from the root row's status.
        
        Args:
            original_parent_client_order_id: The client_order_id of the parent to move.
        
        Returns:
            Tuple of (can_move: bool, reason: str).
            
        Example:
            >>> manager = MoveManager(orderbook, persistence=MOVE_PERSISTENCE)
            >>> can_move, reason = manager.can_move_order("parent_uuid")
            >>> if not can_move:
            ...     print(f"Cannot move: {reason}")
        """
        # Check if order exists
        parent = self._persistence.get_parent_order(
            original_parent_client_order_id
        )
        if not parent:
            return False, f"Parent order not found: {original_parent_client_order_id}"

        # Check if order has already been moved (completed move, not pending)
        existing_move = self._persistence.get_order_move(
            original_parent_client_order_id
        )
        if existing_move:
            return (
                False,
                f"Order already moved to {existing_move['new_parent_client_order_id']} "
                f"at {existing_move['moved_at']}"
            )

        # Order can be moved
        return True, "Order is eligible for move"

    def move_order(
        self,
        original_parent_client_order_id: str,
        new_order_details: Dict[str, Any],
        *,
        manual_move_command_id: str,
        reason: str = "cancelled_move",
        notes: str = None
    ) -> Dict[str, Any]:
        """Create or replay one durable manual cancelled-parent move.
        
        Creates a new parent order with the specified details and records the move
        relationship. The original parent order remains in the database with updated
        status.
        
        Args:
            original_parent_client_order_id: The client_order_id of the order being moved (cancelled).
            manual_move_command_id: Caller-generated canonical UUID retained as
                the durable replay identity for this exact normalized request.
            new_order_details: Dict with new parent order configuration:
                - product_id (required): Trading pair (e.g., 'BTC-USDC')
                - side (required): 'BUY' or 'SELL'
                - size (required): Order quantity
                - price (required): Order price
                - target_movement (required): Target profit/movement percentage or amount
                - target_movement_type (optional): 'P' for percentage, 'A' for absolute (default 'P')
                - max_order_replacement (optional): Max follow-ups for new parent (default ``DEFAULT_MAX_ORDER_REPLACEMENT``)
            reason: Reason for the move. Examples: 'cancelled_move', 'user_move', 'price_adjustment'.
            notes: Optional additional context about the move.
        
        Returns:
            Dict with result information:
            {
                "success": bool,
                "message": str,
                "original_parent_client_order_id": str,
                "new_parent_client_order_id": str or None,
                "move_id": int or None,
                "manual_move_command_id": str,
                "replayed": bool,
                "reason": str,
                "error": str or None
            }
            
        Example:
            >>> result = manager.move_order(
            ...     original_parent_client_order_id="old_parent_abc123",
            ...     manual_move_command_id="b388b8b9-c4f0-4ac9-ae66-4aee9d4f4248",
            ...     new_order_details={
            ...         "product_id": "BTC-USDC",
            ...         "side": "BUY",
            ...         "size": 1.5,
            ...         "price": 42500.0,
            ...         "target_movement": 0.005,
            ...         "target_movement_type": "P",
            ...         "max_order_replacement": 11
            ...     },
            ...     reason="user_cancelled_and_moved",
            ...     notes="Cancelled due to price conditions change"
            ... )
            >>> if result["success"]:
            ...     print(f"New parent: {result['new_parent_client_order_id']}")
        """
        def failure(message: str, error: Optional[str] = None) -> Dict[str, Any]:
            return {
                "success": False,
                "message": message,
                "original_parent_client_order_id": original_parent_client_order_id,
                "new_parent_client_order_id": None,
                "move_id": None,
                "manual_move_command_id": manual_move_command_id,
                "replayed": False,
                "reason": reason,
                "error": error or message,
            }

        try:
            manual_move_command_id = self._canonical_manual_move_command_id(
                manual_move_command_id
            )
        except ValueError as exc:
            return failure(str(exc))

        # Validate new order details
        required_fields = ["product_id", "side", "size", "price", "target_movement"]
        missing_fields = [f for f in required_fields if f not in new_order_details]
        if missing_fields:
            error_msg = f"Missing required fields in new_order_details: {', '.join(missing_fields)}"
            return failure(error_msg)

        try:
            new_order_details = self._normalize_new_order_details(
                new_order_details
            )
            # Generate new parent order ID
            new_parent_client_order_id = str(uuid.uuid4())

            # Extract order details
            product_id = new_order_details["product_id"]
            side = new_order_details["side"]
            size = float(new_order_details["size"])
            price = float(new_order_details["price"])
            target_movement = float(new_order_details["target_movement"])
            target_movement_type = new_order_details.get("target_movement_type", "P")
            max_order_replacement = int(new_order_details.get("max_order_replacement", DEFAULT_MAX_ORDER_REPLACEMENT))
            command_fingerprint = self._manual_move_command_fingerprint(
                original_parent_client_order_id=(
                    original_parent_client_order_id
                ),
                product_id=product_id,
                side=side,
                size=size,
                price=price,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
                max_order_replacement=max_order_replacement,
                reason=reason,
                notes=notes,
            )

            # Persist the replacement root and its completed audit together.
            commit_result = self._persistence.create_manual_order_move(
                manual_move_command_id=manual_move_command_id,
                manual_move_command_fingerprint=command_fingerprint,
                original_parent_client_order_id=original_parent_client_order_id,
                new_parent_client_order_id=new_parent_client_order_id,
                product_id=product_id,
                side=side,
                size=size,
                price=price,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
                max_order_replacement=max_order_replacement,
                status=OrderStatus.PENDING.value,
                reason=reason,
                notes=notes,
            )

            if commit_result is None:
                return failure(
                    "Failed to commit replacement parent and move audit",
                    "Atomic move persistence failed",
                )

            if commit_result.outcome is ManualMoveCommitOutcome.PARENT_NOT_FOUND:
                return failure(
                    f"Parent order not found: {original_parent_client_order_id}"
                )
            if commit_result.outcome is ManualMoveCommitOutcome.ALREADY_MOVED:
                return failure(
                    "Order already moved to "
                    f"{commit_result.new_parent_client_order_id}"
                )
            if commit_result.outcome is ManualMoveCommitOutcome.COMMAND_CONFLICT:
                return failure(
                    "manual_move_command_id was already used with different "
                    "parameters",
                    "Manual move command conflict",
                )

            if commit_result.outcome not in {
                ManualMoveCommitOutcome.CREATED,
                ManualMoveCommitOutcome.REPLAYED,
            }:
                return failure("Unknown manual move persistence outcome")

            committed_parent_id = commit_result.new_parent_client_order_id
            if committed_parent_id is None or commit_result.move_id is None:
                return failure("Manual move persistence returned no committed result")

            replayed = (
                commit_result.outcome is ManualMoveCommitOutcome.REPLAYED
            )
            if replayed and not self.orderbook.is_parent(committed_parent_id):
                try:
                    committed_parent = self._persistence.get_parent_order(
                        committed_parent_id
                    )
                    if committed_parent:
                        self._cache_new_parent(
                            client_order_id=committed_parent_id,
                            product_id=str(committed_parent["product_id"]),
                            side=str(committed_parent["side"]),
                            max_order_replacement=int(
                                committed_parent["max_order_replacement"]
                            ),
                            target_movement=float(
                                committed_parent["target_movement"]
                            ),
                            target_movement_type=str(
                                committed_parent["target_movement_type"]
                            ),
                        )
                except Exception as cache_exc:
                    print(
                        "Warning: Failed to hydrate replayed replacement "
                        f"{committed_parent_id}: {cache_exc}"
                    )
            elif not replayed:
                self._cache_new_parent(
                    client_order_id=committed_parent_id,
                    product_id=product_id,
                    side=side,
                    max_order_replacement=max_order_replacement,
                    target_movement=target_movement,
                    target_movement_type=target_movement_type,
                )

            return {
                "success": True,
                "message": (
                    "Manual move replay resolved"
                    if replayed
                    else "Order moved successfully"
                )
                + f" from {original_parent_client_order_id} "
                + f"to {committed_parent_id}",
                "original_parent_client_order_id": original_parent_client_order_id,
                "new_parent_client_order_id": committed_parent_id,
                "move_id": commit_result.move_id,
                "manual_move_command_id": manual_move_command_id,
                "replayed": replayed,
                "reason": reason,
                "error": None
            }

        except Exception as e:
            error_msg = f"Unexpected error during move: {str(e)}"
            return failure(error_msg)

    def get_move_history(self, client_order_id: str) -> Dict[str, Any]:
        """Get the move history for an order (if any).
        
        Args:
            client_order_id: The client_order_id to check.
        
        Returns:
            Dict with move information:
            {
                "has_moved": bool,
                "is_original": bool,
                "is_replacement": bool,
                "original_parent_client_order_id": str or None,
                "new_parent_client_order_id": str or None,
                "moved_at": timestamp or None,
                "reason": str or None
            }
        """
        move = self._persistence.get_order_move(client_order_id)
        
        if move:
            # This was an original parent that was moved
            return {
                "has_moved": True,
                "is_original": True,
                "is_replacement": False,
                "original_parent_client_order_id": client_order_id,
                "new_parent_client_order_id": move["new_parent_client_order_id"],
                "moved_at": move["moved_at"],
                "reason": move["reason"],
                "notes": move.get("notes")
            }

        # Check if this is a replacement parent (moved to this order from another)
        moves = self._persistence.list_order_moves_by_new_parent(
            client_order_id
        )
        if moves:
            latest_move = moves[0]
            return {
                "has_moved": True,
                "is_original": False,
                "is_replacement": True,
                "original_parent_client_order_id": latest_move["original_parent_client_order_id"],
                "new_parent_client_order_id": client_order_id,
                "moved_at": latest_move["moved_at"],
                "reason": latest_move["reason"],
                "notes": latest_move.get("notes")
            }

        # No move history
        return {
            "has_moved": False,
            "is_original": False,
            "is_replacement": False,
            "original_parent_client_order_id": None,
            "new_parent_client_order_id": None,
            "moved_at": None,
            "reason": None
        }

    def pre_mark_for_move(
        self,
        original_parent_client_order_id: str,
        new_order_details: Dict[str, Any],
        reason: str = "auto_move_scheduled",
        notes: str = None
    ) -> Dict[str, Any]:
        """Pre-mark an order for automatic move when it cancels (for automation).
        
        Creates a pending move record that will execute automatically when the
        order cancels. Useful for automation: "If this order cancels, move to strategy B".
        
        Args:
            original_parent_client_order_id: The client_order_id to pre-mark.
            new_order_details: Dict with new parent configuration:
                - product_id (required): Trading pair (e.g., 'BTC-USDC')
                - side (required): 'BUY' or 'SELL'
                - size (required): Order quantity
                - price (required): Order price
                - target_movement (required): Target profit/movement percentage or amount
                - target_movement_type (optional): 'P' for percentage, 'A' for absolute (default 'P')
                - max_order_replacement (optional): Max follow-ups (default ``DEFAULT_MAX_ORDER_REPLACEMENT``)
            reason: Reason for pending move (default 'auto_move_scheduled').
            notes: Optional additional context.
        
        Returns:
            Dict with result:
            {
                "success": bool,
                "message": str,
                "move_id": int or None,
                "original_parent_client_order_id": str,
                "reason": str,
                "error": str or None
            }
            
        Example:
            >>> result = move_manager.pre_mark_for_move(
            ...     original_parent_client_order_id="parent_uuid",
            ...     new_order_details={
            ...         "product_id": "BTC-USDC",
            ...         "side": "SELL",
            ...         "size": 0.5,
            ...         "price": 43000.0,
            ...         "target_movement": 0.01,
            ...         "max_order_replacement": 5
            ...     },
            ...     reason="scheduled_reversal",
            ...     notes="Switch to sell if cancelled"
            ... )
            >>> if result["success"]:
            ...     print(f"Pre-marked for move: {result['move_id']}")
        """
        # Reuse the completed-move structural guard before creating intent.
        can_move, validation_reason = self.can_move_order(
            original_parent_client_order_id
        )
        if not can_move:
            return {
                "success": False,
                "message": validation_reason,
                "move_id": None,
                "original_parent_client_order_id": original_parent_client_order_id,
                "reason": reason,
                "error": validation_reason,
            }

        # Check if already pending move
        if self._persistence.has_pending_move(
            original_parent_client_order_id
        ):
            return {
                "success": False,
                "message": f"Order already has a pending move",
                "move_id": None,
                "original_parent_client_order_id": original_parent_client_order_id,
                "reason": reason,
                "error": "Order already has a pending move"
            }

        # Validate new order details
        required_fields = ["product_id", "side", "size", "price", "target_movement"]
        missing_fields = [f for f in required_fields if f not in new_order_details]
        if missing_fields:
            error_msg = f"Missing required fields in new_order_details: {', '.join(missing_fields)}"
            return {
                "success": False,
                "message": error_msg,
                "move_id": None,
                "original_parent_client_order_id": original_parent_client_order_id,
                "reason": reason,
                "error": error_msg
            }

        try:
            new_order_details = self._normalize_new_order_details(
                new_order_details
            )
            # Create pending move record
            move_id = self._persistence.create_pending_move(
                original_parent_client_order_id=original_parent_client_order_id,
                new_order_details=new_order_details,
                reason=reason,
                notes=notes
            )

            if move_id is None:
                return {
                    "success": False,
                    "message": "Failed to create pending move record",
                    "move_id": None,
                    "original_parent_client_order_id": original_parent_client_order_id,
                    "reason": reason,
                    "error": "Database insertion failed"
                }

            return {
                "success": True,
                "message": f"Order pre-marked for automatic move on cancel (ID: {move_id})",
                "move_id": move_id,
                "original_parent_client_order_id": original_parent_client_order_id,
                "reason": reason,
                "error": None
            }

        except Exception as e:
            error_msg = f"Exception during pre-mark: {str(e)}"
            return {
                "success": False,
                "message": error_msg,
                "move_id": None,
                "original_parent_client_order_id": original_parent_client_order_id,
                "reason": reason,
                "error": error_msg
            }

    def execute_pending_move_for_order(
        self,
        original_parent_client_order_id: str
    ) -> Dict[str, Any]:
        """Execute a pending move for a cancelled order (called by order processor).
        
        When an order with a pending move cancels, this creates the new parent
        and executes the move. Called automatically by order processing when:
        - Order cancels
        - Pending move exists (move_on_cancel=True)
        - No manual move has been done yet
        
        Args:
            original_parent_client_order_id: The parent order that cancelled.
        
        Returns:
            Dict with result:
            {
                "success": bool,
                "message": str,
                "new_parent_client_order_id": str or None,
                "move_id": int or None,
                "error": str or None
            }
            
        Example:
            >>> # Called from order engine when cancelled order is processed
            >>> result = move_manager.execute_pending_move_for_order(
            ...     original_parent_client_order_id="parent_uuid"
            ... )
            >>> if result["success"]:
            ...     print(f"Pending move executed: {result['new_parent_client_order_id']}")
        """
        try:
            # Get the pending move
            pending_move = self._persistence.get_pending_move(
                original_parent_client_order_id
            )
            if not pending_move:
                return {
                    "success": False,
                    "message": "No pending move found for this order",
                    "new_parent_client_order_id": None,
                    "move_id": None,
                    "error": "No pending move"
                }

            # Extract new order details from notes (stored as JSON)
            import json
            notes = pending_move.get("notes", "{}")
            
            # Try to extract from the notes
            new_order_details = None
            try:
                # Notes should have format: "some text\n\nPending move config: {...}"
                if "Pending move config:" in notes:
                    config_part = notes.split("Pending move config:")[-1].strip()
                    new_order_details = json.loads(config_part)
            except (json.JSONDecodeError, IndexError):
                pass

            if not new_order_details:
                return {
                    "success": False,
                    "message": "Could not extract move configuration from pending move record",
                    "new_parent_client_order_id": None,
                    "move_id": pending_move["id"],
                    "error": "Could not extract move configuration"
                }

            can_move, validation_reason = self.can_move_order(
                original_parent_client_order_id
            )
            if not can_move:
                return {
                    "success": False,
                    "message": validation_reason,
                    "new_parent_client_order_id": None,
                    "move_id": pending_move["id"],
                    "error": validation_reason,
                }

            required_fields = [
                "product_id",
                "side",
                "size",
                "price",
                "target_movement",
            ]
            missing_fields = [
                field for field in required_fields
                if field not in new_order_details
            ]
            if missing_fields:
                error_msg = (
                    "Missing required fields in pending new_order_details: "
                    f"{', '.join(missing_fields)}"
                )
                return {
                    "success": False,
                    "message": error_msg,
                    "new_parent_client_order_id": None,
                    "move_id": pending_move["id"],
                    "error": error_msg,
                }

            normalized_details = self._normalize_new_order_details(
                new_order_details
            )
            new_parent_client_order_id = str(uuid.uuid4())
            product_id = normalized_details["product_id"]
            side = normalized_details["side"]
            size = float(normalized_details["size"])
            price = float(normalized_details["price"])
            target_movement = float(normalized_details["target_movement"])
            target_movement_type = normalized_details.get(
                "target_movement_type",
                "P",
            )
            max_order_replacement = int(
                normalized_details.get(
                    "max_order_replacement",
                    DEFAULT_MAX_ORDER_REPLACEMENT,
                )
            )

            move_id = self._persistence.finalize_pending_move(
                pending_move_id=int(pending_move["id"]),
                original_parent_client_order_id=(
                    original_parent_client_order_id
                ),
                new_parent_client_order_id=new_parent_client_order_id,
                product_id=product_id,
                side=side,
                size=size,
                price=price,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
                max_order_replacement=max_order_replacement,
                status=OrderStatus.PENDING.value,
            )

            if move_id is None:
                return {
                    "success": False,
                    "message": (
                        "Failed to atomically finalize the exact pending move"
                    ),
                    "new_parent_client_order_id": None,
                    "move_id": pending_move["id"],
                    "error": "Pending move finalization was not committed",
                }

            self._cache_new_parent(
                client_order_id=new_parent_client_order_id,
                product_id=product_id,
                side=side,
                max_order_replacement=max_order_replacement,
                target_movement=target_movement,
                target_movement_type=target_movement_type,
            )

            return {
                "success": True,
                "message": "Pending move executed automatically",
                "new_parent_client_order_id": new_parent_client_order_id,
                "move_id": move_id,
                "error": None,
            }

        except Exception as e:
            error_msg = f"Exception executing pending move: {str(e)}"
            return {
                "success": False,
                "message": error_msg,
                "new_parent_client_order_id": None,
                "move_id": None,
                "error": error_msg
            }
