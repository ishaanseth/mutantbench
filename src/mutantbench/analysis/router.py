"""Cost-aware model router interface (LightGBM score predictors + epsilon rule, Day 11-12)."""

from __future__ import annotations


def select_cheapest_within_epsilon(
    predicted_scores: dict[str, float],
    unit_costs: dict[str, float],
    epsilon: float = 0.02,
) -> str:
    """Pick the cheapest model whose predicted score is within epsilon of the best model."""
    best_score = max(predicted_scores.values())
    eligible = [m for m, s in predicted_scores.items() if s >= best_score - epsilon]
    return min(eligible, key=lambda m: (unit_costs[m], -predicted_scores[m]))
