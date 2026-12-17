"""Cost-quality Pareto frontier computation (Day 11-12)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPoint:
    model: str
    cost_usd: float
    kill_rate: float


def pareto_frontier(points: list[ModelPoint]) -> list[ModelPoint]:
    """Return non-dominated points (lower cost, higher kill rate), sorted by cost ascending."""
    ordered = sorted(points, key=lambda p: (p.cost_usd, -p.kill_rate))
    frontier: list[ModelPoint] = []
    best_kill = -1.0
    for pt in ordered:
        if pt.kill_rate > best_kill:
            frontier.append(pt)
            best_kill = pt.kill_rate
    return frontier
