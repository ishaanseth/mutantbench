"""Unit tests for statistical analysis (bootstrap, CS, DiD, router), export, and PyPI RSS."""

from __future__ import annotations

import json
from pathlib import Path

from mutantbench.analysis.bootstrap import (
    package_clustered_bootstrap_ci,
    paired_clustered_bootstrap_diff_ci,
)
from mutantbench.analysis.contamination import (
    ContaminationObservation,
    clustered_contamination_did,
)
from mutantbench.analysis.pareto import ModelPoint, analyze_executions_jsonl, pareto_frontier
from mutantbench.analysis.router import evaluate_cost_aware_router, extract_router_features
from mutantbench.analysis.sequential import anytime_valid_paired_cs
from mutantbench.discover.pypi import parse_pypi_rss_xml
from mutantbench.export.hf_dataset import build_hf_dataset_card, export_dataset_release
from mutantbench.export.leaderboard import export_leaderboard_from_analysis


def test_package_clustered_bootstrap_and_paired_diff_ci() -> None:
    records = [(f"pkg_{i}", 0.5 + 0.05 * (i % 5)) for i in range(25)]
    ci = package_clustered_bootstrap_ci(records, n_boot=500, seed=42)
    assert ci.low <= ci.mean <= ci.high
    assert 0.50 <= ci.mean <= 0.70

    pairs = [(f"pkg_{i}", 0.80, 0.55) for i in range(15)]
    diff_ci = paired_clustered_bootstrap_diff_ci(pairs, n_boot=500, seed=42)
    assert diff_ci.low > 0.20
    assert diff_ci.high < 0.30


def test_anytime_valid_confidence_sequence_stops_early_and_saves_api_calls() -> None:
    # Clearly separated models (A beats B by +0.35 on every task) -> stops well before n=200
    diffs_clear = [0.35 if i % 2 == 0 else 0.40 for i in range(200)]
    res = anytime_valid_paired_cs(diffs_clear, alpha=0.05, min_samples=10)
    assert res.winner == "A"
    assert res.stopped_at < 200
    assert res.api_calls_saved_fraction > 0.50
    assert res.final_cs[0] > 0.0

    # Zero-difference tie -> never falsely declares a winner
    diffs_tie = [0.05 if i % 2 == 0 else -0.05 for i in range(100)]
    res_tie = anytime_valid_paired_cs(diffs_tie, alpha=0.05, min_samples=10)
    assert res_tie.winner == "undecided"
    assert res_tie.api_calls_saved_fraction == 0.0


def test_clustered_contamination_did_detects_pre_cutoff_memorization() -> None:
    obs: list[ContaminationObservation] = []
    # Pre-cutoff Split C drops 0.25 under obfuscation; post-cutoff Split P drops only 0.05
    for i in range(10):
        obs.append(ContaminationObservation(f"old_{i}", "C", score_orig=0.85, score_obf=0.60))
        obs.append(ContaminationObservation(f"new_{i}", "P", score_orig=0.70, score_obf=0.65))
    report = clustered_contamination_did(obs, n_boot=500, seed=42)
    assert report.c_drop == 0.25
    assert report.p_drop == 0.05
    assert report.did_estimate == 0.20
    assert report.ci_low > 0.15


def test_cost_aware_router_achieves_savings_under_package_grouped_cv() -> None:
    # Simple tasks (low complexity): cheap model matches expensive model
    # Hard tasks (high complexity): expensive model wins by +0.30
    feats: list[list[float]] = []
    cheap_scores: list[float] = []
    exp_scores: list[float] = []
    pkgs: list[str] = []
    for i in range(30):
        hard = i >= 15
        feats.append([50.0, 12.0, 4.0, 5.0, 2.0] if hard else [10.0, 3.0, 2.0, 1.0, 0.0])
        cheap_scores.append(0.55 if hard else 0.88)
        exp_scores.append(0.90 if hard else 0.89)
        pkgs.append(f"pkg_{i % 6}")

    res = evaluate_cost_aware_router(
        task_features=feats,
        model_scores={"cheap": cheap_scores, "expensive": exp_scores},
        unit_costs={"cheap": 0.002, "expensive": 0.030},
        packages=pkgs,
        epsilon=0.03,
        n_folds=3,
    )
    assert res.best_single_model == "expensive"
    assert res.router_mean_score >= res.best_single_model_score - 0.02
    assert res.cost_savings_fraction >= 0.35

    sample_src = (
        "def f(a, b):\n    if a > 0:\n        for x in b:\n            return x\n    return 0\n"
    )
    fvec = extract_router_features(sample_src, "f")
    assert len(fvec) == 5
    assert fvec[2] == 2.0  # 2 params


