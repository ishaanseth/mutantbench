"""Package-clustered bootstrap confidence intervals for correlated per-package tasks."""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class ConfidenceInterval:
    mean: float
    low: float
    high: float
    alpha: float = 0.05


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def package_clustered_bootstrap_ci(
    records: list[tuple[str, float]],
    *,
    n_boot: int = 2000,
    alpha: float = 0.05,
    seed: int = 42,
) -> ConfidenceInterval:
    """Compute a package-clustered percentile bootstrap CI from `(package, value)` pairs."""
    if not records:
        return ConfidenceInterval(mean=0.0, low=0.0, high=0.0, alpha=alpha)

    by_pkg: dict[str, list[float]] = defaultdict(list)
    for pkg, val in records:
        by_pkg[pkg].append(float(val))
    pkg_keys = sorted(by_pkg)
    point_mean = sum(v for _, v in records) / len(records)

    if len(pkg_keys) == 1:
        return ConfidenceInterval(
            mean=round(point_mean, 6),
            low=round(point_mean, 6),
            high=round(point_mean, 6),
            alpha=alpha,
        )

    rng = random.Random(seed)
    boot_means: list[float] = []
    n_pkgs = len(pkg_keys)
    for _ in range(n_boot):
        total = 0.0
        count = 0
        for _ in range(n_pkgs):
            vals = by_pkg[pkg_keys[rng.randrange(n_pkgs)]]
            total += sum(vals)
            count += len(vals)
        boot_means.append(total / count if count > 0 else 0.0)

    boot_means.sort()
    return ConfidenceInterval(
        mean=round(point_mean, 6),
        low=round(_quantile(boot_means, alpha / 2.0), 6),
        high=round(_quantile(boot_means, 1.0 - alpha / 2.0), 6),
        alpha=alpha,
    )


def paired_clustered_bootstrap_diff_ci(
    pairs: list[tuple[str, float, float]],
    *,
    n_boot: int = 2000,
    alpha: float = 0.05,
    seed: int = 42,
) -> ConfidenceInterval:
    """Clustered bootstrap CI for paired score differences `(package, score_a, score_b)`."""
    diffs = [(pkg, a - b) for pkg, a, b in pairs]
    return package_clustered_bootstrap_ci(diffs, n_boot=n_boot, alpha=alpha, seed=seed)
