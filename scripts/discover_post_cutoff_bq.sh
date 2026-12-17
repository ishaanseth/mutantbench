#!/usr/bin/env bash
set -euo pipefail

# Discover substantive pure-Python PyPI packages first uploaded after 2026-12-01
# using BigQuery public metadata (dry-run guarded <= 15 GB; $0 inside 1 TB/mo free tier).
PROJECT="${GCP_PROJECT_ID:-mutantbench-ishaanseth}"
CUTOFF="${MB_CUTOFF_DATE:-2026-12-01}"
LIMIT="${MB_CANDIDATE_LIMIT:-400}"
MAX_BYTES="${MB_BQ_MAX_BYTES:-15000000000}"
OUT_FILE="${1:-data/manifests/bq_post_cutoff_candidates.json}"

mkdir -p "$(dirname "${OUT_FILE}")"

# Omit requires_dist here (mb discover screens requires_dist via free PyPI JSON API)
# to cut BigQuery scanned bytes by >50%, and require sdist size in [8 KB, 2 MB] so
# selected candidates are real multi-function libraries rather than empty stub uploads.
SQL=$(cat <<EOF
WITH first_uploads AS (
  SELECT
    LOWER(name) AS package,
    MIN(DATE(upload_time)) AS first_release_date,
    LOGICAL_OR(packagetype = 'bdist_wheel' AND ENDS_WITH(filename, 'py3-none-any.whl')) AS has_pure_wheel,
    LOGICAL_OR(packagetype = 'sdist') AS has_sdist,
    MAX(IF(packagetype = 'sdist', size, 0)) AS max_sdist_bytes
  FROM \`bigquery-public-data.pypi.distribution_metadata\`
  GROUP BY package
)
SELECT
  package,
  0 AS downloads
FROM first_uploads
WHERE first_release_date > DATE('${CUTOFF}')
  AND has_pure_wheel
  AND has_sdist
  AND max_sdist_bytes BETWEEN 8000 AND 2000000
ORDER BY first_release_date DESC, max_sdist_bytes DESC, package ASC
LIMIT ${LIMIT}
EOF
)

echo "==> Running mandatory BigQuery dry-run byte check (cap: ${MAX_BYTES} bytes)..."
DRY_BYTES=$(bq --project_id="${PROJECT}" query --use_legacy_sql=false --dry_run --format=json "${SQL}" \
  | jq -r '.statistics.totalBytesProcessed // 0')
echo "==> Dry-run estimated bytes processed: ${DRY_BYTES}"

if (( DRY_BYTES > MAX_BYTES )); then
  echo "ERROR: Dry-run bytes (${DRY_BYTES}) exceeds cap (${MAX_BYTES}). Aborting." >&2
  exit 1
fi

echo "==> Executing guarded BigQuery query -> ${OUT_FILE}"
bq --project_id="${PROJECT}" query \
  --use_legacy_sql=false \
  --maximum_bytes_billed="${MAX_BYTES}" \
  --max_rows="${LIMIT}" \
  --format=json \
  "${SQL}" > "${OUT_FILE}"

echo "==> Wrote $(jq length "${OUT_FILE}") post-${CUTOFF} pure-Python candidates to ${OUT_FILE}"
