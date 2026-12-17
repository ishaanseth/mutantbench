"""Cost-quality Pareto frontier and unified benchmark analysis report generator."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from mutantbench.analysis.bootstrap import package_clustered_bootstrap_ci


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


def analyze_executions_jsonl(
    executions_jsonl_path: Path,
    output_report_path: Path,
    *,
    cost_per_model_task: dict[str, float] | None = None,
    n_boot: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """Aggregate executions.jsonl into per-model clustered CIs, coverage gap, and Pareto front."""
    rows = [
        json.loads(ln)
        for ln in executions_jsonl_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_model[str(row["model"])].append(row)

    costs = cost_per_model_task or {}
    leaderboard: list[dict[str, Any]] = []
    pareto_inputs: list[ModelPoint] = []

    for model in sorted(by_model):
        mrows = by_model[model]
        pairs = [(str(r["task_id"]).split("==", 1)[0], float(r["raw_kill_rate"])) for r in mrows]
        ci = package_clustered_bootstrap_ci(pairs, n_boot=n_boot, seed=seed)
        line_cov = sum(float(r["line_coverage"]) for r in mrows) / len(mrows)
        val_rate = sum(1.0 for r in mrows if r.get("valid")) / len(mrows)
        cost_100 = round(costs.get(model, 0.0) * 100.0, 4)

        leaderboard.append(
            {
                "model": model,
                "n_executions": len(mrows),
                "kill_rate": ci.mean,
                "ci_low": ci.low,
                "ci_high": ci.high,
                "line_coverage": round(line_cov, 6),
                "coverage_mutation_gap": round(line_cov - ci.mean, 6),
                "validity_rate": round(val_rate, 6),
                "contamination_did": None,
                "cost_per_100_tasks_usd": cost_100,
            }
        )
        pareto_inputs.append(ModelPoint(model=model, cost_usd=cost_100, kill_rate=ci.mean))

    report = {
        "leaderboard": sorted(leaderboard, key=lambda item: item["kill_rate"], reverse=True),
        "pareto_frontier": [asdict(pt) for pt in pareto_frontier(pareto_inputs)],
    }
    output_report_path.parent.mkdir(parents=True, exist_ok=True)
    output_report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
