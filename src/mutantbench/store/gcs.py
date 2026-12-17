"""GCS artifact URI helpers, LOCKED sentinel verification, and JSONL shard uploads."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def lock_sentinel_uri(bucket: str) -> str:
    return f"gs://{bucket}/control/LOCKED"


def results_jsonl_uri(bucket: str, run_id: str, shard: str) -> str:
    return f"gs://{bucket}/results/{run_id}/{shard}.jsonl"


def gcs_lock_exists(bucket: str, storage_client: Any | None = None) -> bool:
    """Return True if the kill-switch sentinel `gs://<bucket>/control/LOCKED` exists."""
    client = storage_client
    if client is None:
        from google.cloud import storage  # type: ignore[import-untyped]

        client = storage.Client()
    return bool(client.bucket(bucket).blob("control/LOCKED").exists())


def upload_jsonl_shard(
    bucket: str,
    object_name: str,
    local_path: Path,
    storage_client: Any | None = None,
) -> str:
    """Upload a local JSONL shard to GCS for subsequent free BigQuery load jobs."""
    client = storage_client
    if client is None:
        from google.cloud import storage  # type: ignore[import-untyped]

        client = storage.Client()
    blob = client.bucket(bucket).blob(object_name)
    blob.upload_from_filename(str(local_path), content_type="application/x-ndjson")
    return f"gs://{bucket}/{object_name}"
