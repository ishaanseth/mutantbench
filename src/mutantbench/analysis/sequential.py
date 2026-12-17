"""Anytime-valid confidence sequences (Waudby-Smith & Ramdas empirical-Bernstein / betting)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SequentialComparisonResult:
    n_total: int
    stopped_at: int
    winner: Literal["A", "B", "undecided"]
    api_calls_saved_fraction: float
    final_cs: tuple[float, float]


def is_separated(ci_a: tuple[float, float], ci_b: tuple[float, float]) -> bool:
    """Return True when two confidence intervals are strictly disjoint."""
    return ci_a[1] < ci_b[0] or ci_b[1] < ci_a[0]


def _predictable_eb_radius(
    diffs: list[float],
    *,
    alpha: float,
) -> list[tuple[float, float]]:
    """Time-uniform empirical-Bernstein CS for bounded diffs d_t in [-1, 1] (mapped to [0, 1]).

    Uses predictable plug-in variance weights lambda_t (Waudby-Smith & Ramdas, 2024, Thm. 2)
    which remain anytime-valid under optional stopping.
    """
    xs = [max(0.0, min(1.0, (d + 1.0) / 2.0)) for d in diffs]
    threshold = math.log(2.0 / alpha)
    intervals: list[tuple[float, float]] = []

    sum_x = 0.0
    sum_sq_dev = 0.0
    sum_lam = 0.0
    sum_lam_x = 0.0
    sum_v_psi = 0.0

    for t, x_t in enumerate(xs, start=1):
        # Predictable running mean and variance estimate using only observations 1..t-1
        mu_hat = (0.5 + sum_x) / t
        var_hat = (0.25 + sum_sq_dev) / t
        lam_t = min(
            0.5, math.sqrt((2.0 * threshold) / (max(var_hat, 1e-6) * t * math.log(t + 1.0)))
        )
        psi_e = -math.log(max(1.0 - lam_t, 1e-9)) - lam_t

        sum_lam += lam_t
        sum_lam_x += lam_t * x_t
        sum_v_psi += ((x_t - mu_hat) ** 2) * psi_e

        center_01 = sum_lam_x / sum_lam
        radius_01 = (threshold + sum_v_psi) / sum_lam
        lo_01 = max(0.0, center_01 - radius_01)
        hi_01 = min(1.0, center_01 + radius_01)
        # Map back from [0, 1] to [-1, 1]
        intervals.append((round(2.0 * lo_01 - 1.0, 6), round(2.0 * hi_01 - 1.0, 6)))

        sum_x += x_t
        new_mu = sum_x / t
        sum_sq_dev += (x_t - new_mu) ** 2

    return intervals


def anytime_valid_paired_cs(
    diffs: list[float],
    *,
    alpha: float = 0.05,
    min_samples: int = 10,
) -> SequentialComparisonResult:
    """Evaluate paired differences d_t = score_A - score_B sequentially and stop when 0 exits CS."""
    n_total = len(diffs)
    if n_total == 0:
        return SequentialComparisonResult(0, 0, "undecided", 0.0, (-1.0, 1.0))

    cs_seq = _predictable_eb_radius(diffs, alpha=alpha)
    for idx, (lo, hi) in enumerate(cs_seq, start=1):
        if idx < min_samples:
            continue
        if lo > 0.0:
            saved = max(0.0, (n_total - idx) / n_total)
            return SequentialComparisonResult(n_total, idx, "A", round(saved, 4), (lo, hi))
        if hi < 0.0:
            saved = max(0.0, (n_total - idx) / n_total)
            return SequentialComparisonResult(n_total, idx, "B", round(saved, 4), (lo, hi))

    return SequentialComparisonResult(n_total, n_total, "undecided", 0.0, cs_seq[-1])
