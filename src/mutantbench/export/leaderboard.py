"""Export static leaderboard JSON and analysis summary consumed by site/app.js."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class LeaderboardRow:
    model: str
    kill_rate: float
    ci_low: float
    ci_high: float
    line_coverage: float
    validity_rate: float
    contamination_did: float | None
    cost_per_100_tasks_usd: float
    base_model: str = ""
    is_thinking_variant: bool = False
    n_executions: int = 0
    n_valid: int = 0
    scope_label: str = ""
    thinking_level: str = "low"
    pareto: bool = False
    coverage_mutation_gap: float = 0.0
    valid_kill_rate: float = 0.0
    valid_ci_low: float = 0.0
    valid_ci_high: float = 0.0
    valid_line_coverage: float = 0.0
    valid_coverage_mutation_gap: float = 0.0
    contamination_ci_low: float | None = None
    contamination_ci_high: float | None = None
    contamination_c_drop: float | None = None
    contamination_p_drop: float | None = None
    contamination_n_c: int | None = None
    contamination_n_p: int | None = None


def write_leaderboard_json(rows: list[LeaderboardRow], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = [asdict(r) for r in sorted(rows, key=lambda r: r.kill_rate, reverse=True)]
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _opt_float(val: Any) -> float | None:
    return float(val) if val is not None else None


def _opt_int(val: Any) -> int | None:
    return int(val) if val is not None else None


def export_leaderboard_from_analysis(analysis_report_path: Path, output_path: Path) -> int:
    data: dict[str, Any] = json.loads(analysis_report_path.read_text(encoding="utf-8"))
    pareto_models = {str(pt["model"]) for pt in data.get("pareto_frontier", [])}
    contamination_map: dict[str, dict[str, Any]] = data.get("contamination", {})
    rows: list[LeaderboardRow] = []
    for item in data.get("leaderboard", []):
        model = str(item["model"])
        did_info = contamination_map.get(model, {})
        has_did = item.get("contamination_did") is not None
        kill_rate = float(item["kill_rate"])
        line_cov = float(item["line_coverage"])
        valid_kill = float(item.get("valid_kill_rate", 0.0))
        valid_cov = float(item.get("valid_line_coverage", 0.0))
        rows.append(
            LeaderboardRow(
                model=model,
                base_model=str(item.get("base_model") or model.split("@", 1)[0]),
                is_thinking_variant=bool(item.get("is_thinking_variant", "@" in model)),
                n_executions=int(item.get("n_executions", 0)),
                n_valid=int(item.get("n_valid", 0)),
                scope_label=str(item.get("scope_label", "")),
                thinking_level=str(item.get("thinking_level", "low")),
                pareto=bool(item.get("pareto", model in pareto_models)),
                kill_rate=kill_rate,
                ci_low=float(item["ci_low"]),
                ci_high=float(item["ci_high"]),
                line_coverage=line_cov,
                coverage_mutation_gap=float(
                    item.get("coverage_mutation_gap", round(line_cov - kill_rate, 6))
                ),
                validity_rate=float(item["validity_rate"]),
                valid_kill_rate=valid_kill,
                valid_ci_low=float(item.get("valid_ci_low", 0.0)),
                valid_ci_high=float(item.get("valid_ci_high", 0.0)),
                valid_line_coverage=valid_cov,
                valid_coverage_mutation_gap=float(
                    item.get("valid_coverage_mutation_gap", round(valid_cov - valid_kill, 6))
                ),
                contamination_did=_opt_float(item.get("contamination_did")),
                contamination_ci_low=(
                    _opt_float(item.get("contamination_ci_low", did_info.get("ci_low")))
                    if has_did
                    else None
                ),
                contamination_ci_high=(
                    _opt_float(item.get("contamination_ci_high", did_info.get("ci_high")))
                    if has_did
                    else None
                ),
                contamination_c_drop=(
                    _opt_float(item.get("contamination_c_drop", did_info.get("c_drop")))
                    if has_did
                    else None
                ),
                contamination_p_drop=(
                    _opt_float(item.get("contamination_p_drop", did_info.get("p_drop")))
                    if has_did
                    else None
                ),
                contamination_n_c=(
                    _opt_int(item.get("contamination_n_c", did_info.get("n_c")))
                    if has_did
                    else None
                ),
                contamination_n_p=(
                    _opt_int(item.get("contamination_n_p", did_info.get("n_p")))
                    if has_did
                    else None
                ),
                cost_per_100_tasks_usd=float(item["cost_per_100_tasks_usd"]),
            )
        )
    write_leaderboard_json(rows, output_path)

    exhaustive_study = data.get("exhaustive_study")
    if exhaustive_study is None:
        exhaustive_path = analysis_report_path.parent / "exhaustive_report.json"
        if exhaustive_path.is_file():
            exhaustive_study = json.loads(exhaustive_path.read_text(encoding="utf-8"))

    summary_payload: dict[str, Any] = {
        "corpus": data.get("corpus"),
        "pareto_frontier": data.get("pareto_frontier", []),
        "contamination": contamination_map,
        "sequential_comparisons": data.get("sequential_comparisons", {}),
        "router": data.get("router"),
        "thinking_scaling": data.get("thinking_scaling"),
        "exhaustive_study": exhaustive_study,
        "runtime_stats": data.get("runtime_stats", {}),
    }
    summary_path = output_path.parent / "analysis_summary.json"
    summary_path.write_text(json.dumps(summary_payload, indent=2) + "\n", encoding="utf-8")
    return len(rows)
