"""Export static leaderboard JSON consumed by site/app.js."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path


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
