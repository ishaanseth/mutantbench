"""Export static leaderboard JSON consumed by site/app.js."""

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


def write_leaderboard_json(rows: list[LeaderboardRow], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = [asdict(r) for r in sorted(rows, key=lambda r: r.kill_rate, reverse=True)]
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def export_leaderboard_from_analysis(analysis_report_path: Path, output_path: Path) -> int:
    data: dict[str, Any] = json.loads(analysis_report_path.read_text(encoding="utf-8"))
    rows = [
        LeaderboardRow(
            model=str(item["model"]),
            kill_rate=float(item["kill_rate"]),
            ci_low=float(item["ci_low"]),
            ci_high=float(item["ci_high"]),
            line_coverage=float(item["line_coverage"]),
            validity_rate=float(item["validity_rate"]),
            contamination_did=(
                float(item["contamination_did"])
                if item.get("contamination_did") is not None
                else None
            ),
            cost_per_100_tasks_usd=float(item["cost_per_100_tasks_usd"]),
        )
        for item in data.get("leaderboard", [])
    ]
    write_leaderboard_json(rows, output_path)
    return len(rows)
