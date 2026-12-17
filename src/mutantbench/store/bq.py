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


def load_jsonl_to_bigquery(
    *,
    table_name: str,
    gcs_uri: str,
    project_id: str = "mutantbench-ishaanseth",
    dataset_id: str = "mutantbench",
    bq_client: Any | None = None,
    job_config_factory: Any | None = None,
) -> str:
    """Ingest newline-delimited JSON from GCS via a FREE BigQuery Load Job (never streaming)."""
    client = bq_client
    cfg_factory = job_config_factory
    if client is None or cfg_factory is None:
        from google.cloud import bigquery  # type: ignore[import-untyped]

        if client is None:
            client = bigquery.Client(project=project_id)
        if cfg_factory is None:
            cfg_factory = bigquery.LoadJobConfig

    table_id = f"{project_id}.{dataset_id}.{table_name}"
    job_config = cfg_factory(
        source_format="NEWLINE_DELIMITED_JSON",
        write_disposition="WRITE_APPEND",
        autodetect=False,
        ignore_unknown_values=True,
    )
    load_job = client.load_table_from_uri(gcs_uri, table_id, job_config=job_config)
    load_job.result()
    return str(getattr(load_job, "job_id", "load-job-ok"))
