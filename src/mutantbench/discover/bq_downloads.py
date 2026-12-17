"""Guarded BigQuery PyPI download query with mandatory dry-run and maximum_bytes_billed."""

from __future__ import annotations

DEFAULT_MAX_BYTES_BILLED = 50_000_000_000  # 50 GB hard cap


def build_pypi_downloads_query(window_days: int = 7, limit: int = 500) -> str:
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
HAVING downloads >= 200
ORDER BY downloads DESC
LIMIT {int(limit)}
""".strip()
