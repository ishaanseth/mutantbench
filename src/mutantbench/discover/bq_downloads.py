"""Guarded BigQuery PyPI download query with mandatory dry-run and maximum_bytes_billed."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

DEFAULT_MAX_BYTES_BILLED = 50_000_000_000  # 50 GB hard cap


class BigQueryGuardError(RuntimeError):
    """Raised when a BigQuery dry-run exceeds the configured maximum_bytes_billed cap."""


@dataclass(frozen=True)
class DownloadCandidate:
    package: str
    downloads: int


class BigQueryDryRunResult(Protocol):
    total_bytes_processed: int | None


class BigQueryClientLike(Protocol):
    def query(self, query: str, job_config: Any = None) -> Any: ...


def build_pypi_downloads_query(
    window_days: int = 7,
    limit: int = 500,
    min_downloads: int = 200,
) -> str:
    """Build a 7-day partition-restricted query over bigquery-public-data.pypi.file_downloads."""
    if not 1 <= window_days <= 14:
        raise ValueError("window_days must be between 1 and 14 to avoid large table scans")
    return f"""
SELECT
  file.project AS project,
  COUNT(*) AS downloads
FROM `bigquery-public-data.pypi.file_downloads`
WHERE DATE(timestamp) BETWEEN DATE_SUB(CURRENT_DATE(), INTERVAL {window_days} DAY)
  AND DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY)
GROUP BY project
HAVING downloads >= {int(min_downloads)}
ORDER BY downloads DESC
LIMIT {int(limit)}
""".strip()


def run_guarded_pypi_downloads_query(
    bq_client: BigQueryClientLike,
    *,
    window_days: int = 7,
    limit: int = 500,
    min_downloads: int = 200,
    max_bytes_billed: int = DEFAULT_MAX_BYTES_BILLED,
    job_config_factory: Any | None = None,
) -> tuple[list[DownloadCandidate], int]:
    """Run mandatory BigQuery dry-run byte check before executing the partition-restricted query."""
    sql = build_pypi_downloads_query(
        window_days=window_days,
        limit=limit,
        min_downloads=min_downloads,
    )
    factory: Any = job_config_factory
    if factory is None:
        from google.cloud import bigquery  # type: ignore[import-untyped]

        factory = bigquery.QueryJobConfig

    dry_cfg = factory(dry_run=True, use_query_cache=False)
    dry_job = bq_client.query(sql, job_config=dry_cfg)
    est_bytes = int(getattr(dry_job, "total_bytes_processed", 0) or 0)
    if est_bytes > max_bytes_billed:
        raise BigQueryGuardError(
            f"BigQuery dry-run estimated {est_bytes:,} bytes > cap {max_bytes_billed:,} bytes; "
            "aborting query before incurring charges."
        )

    exec_cfg = factory(
        dry_run=False,
        maximum_bytes_billed=max_bytes_billed,
    )
    rows = bq_client.query(sql, job_config=exec_cfg).result()
    candidates = [
        DownloadCandidate(package=str(r["project"]), downloads=int(r["downloads"])) for r in rows
    ]
    return candidates, est_bytes
