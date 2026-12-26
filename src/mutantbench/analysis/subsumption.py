"""Dynamic mutant subsumption graph, minimal dominator set, and SOM fault-masking analysis."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any


def _spearman_rho(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0

    def _ranks(vals: list[float]) -> list[float]:
        indexed = sorted(enumerate(vals), key=lambda p: p[1])
        ranks = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
                j += 1
            avg_r = (i + j) / 2.0 + 1.0
            for k in range(i, j + 1):
                ranks[indexed[k][0]] = avg_r
            i = j + 1
        return ranks

    rx = _ranks(xs)
    ry = _ranks(ys)
    return _pearson_r(rx, ry)


def _pearson_r(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0.0 or dy == 0.0:
        return 0.0
    return round(num / (dx * dy), 6)


def compute_function_dominators(kill_sets: dict[str, set[str]]) -> tuple[int, int, int]:
    """Compute (total_foms, killed_foms, minimal_dominator_foms) for one function.

    Mutant `a` dynamically subsumes `b` iff `killers(a)` is non-empty and a subset of `killers(b)`.
    Indistinguishable mutants (identical kill sets) collapse into one equivalence class;
    a class is a minimal dominator iff no other class has a strict subset of killers.
    """
    total = len(kill_sets)
    non_empty: dict[frozenset[str], list[str]] = defaultdict(list)
    for mid, killers in kill_sets.items():
        if killers:
            non_empty[frozenset(killers)].append(mid)

    killed = sum(len(v) for v in non_empty.values())
    if not non_empty:
        return total, 0, 0

    classes = list(non_empty.keys())
    dominators = 0
    for idx, cls_a in enumerate(classes):
        is_dominated = False
        for jdx, cls_b in enumerate(classes):
            if idx != jdx and cls_b < cls_a:
                is_dominated = True
                break
        if not is_dominated:
            dominators += 1
    return total, killed, dominators


def analyze_exhaustive_shards(
    shard_paths: list[Path],
    *,
    sampled_executions_jsonl: Path | None = None,
    output_report_path: Path | None = None,
) -> dict[str, Any]:
    """Aggregate exhaustive FOM + SOM shard JSONLs into subsumption, masking, & fidelity metrics."""
    # variant_id -> mutant_id -> set[generation_id] that killed it
    fom_killers: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    fom_operator: dict[tuple[str, str], str] = {}
    # (variant_id, generation_id) -> mutant_id -> killed(bool)
    fom_outcome_by_suite: dict[tuple[str, str], dict[str, bool]] = defaultdict(dict)
    som_records: list[tuple[str, str, str, str, list[str], bool]] = []

    # Per-model FOM & SOM suite-level kill rates
    model_fom_counts: dict[str, dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: {"killed": 0, "total": 0})
    )
    model_som_counts: dict[str, dict[str, dict[str, int]]] = defaultdict(
        lambda: defaultdict(lambda: {"killed": 0, "total": 0})
    )

    total_execs = 0
    total_fom_execs = 0
    total_som_execs = 0
    total_som_killed = 0

    for spath in sorted(shard_paths):
        if not spath.is_file():
            continue
        with spath.open(encoding="utf-8") as fh:
            for ln in fh:
                if not ln.strip():
                    continue
                rec = json.loads(ln)
                vid = str(rec["variant_id"])
                gid = str(rec["generation_id"])
                model = str(rec["model"])
                mid = str(rec["mutant_id"])
                order = int(rec.get("order", 1))
                op = str(rec.get("operator", "UNK"))
                killed = rec.get("outcome") in ("killed", "timeout")
                total_execs += 1

                if order == 1:
                    total_fom_execs += 1
                    fom_operator[(vid, mid)] = op
                    fom_killers[vid].setdefault(mid, set())
                    if killed:
                        fom_killers[vid][mid].add(gid)
                    fom_outcome_by_suite[(vid, gid)][mid] = killed
                    c = model_fom_counts[model][gid]
                    c["total"] += 1
                    if killed:
                        c["killed"] += 1
                else:
                    total_som_execs += 1
                    if killed:
                        total_som_killed += 1
                    parents = [str(p) for p in rec.get("parent_ids", [])]
                    som_records.append((vid, gid, model, op, parents, killed))
                    c = model_som_counts[model][gid]
                    c["total"] += 1
                    if killed:
                        c["killed"] += 1

    # Subsumption graph & empirical equivalent-mutant upper bound across all functions
    total_unique_foms = 0
    total_killed_foms = 0
    total_dominators = 0
    op_equiv_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "unkilled": 0})
    for vid, kmap in fom_killers.items():
        tot, kld, dom = compute_function_dominators(kmap)
        total_unique_foms += tot
        total_killed_foms += kld
        total_dominators += dom
        for mid, killers in kmap.items():
            op = fom_operator.get((vid, mid), "UNK")
            op_equiv_stats[op]["total"] += 1
            if not killers:
                op_equiv_stats[op]["unkilled"] += 1

    # Second-order fault masking: both parent FOMs killed by suite, yet coupled SOM survived
    som_both_parents_killed = 0
    som_masked = 0
    for vid, gid, _model, _op, parents, som_killed in som_records:
        if len(parents) == 2:
            fmap = fom_outcome_by_suite.get((vid, gid), {})
            if fmap.get(parents[0]) is True and fmap.get(parents[1]) is True:
                som_both_parents_killed += 1
                if not som_killed:
                    som_masked += 1

    # Per-model sampled vs exhaustive FOM kill rate (over valid suites)
    sampled_valid_by_model: dict[str, list[float]] = defaultdict(list)
    if sampled_executions_jsonl is not None and sampled_executions_jsonl.is_file():
        with sampled_executions_jsonl.open(encoding="utf-8") as efh:
            for ln in efh:
                if not ln.strip():
                    continue
                er = json.loads(ln)
                if er.get("valid") and not str(er.get("variant_id", "")).endswith("::obf"):
                    sampled_valid_by_model[str(er["model"])].append(float(er["raw_kill_rate"]))

    per_model_rows: list[dict[str, Any]] = []
    xs_sampled: list[float] = []
    ys_exhaustive: list[float] = []
    for model in sorted(model_fom_counts):
        f_suites = model_fom_counts[model]
        ex_fom_rate = (
            sum(c["killed"] / c["total"] for c in f_suites.values() if c["total"] > 0)
            / len(f_suites)
            if f_suites
            else 0.0
        )
        s_suites = model_som_counts.get(model, {})
        ex_som_rate = (
            sum(c["killed"] / c["total"] for c in s_suites.values() if c["total"] > 0)
            / len(s_suites)
            if s_suites
            else 0.0
        )
        samp_vals = sampled_valid_by_model.get(model, [])
        samp_rate = (sum(samp_vals) / len(samp_vals)) if samp_vals else None
        if samp_rate is not None:
            xs_sampled.append(samp_rate)
            ys_exhaustive.append(ex_fom_rate)
        per_model_rows.append(
            {
                "model": model,
                "n_valid_suites": len(f_suites),
                "sampled_valid_kill_rate": round(samp_rate, 6) if samp_rate is not None else None,
                "exhaustive_fom_kill_rate": round(ex_fom_rate, 6),
                "second_order_kill_rate": round(ex_som_rate, 6),
                "delta_exhaustive_minus_sampled": (
                    round(ex_fom_rate - samp_rate, 6) if samp_rate is not None else None
                ),
            }
        )

    mae = (
        round(
            sum(abs(x - y) for x, y in zip(xs_sampled, ys_exhaustive, strict=True))
            / len(xs_sampled),
            6,
        )
        if xs_sampled
        else 0.0
    )

    report: dict[str, Any] = {
        "functions_evaluated": len(fom_killers),
        "total_mutant_executions": total_execs,
        "total_fom_executions": total_fom_execs,
        "total_som_executions": total_som_execs,
        "unique_foms_total": total_unique_foms,
        "unique_foms_killed": total_killed_foms,
        "minimal_dominators_total": total_dominators,
        "dominator_ratio": (
            round(total_dominators / total_killed_foms, 4) if total_killed_foms > 0 else 0.0
        ),
        "equivalent_mutant_upper_bound": (
            round((total_unique_foms - total_killed_foms) / total_unique_foms, 4)
            if total_unique_foms > 0
            else 0.0
        ),
        "som_overall_kill_rate": (
            round(total_som_killed / total_som_execs, 4) if total_som_execs > 0 else 0.0
        ),
        "som_both_parents_killed_pairs": som_both_parents_killed,
        "som_masked_pairs": som_masked,
        "som_fault_masking_rate": (
            round(som_masked / som_both_parents_killed, 4) if som_both_parents_killed > 0 else 0.0
        ),
        "sampled_vs_exhaustive_spearman_rho": _spearman_rho(xs_sampled, ys_exhaustive),
        "sampled_vs_exhaustive_pearson_r": _pearson_r(xs_sampled, ys_exhaustive),
        "sampled_vs_exhaustive_mae": mae,
        "operator_equivalent_bounds": {
            op: {
                "total_foms": st["total"],
                "unkilled_foms": st["unkilled"],
                "equiv_upper_bound": (
                    round(st["unkilled"] / st["total"], 4) if st["total"] > 0 else 0.0
                ),
            }
            for op, st in sorted(op_equiv_stats.items())
        },
        "per_model": sorted(
            per_model_rows, key=lambda r: r["exhaustive_fom_kill_rate"], reverse=True
        ),
    }
    if output_report_path is not None:
        output_report_path.parent.mkdir(parents=True, exist_ok=True)
        output_report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
