"""Hugging Face dataset JSONL and optional Parquet release exporter."""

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


def export_dataset_release(
    *,
    variants_path: Path,
    executions_jsonl_path: Path,
    release_dir: Path,
) -> dict[str, str]:
    """Export JSONL (and Parquet if pyarrow is installed) artifacts for Hugging Face Hub."""
    release_dir.mkdir(parents=True, exist_ok=True)
    variants = json.loads(variants_path.read_text(encoding="utf-8"))
    executions = [
        json.loads(ln)
        for ln in executions_jsonl_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]

    v_jsonl = release_dir / "variants.jsonl"
    e_jsonl = release_dir / "executions.jsonl"
    write_jsonl_snapshot(variants, v_jsonl)
    write_jsonl_snapshot(executions, e_jsonl)
    out = {"variants_jsonl": str(v_jsonl), "executions_jsonl": str(e_jsonl)}

    try:
        import pyarrow as pa  # type: ignore[import-untyped]
        import pyarrow.parquet as pq  # type: ignore[import-untyped]

        if variants:
            v_pq = release_dir / "variants.parquet"
            pq.write_table(pa.Table.from_pylist(variants), v_pq)
            out["variants_parquet"] = str(v_pq)
        if executions:
            e_pq = release_dir / "executions.parquet"
            pq.write_table(pa.Table.from_pylist(executions), e_pq)
            out["executions_parquet"] = str(e_pq)
    except ImportError:
        pass

    return out
