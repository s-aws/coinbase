"""Post-commit observers for immutable authoritative fill entries."""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

from logging_service import get_logger


logger = get_logger("FillEventHooks")
FillCallback = Callable[[Dict[str, Any], str], None]


class FillEventHookRegistry:
    """Thread-safe ordered best-effort notification registry.

    Fill facts are committed before this registry is called. Callbacks cannot
    mutate or reject ledger persistence; failures are isolated per callback.
    """

    def __init__(self) -> None:
        self._post_fill_hooks: List[FillCallback] = []
        self._lock = threading.RLock()

    def register_post_fill(self, callback: FillCallback) -> None:
        if not callable(callback):
            raise TypeError("post-fill callback must be callable")
        with self._lock:
            self._post_fill_hooks.append(callback)

    def call_post_fill_hooks(
        self,
        fill_data: Dict[str, Any],
        exchange_entry_id: str,
    ) -> None:
        with self._lock:
            callbacks = tuple(self._post_fill_hooks)
        for callback in callbacks:
            try:
                callback(dict(fill_data), exchange_entry_id)
            except Exception as exc:
                logger.warning(
                    "Post-commit fill observer failed for %s: %s",
                    exchange_entry_id,
                    exc,
                )


_global_fill_event_hook_registry: Optional[FillEventHookRegistry] = None
_registry_lock = threading.RLock()


def get_global_fill_event_hook_registry() -> FillEventHookRegistry:
    global _global_fill_event_hook_registry
    with _registry_lock:
        if _global_fill_event_hook_registry is None:
            _global_fill_event_hook_registry = FillEventHookRegistry()
        return _global_fill_event_hook_registry
