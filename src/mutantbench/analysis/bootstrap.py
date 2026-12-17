"""Package-clustered paired bootstrap confidence intervals (Day 11-12)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ConfidenceInterval:
    mean: float
    low: float
    high: float
    alpha: float = 0.05
