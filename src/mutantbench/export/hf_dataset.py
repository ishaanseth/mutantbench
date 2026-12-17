"""Hugging Face dataset Parquet export helpers (Day 13-14)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def write_jsonl_snapshot(records: list[dict[str, Any]], output_path: Path) -> int:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")
    return len(records)
