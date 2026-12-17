"""GCS artifact URI helpers and LOCKED sentinel path conventions."""

from __future__ import annotations


def lock_sentinel_uri(bucket: str) -> str:
    return f"gs://{bucket}/control/LOCKED"


def results_jsonl_uri(bucket: str, run_id: str, shard: str) -> str:
    return f"gs://{bucket}/results/{run_id}/{shard}.jsonl"
