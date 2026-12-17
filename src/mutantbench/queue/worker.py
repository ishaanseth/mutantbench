"""Spot VM worker loop with idle self-shutdown guard (10-minute empty queue rule)."""

from __future__ import annotations

DEFAULT_IDLE_SHUTDOWN_SECONDS = 600


def should_self_shutdown(
    idle_seconds: float, threshold: int = DEFAULT_IDLE_SHUTDOWN_SECONDS
) -> bool:
    """Return True once the worker queue has remained empty past the idle threshold."""
    return idle_seconds >= threshold
