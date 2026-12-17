"""Cost-quality Pareto frontier and unified benchmark analysis report generator."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from mutantbench.analysis.bootstrap import package_clustered_bootstrap_ci
from mutantbench.analysis.contamination import (
    ContaminationObservation,
    clustered_contamination_did,
)
from mutantbench.analysis.router import evaluate_cost_aware_router, extract_router_features
from mutantbench.analysis.sequential import anytime_valid_paired_cs
from mutantbench.obfuscate.variants import TaskVariant, load_task_variants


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


def _percentile_int(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(pct * len(ordered)) - 1))
    return ordered[idx]


def analyze_executions_jsonl(
    executions_jsonl_path: Path,
    output_report_path: Path,
    *,
    cost_per_model_task: dict[str, float] | None = None,
    generations_jsonl_path: Path | None = None,
    variants_manifest_path: Path | None = None,
    mutant_results_jsonl_path: Path | None = None,
    n_boot: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """Aggregate executions.jsonl into clustered CIs, DiD, sequential CS, router, & Pareto front."""
    rows = [
        json.loads(ln)
        for ln in executions_jsonl_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]

    gen_to_variant: dict[str, str] = {}
    gen_costs_by_model: dict[str, list[float]] = defaultdict(list)
    if generations_jsonl_path is not None and generations_jsonl_path.is_file():
        for ln in generations_jsonl_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            grec = json.loads(ln)
            gid = str(grec.get("generation_id", ""))
            vid = str(grec.get("variant_id", ""))
            if gid and vid:
                gen_to_variant[gid] = vid
            m = str(grec.get("model", ""))
            if m and grec.get("cost_usd") is not None:
                gen_costs_by_model[m].append(float(grec["cost_usd"]))

    effective_costs: dict[str, float] = {
        m: (sum(vals) / len(vals)) for m, vals in gen_costs_by_model.items() if vals
    }
    if cost_per_model_task:
        effective_costs.update(cost_per_model_task)

    variants_by_id: dict[str, TaskVariant] = {}
    if variants_manifest_path is not None and variants_manifest_path.is_file():
        variants_by_id = {v.variant_id: v for v in load_task_variants(variants_manifest_path)}

    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    # model -> variant_id -> list[kill_rate]
    scores_by_model_variant: dict[str, dict[str, list[float]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in rows:
        model = str(row["model"])
        by_model[model].append(row)
        vid = str(
            row.get("variant_id") or gen_to_variant.get(str(row.get("generation_id", "")), "")
        )
        if vid:
            scores_by_model_variant[model][vid].append(float(row["raw_kill_rate"]))

    contamination_reports: dict[str, dict[str, Any]] = {}
    model_did_values: dict[str, float | None] = {}
    if variants_by_id:
        for model in sorted(by_model):
            vscores = scores_by_model_variant[model]
            obs: list[ContaminationObservation] = []
            task_ids_seen = {
                variants_by_id[vid].task_id for vid in vscores if vid in variants_by_id
            }
            for tid in sorted(task_ids_seen):
                orig_vid = f"{tid}::orig"
                obf_vid = f"{tid}::obf"
                if orig_vid in vscores and obf_vid in vscores and orig_vid in variants_by_id:
                    orig_v = variants_by_id[orig_vid]
                    s_orig = sum(vscores[orig_vid]) / len(vscores[orig_vid])
                    s_obf = sum(vscores[obf_vid]) / len(vscores[obf_vid])
                    obs.append(
                        ContaminationObservation(
                            package=orig_v.package,
                            split=orig_v.split,
                            score_orig=s_orig,
                            score_obf=s_obf,
                        )
                    )
            if obs:
                did_rep = clustered_contamination_did(obs, n_boot=n_boot, seed=seed)
                contamination_reports[model] = asdict(did_rep)
                model_did_values[model] = (
                    did_rep.did_estimate if (did_rep.n_c > 0 and did_rep.n_p > 0) else None
                )

    leaderboard: list[dict[str, Any]] = []
    pareto_inputs: list[ModelPoint] = []
    for model in sorted(by_model):
        mrows = by_model[model]
        pairs = [(str(r["task_id"]).split("==", 1)[0], float(r["raw_kill_rate"])) for r in mrows]
        ci = package_clustered_bootstrap_ci(pairs, n_boot=n_boot, seed=seed)
        line_cov = sum(float(r["line_coverage"]) for r in mrows) / len(mrows)
        val_rate = sum(1.0 for r in mrows if r.get("valid")) / len(mrows)
        cost_100 = round(effective_costs.get(model, 0.0) * 100.0, 4)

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
                "contamination_did": model_did_values.get(model),
                "cost_per_100_tasks_usd": cost_100,
            }
        )
        pareto_inputs.append(ModelPoint(model=model, cost_usd=cost_100, kill_rate=ci.mean))

    sequential_comparisons: dict[str, dict[str, Any]] = {}
    sorted_models = sorted(scores_by_model_variant)
    for i, m_a in enumerate(sorted_models):
        for m_b in sorted_models[i + 1 :]:
            shared = sorted(set(scores_by_model_variant[m_a]) & set(scores_by_model_variant[m_b]))
            if len(shared) >= 10:
                diffs = [
                    (sum(scores_by_model_variant[m_a][v]) / len(scores_by_model_variant[m_a][v]))
                    - (sum(scores_by_model_variant[m_b][v]) / len(scores_by_model_variant[m_b][v]))
                    for v in shared
                ]
                cs_res = anytime_valid_paired_cs(diffs, alpha=0.05, min_samples=10)
                sequential_comparisons[f"{m_a}_vs_{m_b}"] = asdict(cs_res)

    router_summary: dict[str, Any] | None = None
    if variants_by_id and len(sorted_models) >= 2:
        unobf_vids = [vid for vid, v in variants_by_id.items() if not v.obfuscated]
        if unobf_vids:
            eligible_models = [
                m
                for m in sorted_models
                if len(set(scores_by_model_variant[m]) & set(unobf_vids))
                >= max(1, int(0.8 * len(unobf_vids)))
            ]
            if len(eligible_models) >= 2:
                shared_unobf = sorted(
                    set.intersection(
                        *(
                            set(scores_by_model_variant[m]) & set(unobf_vids)
                            for m in eligible_models
                        )
                    )
                )
                if shared_unobf:
                    feats: list[list[float]] = []
                    pkgs: list[str] = []
                    m_scores: dict[str, list[float]] = {m: [] for m in eligible_models}
                    for vid in shared_unobf:
                        v = variants_by_id[vid]
                        try:
                            fvec = extract_router_features(v.module_source, v.function_name)
                        except ValueError:
                            continue
                        feats.append(fvec)
                        pkgs.append(v.package)
                        for m in eligible_models:
                            vals = scores_by_model_variant[m][vid]
                            m_scores[m].append(sum(vals) / len(vals))
                    if feats:
                        u_costs = {m: effective_costs.get(m, 0.001) for m in eligible_models}
                        router_rep = evaluate_cost_aware_router(
                            task_features=feats,
                            model_scores=m_scores,
                            unit_costs=u_costs,
                            packages=pkgs,
                            epsilon=0.02,
                        )
                        router_summary = asdict(router_rep)

    startup_ms = [
        int(r["sandbox_startup_ms"]) for r in rows if r.get("sandbox_startup_ms") is not None
    ]
    runtime_stats: dict[str, Any] = {
        "total_executions": len(rows),
        "valid_executions": sum(1 for r in rows if r.get("valid")),
        "p50_execution_ms": _percentile_int(startup_ms, 0.50),
        "p95_execution_ms": _percentile_int(startup_ms, 0.95),
    }
    if mutant_results_jsonl_path is not None and mutant_results_jsonl_path.is_file():
        op_counts: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "killed": 0})
        total_muts = 0
        for ln in mutant_results_jsonl_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            mrec = json.loads(ln)
            op = str(mrec.get("operator", "UNK"))
            op_counts[op]["total"] += 1
            if mrec.get("outcome") in ("killed", "timeout"):
                op_counts[op]["killed"] += 1
            total_muts += 1
        runtime_stats["total_mutants_graded"] = total_muts
        runtime_stats["operator_kill_rates"] = {
            op: round(c["killed"] / c["total"], 4) if c["total"] > 0 else 0.0
            for op, c in sorted(op_counts.items())
        }

    report: dict[str, Any] = {
        "leaderboard": sorted(leaderboard, key=lambda item: item["kill_rate"], reverse=True),
        "pareto_frontier": [asdict(pt) for pt in pareto_frontier(pareto_inputs)],
        "contamination": contamination_reports,
        "sequential_comparisons": sequential_comparisons,
        "router": router_summary,
        "runtime_stats": runtime_stats,
    }
    output_report_path.parent.mkdir(parents=True, exist_ok=True)
    output_report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
