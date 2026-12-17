"""Anytime-valid betting confidence sequences (Waudby-Smith & Ramdas, Day 11-12)."""

from __future__ import annotations


def is_separated(ci_a: tuple[float, float], ci_b: tuple[float, float]) -> bool:
    """Return True when two confidence intervals are strictly disjoint."""
    return ci_a[1] < ci_b[0] or ci_b[1] < ci_a[0]
