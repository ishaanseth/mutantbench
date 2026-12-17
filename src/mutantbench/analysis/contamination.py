"""Difference-in-differences contamination estimator (Split C vs Split P, Orig vs Obf)."""

from __future__ import annotations


def compute_contamination_did(
    *,
    c_orig: float,
    c_obf: float,
    p_orig: float,
    p_obf: float,
) -> float:
    """Compute Delta = (score_orig - score_obf)_C - (score_orig - score_obf)_P."""
    return (c_orig - c_obf) - (p_orig - p_obf)