def test_pareto_analysis_leaderboard_export_and_pypi_rss_parser(tmp_path: Path) -> None:
    pts = [
        ModelPoint("lite", 0.20, 0.65),
        ModelPoint("dominated", 0.50, 0.60),
        ModelPoint("mid", 0.70, 0.82),
        ModelPoint("top", 2.00, 0.90),
    ]
    front = pareto_frontier(pts)
    assert [p.model for p in front] == ["lite", "mid", "top"]

    exec_jsonl = tmp_path / "executions.jsonl"
    exec_jsonl.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "task_id": "pkg1==0.1:m.py:f",
                        "model": "gemini-3.1-flash-lite",
                        "valid": True,
                        "line_coverage": 0.92,
                        "raw_kill_rate": 0.68,
                    }
                ),
                json.dumps(
                    {
                        "task_id": "pkg2==0.1:m.py:g",
                        "model": "gemini-3.8-flash",
                        "valid": True,
                        "line_coverage": 0.95,
                        "raw_kill_rate": 0.84,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    report_path = tmp_path / "analysis_report.json"
    analyze_executions_jsonl(
        exec_jsonl,
        report_path,
        cost_per_model_task={"gemini-3.1-flash-lite": 0.002, "gemini-3.8-flash": 0.007},
        n_boot=200,
    )
    lb_out = tmp_path / "site" / "leaderboard.json"
    assert export_leaderboard_from_analysis(report_path, lb_out) == 2
    lb_rows = json.loads(lb_out.read_text(encoding="utf-8"))
    assert lb_rows[0]["model"] == "gemini-3.8-flash"
    assert lb_rows[0]["pareto"] is True
    assert lb_rows[0]["n_valid"] == 1
    assert lb_rows[0]["valid_line_coverage"] == 0.95
    assert (lb_out.parent / "analysis_summary.json").is_file()

    variants_path = tmp_path / "task_variants.json"
    variants_path.write_text(json.dumps([{"variant_id": "v1"}]), encoding="utf-8")
    rel = export_dataset_release(
        variants_path=variants_path,
        executions_jsonl_path=exec_jsonl,
        release_dir=tmp_path / "release",
    )
    assert Path(rel["variants_jsonl"]).is_file()
    assert Path(rel["executions_jsonl"]).is_file()

    rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss><channel>
      <item><title>freshpkg added to PyPI</title><link>https://pypi.org/project/freshpkg/</link></item>
      <item><title>second-pkg 0.1.0</title><link>https://pypi.org/project/second-pkg/0.1.0/</link></item>
    </channel></rss>"""
    assert parse_pypi_rss_xml(rss) == ["freshpkg", "second-pkg"]


def test_analyze_wires_generations_cost_did_sequential_cs_and_router(tmp_path: Path) -> None:
    variants: list[dict[str, object]] = []
    gens: list[dict[str, object]] = []
    execs: list[dict[str, object]] = []
    simple_src = "def f(a: int) -> int:\n    return a + 1\n"
    hard_src = (
        "def f(a: int, b: int) -> int:\n"
        "    total = 0\n"
        "    for i in range(a):\n"
        "        if i % 2 == 0 and b > 0:\n"
        "            total += i\n"
        "    return total\n"
    )
    gid = 0
    for idx in range(12):
        split = "C" if idx < 6 else "P"
        pkg = f"pkg_{split.lower()}_{idx}"
        tid = f"{pkg}==0.1.0:m.py:f"
        src = hard_src if idx % 2 == 0 else simple_src
        for obf in (False, True):
            vid = f"{tid}::{'obf' if obf else 'orig'}"
            variants.append(
                {
                    "variant_id": vid,
                    "task_id": tid,
                    "package": pkg,
                    "version": "0.1.0",
                    "split": "O" if obf else split,
                    "obfuscated": obf,
                    "module_relpath": "m.py",
                    "function_name": "fn_0" if obf else "f",
                    "original_function_name": "f",
                    "start_line": 1,
                    "end_line": 6,
                    "module_source": src,
                    "mutants_sampled": 10,
                }
            )
            for model, unit_cost in (("m_cheap", 0.002), ("m_strong", 0.020)):
                gid += 1
                gen_id = f"g-{gid}"
                gens.append(
                    {
                        "generation_id": gen_id,
                        "task_id": tid,
                        "variant_id": vid,
                        "model": model,
                        "cost_usd": unit_cost,
                    }
                )
                if model == "m_strong":
                    kill = 0.90 if not obf else (0.70 if split == "C" else 0.85)
                else:
                    kill = 0.50 if not obf else (0.35 if split == "C" else 0.45)
                execs.append(
                    {
                        "generation_id": gen_id,
                        "variant_id": vid,
                        "task_id": tid,
                        "model": model,
                        "valid": True,
                        "line_coverage": 0.95,
                        "raw_kill_rate": kill,
                        "sandbox_startup_ms": 120,
                    }
                )

    v_path = tmp_path / "task_variants.json"
    g_path = tmp_path / "generations.jsonl"
    e_path = tmp_path / "executions.jsonl"
    v_path.write_text(json.dumps(variants), encoding="utf-8")
    g_path.write_text("\n".join(json.dumps(r) for r in gens) + "\n", encoding="utf-8")
    e_path.write_text("\n".join(json.dumps(r) for r in execs) + "\n", encoding="utf-8")

    rep = analyze_executions_jsonl(
        e_path,
        tmp_path / "report.json",
        generations_jsonl_path=g_path,
        variants_manifest_path=v_path,
        n_boot=200,
    )
    by_m = {row["model"]: row for row in rep["leaderboard"]}
    assert by_m["m_cheap"]["cost_per_100_tasks_usd"] == 0.2
    assert by_m["m_strong"]["cost_per_100_tasks_usd"] == 2.0
    assert by_m["m_strong"]["contamination_did"] is not None
    assert by_m["m_strong"]["contamination_did"] > 0.10
    assert "m_cheap_vs_m_strong" in rep["sequential_comparisons"]
    assert rep["router"] is not None
    assert rep["runtime_stats"]["total_executions"] == len(execs)

    card = build_hf_dataset_card(repo_id="ishaanseth/mutantbench", analysis_report=rep)
    assert "config_name: executions" in card
    assert "config_name: variants" in card
    assert 'load_dataset("ishaanseth/mutantbench"' in card
    assert "`m_strong`" in card
