"""BigQuery free load-job schema helpers (streaming inserts intentionally omitted)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"


def load_table_schema(table_name: str) -> list[dict[str, Any]]:
    path = SCHEMAS_DIR / f"{table_name}.json"
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(f"Expected JSON list schema in {path}")
    return data
