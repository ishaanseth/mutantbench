"""Difference-in-differences contamination estimator with package-clustered bootstrap CI."""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class ContaminationObservation:
    package: str
    split: str  # "C" (pre-cutoff) or "P" (post-cutoff)
    score_orig: float
    score_obf: float


@dataclass(frozen=True)
class ContaminationReport:
    did_estimate: float
    ci_low: float
    ci_high: float
    c_drop: float
    p_drop: float
    n_c: int
    n_p: int


def compute_contamination_did(
    *,
    c_orig: float,
    c_obf: float,
    p_orig: float,
    p_obf: float,
) -> float:
    """Compute Delta = (score_orig - score_obf)_C - (score_orig - score_obf)_P."""
    return (c_orig - c_obf) - (p_orig - p_obf)


def _mean(vals: list[float]) -> float:
    return sum(vals) / len(vals) if vals else 0.0


def clustered_contamination_did(
    observations: list[ContaminationObservation],
    *,
    n_boot: int = 2000,
    alpha: float = 0.05,
    seed: int = 42,
) -> ContaminationReport:
    """Estimate contamination DiD and package-clustered bootstrap 95% CI."""
    c_by_pkg: dict[str, list[float]] = defaultdict(list)
    p_by_pkg: dict[str, list[float]] = defaultdict(list)
    for obs in observations:
        drop = obs.score_orig - obs.score_obf
        if obs.split.upper() == "C":
            c_by_pkg[obs.package].append(drop)
        elif obs.split.upper() == "P":
            p_by_pkg[obs.package].append(drop)

    c_all = [d for vals in c_by_pkg.values() for d in vals]
    p_all = [d for vals in p_by_pkg.values() for d in vals]
    c_drop = _mean(c_all)
    p_drop = _mean(p_all)
    point = c_drop - p_drop

    c_pkgs = sorted(c_by_pkg)
    p_pkgs = sorted(p_by_pkg)
    if not c_pkgs or not p_pkgs:
        return ContaminationReport(
            did_estimate=round(point, 6),
            ci_low=round(point, 6),
            ci_high=round(point, 6),
            c_drop=round(c_drop, 6),
            p_drop=round(p_drop, 6),
            n_c=len(c_all),
            n_p=len(p_all),
        )

    rng = random.Random(seed)
    boots: list[float] = []
    for _ in range(n_boot):
        c_sample = [d for _ in c_pkgs for d in c_by_pkg[c_pkgs[rng.randrange(len(c_pkgs))]]]
        p_sample = [d for _ in p_pkgs for d in p_by_pkg[p_pkgs[rng.randrange(len(p_pkgs))]]]
        boots.append(_mean(c_sample) - _mean(p_sample))
    boots.sort()

    lo_idx = max(0, int((alpha / 2.0) * (len(boots) - 1)))
    hi_idx = min(len(boots) - 1, int((1.0 - alpha / 2.0) * (len(boots) - 1)))
    return ContaminationReport(
        did_estimate=round(point, 6),
        ci_low=round(boots[lo_idx], 6),
        ci_high=round(boots[hi_idx], 6),
        c_drop=round(c_drop, 6),
        p_drop=round(p_drop, 6),
        n_c=len(c_all),
        n_p=len(p_all),
    )
