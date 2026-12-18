#!/usr/bin/env bash
set -euo pipefail

# Turnkey end-to-end MutantBench execution orchestrator for GCP Cloud Shell.
# Respects CPUS_ALL_REGIONS=12 (launches at most 1 x c2d-highcpu-8 Spot VM at a time),
# verifies 0 running VMs / $0 idle cost between every stage, keeps Gemini spend <= $30.00,
# and uses free BigQuery load jobs only.

PROJECT="${GCP_PROJECT_ID:-mutantbench-ishaanseth}"
REGION="${GCP_REGION:-us-central1}"
ZONE="${GCP_ZONE:-us-central1-a}"
BUCKET="${MB_ARTIFACTS_BUCKET:-${PROJECT}-mb-artifacts}"
VERSION="${MB_DATASET_VERSION:-v1}"
TARGET_P="${MB_TARGET_P:-30}"
TARGET_C="${MB_TARGET_C:-12}"
SPOT_WORKERS="${MB_SPOT_WORKERS:-6}"

echo "==> Project: ${PROJECT} | Region/Zone: ${REGION}/${ZONE} | Bucket: gs://${BUCKET}"

# 0. Pre-flight safety checks
if gcloud storage ls "gs://${BUCKET}/control/LOCKED" >/dev/null 2>&1; then
  echo "ERROR: Control lock gs://${BUCKET}/control/LOCKED is present. Aborting." >&2
  exit 1
fi

RUNNING_VMS=$(gcloud compute instances list --project="${PROJECT}" \
  --filter="labels.app=mutantbench" --format="value(name)" | wc -l | tr -d ' ')
if [[ "${RUNNING_VMS}" != "0" ]]; then
  echo "ERROR: Found ${RUNNING_VMS} lingering mutantbench VMs. Clean up before starting." >&2
  exit 1
fi

# Resolve GEMINI_API_KEY from environment or Secret Manager (never echoed)
if [[ -z "${GEMINI_API_KEY:-}" ]]; then
  if gcloud secrets versions access latest --secret="mutantbench-gemini-api-key" \
      --project="${PROJECT}" >/dev/null 2>&1; then
    GEMINI_API_KEY="$(gcloud secrets versions access latest \
      --secret="mutantbench-gemini-api-key" --project="${PROJECT}")"
    export GEMINI_API_KEY
    echo "==> Loaded GEMINI_API_KEY from Secret Manager."
  else
    echo "ERROR: Set GEMINI_API_KEY in Cloud Shell first:" >&2
    echo '  export GEMINI_API_KEY="your-gemini-api-key"' >&2
    echo "  # Optional one-time Secret Manager upload:" >&2
    echo '  printf "%s" "$GEMINI_API_KEY" | gcloud secrets versions add mutantbench-gemini-api-key --data-file=-' >&2
    exit 1
  fi
fi

# Bootstrap uv + project virtualenv in Cloud Shell
export PATH="${HOME}/.local/bin:${PATH}"
if ! command -v uv >/dev/null 2>&1; then
  echo "==> Installing uv in Cloud Shell..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
uv sync --frozen || uv sync
MB=".venv/bin/mb"

verify_zero_idle_vms() {
  local leftover
  leftover=$(gcloud compute instances list --project="${PROJECT}" \
    --filter="labels.app=mutantbench" --format="value(name,zone)")
  if [[ -n "${leftover}" ]]; then
    echo "==> Cleaning up stopping/lingering Spot VMs..."
    while read -r vm_name vm_zone; do
      [[ -z "${vm_name}" ]] && continue
      gcloud compute instances delete "${vm_name}" --project="${PROJECT}" \
        --zone="${vm_zone}" --quiet || true
    done <<< "${leftover}"
  fi
  local final_count
  final_count=$(gcloud compute instances list --project="${PROJECT}" \
    --filter="labels.app=mutantbench" --format="value(name)" | wc -l | tr -d ' ')
  echo "==> Verified running mutantbench VMs: ${final_count} (\$0.00/hr idle)"
  if [[ "${final_count}" != "0" ]]; then
    echo "ERROR: Expected 0 running VMs after teardown, found ${final_count}." >&2
    exit 1
  fi
}

run_spot_job() {
  local job_id="$1"
  local job_mode="$2"
  local input_tar="$3"
  local vm_name="mb-spot-${job_id}"

  gcloud storage cp "${input_tar}" "gs://${BUCKET}/jobs/${job_id}/input.tar.gz"
  gcloud storage rm "gs://${BUCKET}/jobs/${job_id}/DONE.json" >/dev/null 2>&1 || true

  local template_name
  template_name=$(gcloud compute instance-templates list --project="${PROJECT}" \
    --filter="name~'^mb-worker-tmpl-'" --sort-by="~creationTimestamp" \
    --limit=1 --format="value(name)")
  if [[ -z "${template_name}" ]]; then
    echo "ERROR: No mb-worker-tmpl-* instance template found in ${PROJECT}." >&2
    exit 1
  fi

  echo "==> Launching 1 x c2d-highcpu-8 Spot VM (${vm_name}, 8/12 CPUS_ALL_REGIONS) for ${job_mode}..."
  gcloud compute instances create "${vm_name}" \
    --project="${PROJECT}" \
    --zone="${ZONE}" \
    --source-instance-template="${template_name}" \
    --metadata="mb_bucket=${BUCKET},mb_job_id=${job_id},mb_job_mode=${job_mode},mb_project_id=${PROJECT},mb_region=${REGION},mb_dataset_version=${VERSION},mb_workers=${SPOT_WORKERS}" \
    --metadata-from-file="startup-script=scripts/spot_worker_startup.sh"

  echo "==> Waiting for gs://${BUCKET}/jobs/${job_id}/DONE.json ..."
  while true; do
    if gcloud storage ls "gs://${BUCKET}/jobs/${job_id}/DONE.json" >/dev/null 2>&1; then
      break
    fi
    local vm_state
    vm_state=$(gcloud compute instances describe "${vm_name}" --project="${PROJECT}" \
      --zone="${ZONE}" --format="value(status)" 2>/dev/null || echo "DELETED")
    echo "    [$(date -u +%H:%M:%S)] VM=${vm_state} (polling every 20s)..."
    if [[ "${vm_state}" == "DELETED" || "${vm_state}" == "TERMINATED" ]]; then
      sleep 10
      break
    fi
    sleep 20
  done

  sleep 10
  verify_zero_idle_vms

  mkdir -p "data/jobs/${job_id}"
  gcloud storage cp "gs://${BUCKET}/jobs/${job_id}/DONE.json" "data/jobs/${job_id}/DONE.json" || true
  gcloud storage cp "gs://${BUCKET}/jobs/${job_id}/worker.log" "data/jobs/${job_id}/worker.log" || true
  cat "data/jobs/${job_id}/DONE.json" || true

  local st
  st=$(jq -r '.status // "missing"' "data/jobs/${job_id}/DONE.json" 2>/dev/null || echo "missing")
  if [[ "${st}" != "succeeded" ]]; then
    echo "ERROR: Spot job ${job_id} ended with status='${st}'. Tail of worker.log:" >&2
    tail -n 60 "data/jobs/${job_id}/worker.log" >&2 || true
    exit 1
  fi

  gcloud storage cp "gs://${BUCKET}/jobs/${job_id}/output.tar.gz" "data/jobs/${job_id}/output.tar.gz"
  tar -xzf "data/jobs/${job_id}/output.tar.gz" -C .
}

# 1. Stage 1: BigQuery Split P + Curated Split C Discovery & Snapshots ($0 BQ free tier)
echo "==> [Stage 1/6] Discovering Split P (post-2026-12-01) and Split C (pre-2024-01-31)..."
bash scripts/discover_post_cutoff_bq.sh data/manifests/bq_post_cutoff_candidates.json
"${MB}" discover \
  --candidates-file data/manifests/bq_post_cutoff_candidates.json \
  --split P --target-packages "${TARGET_P}" \
  --output data/manifests/packages_P.json
"${MB}" discover \
  --candidates-file eval/configs/split_c_candidates.txt \
  --split C --target-packages "${TARGET_C}" \
  --output data/manifests/packages_C.json

jq -s '.[0] + .[1]' data/manifests/packages_P.json data/manifests/packages_C.json \
  > data/manifests/packages_all.json

"${MB}" snapshot \
  --manifest data/manifests/packages_all.json \
  --output-dir data/snapshots \
  --gcs-bucket "${BUCKET}"

# 2. Stage 2: Build hash-pinned layered mb-envs + mb-worker images in Cloud Build
echo "==> [Stage 2/6] Compiling Linux hash-pinned locks and running Cloud Build..."
"${MB}" build-envs \
  --snapshot-manifest data/snapshots/snapshot_manifest.json \
  --locks-dir data/envs/locks \
  --project-id "${PROJECT}" \
  --dataset-version "${VERSION}" \
  --cloudbuild-out data/envs/cloudbuild.envs.yaml \
  --compile-online

gcloud builds submit \
  --project="${PROJECT}" \
  --region="${REGION}" \
  --config=data/envs/cloudbuild.envs.yaml .

# 3. Stage 3: Offload mb select + mb variants to ephemeral 1 x c2d-highcpu-8 Spot VM
echo "==> [Stage 3/6] Running task selection & Split O obfuscation on ephemeral Spot VM..."
mkdir -p data/jobs
tar -czf data/jobs/select_input.tar.gz data/snapshots
run_spot_job "select-${VERSION}" "select" data/jobs/select_input.tar.gz

# 4. Stage 4: Pilot calibration + Guarded Batch API Sweep (<= $30.00 hard cap)
echo "==> [Stage 4/6] Running pilot calibration and prefix-sorted Gemini Batch API sweep..."
if [[ ! -f data/pilot/pilot_calibration.json ]]; then
  "${MB}" pilot --live \
    --variants-manifest data/variants/task_variants.json \
    --snapshot-manifest data/snapshots/snapshot_manifest.json \
    --output-dir data/pilot \
    --max-tasks-per-model 10
fi

mkdir -p data/batches
: > data/batches/all_generations.jsonl

SWEEP_MODELS=("gemini-3.8-flash" "gemini-3.1-flash-lite" "gemini-4-hydrogen" "gemini-4-neon")
HEADROOM=$("${MB}" budget status | jq -r '.headroom_usd')
if awk "BEGIN {exit !(${HEADROOM} >= 22.0)}"; then
  SWEEP_MODELS+=("gemini-4-carbon")
fi

declare -A JOB_NAMES
declare -A JOB_CALL_IDS

for MODEL in "${SWEEP_MODELS[@]}"; do
  echo "==> Preparing & submitting Batch API job for ${MODEL}..."
  GEN_JSON=$("${MB}" generate \
    --variants-manifest data/variants/task_variants.json \
    --snapshot-manifest data/snapshots/snapshot_manifest.json \
    --model "${MODEL}" \
    --split PANEL \
    --output-dir data/batches \
    --pilot-calibration data/pilot/pilot_calibration.json)
  echo "${GEN_JSON}"
  JSONL_PATH=$(echo "${GEN_JSON}" | jq -r '.jsonl_path')
  PROJ_USD=$(echo "${GEN_JSON}" | jq -r '.projected_usd')

  SUB_JSON=$("${MB}" batch-submit \
    --jsonl-path "${JSONL_PATH}" \
    --model "${MODEL}" \
    --split PANEL \
    --projected-usd "${PROJ_USD}")
  echo "${SUB_JSON}"
  JOB_NAMES["${MODEL}"]=$(echo "${SUB_JSON}" | jq -r '.job_name')
  JOB_CALL_IDS["${MODEL}"]=$(echo "${SUB_JSON}" | jq -r '.call_id')
done

for MODEL in "${SWEEP_MODELS[@]}"; do
  echo "==> Polling & collecting Batch API results for ${MODEL} (${JOB_NAMES[${MODEL}]})..."
  "${MB}" batch-collect \
    --job-name "${JOB_NAMES[${MODEL}]}" \
    --model "${MODEL}" \
    --reservation-call-id "${JOB_CALL_IDS[${MODEL}]}" \
    --output-generations data/batches/all_generations.jsonl \
    --wait \
    --poll-interval 30
done

echo "==> Post-sweep Gemini ledger status:"
"${MB}" budget status

# 5. Stage 5: Offload full mutation grading to ephemeral 1 x c2d-highcpu-8 Spot VM
echo "==> [Stage 5/6] Grading all generated suites on ephemeral Spot VM (6 parallel sandboxes)..."
tar -czf data/jobs/execute_input.tar.gz \
  data/snapshots data/variants data/batches/all_generations.jsonl
run_spot_job "execute-${VERSION}" "execute" data/jobs/execute_input.tar.gz

# Free BigQuery load jobs (zero streaming insert cost)
echo "==> Loading generations, executions, and mutant_results into BigQuery (free load jobs)..."
gcloud storage cp data/batches/all_generations.jsonl \
  "gs://${BUCKET}/jobs/execute-${VERSION}/generations.jsonl"
bq --project_id="${PROJECT}" load --source_format=NEWLINE_DELIMITED_JSON --ignore_unknown_values \
  "${PROJECT}:mutantbench.generations" "gs://${BUCKET}/jobs/execute-${VERSION}/generations.jsonl"
bq --project_id="${PROJECT}" load --source_format=NEWLINE_DELIMITED_JSON --ignore_unknown_values \
  "${PROJECT}:mutantbench.executions" "gs://${BUCKET}/jobs/execute-${VERSION}/executions.jsonl"
bq --project_id="${PROJECT}" load --source_format=NEWLINE_DELIMITED_JSON --ignore_unknown_values \
  "${PROJECT}:mutantbench.mutant_results" "gs://${BUCKET}/jobs/execute-${VERSION}/mutant_results.jsonl"

# 6. Stage 6: Statistical analysis, router CV, Pareto frontier, and static/HF export
echo "==> [Stage 6/6] Running statistical analysis & exporting leaderboard + HF dataset..."
"${MB}" analyze \
  --executions-jsonl data/results/executions.jsonl \
  --generations-jsonl data/batches/all_generations.jsonl \
  --variants-manifest data/variants/task_variants.json \
  --mutant-results-jsonl data/results/mutant_results.jsonl \
  --output-report data/analysis/analysis_report.json

"${MB}" export \
  --analysis-report data/analysis/analysis_report.json \
  --variants-manifest data/variants/task_variants.json \
  --executions-jsonl data/results/executions.jsonl \
  --site-dir site \
  --release-dir data/release

gcloud storage cp data/analysis/analysis_report.json "gs://${BUCKET}/final-${VERSION}/analysis_report.json"
gcloud storage cp site/leaderboard.json "gs://${BUCKET}/final-${VERSION}/leaderboard.json"
gcloud storage cp data/ledger.sqlite3 "gs://${BUCKET}/final-${VERSION}/ledger.sqlite3"
gcloud storage cp -r data/release "gs://${BUCKET}/final-${VERSION}/release"

verify_zero_idle_vms
echo "==> DONE! Final Gemini spend:"
"${MB}" budget status
echo "==> Final leaderboard (site/leaderboard.json):"
cat site/leaderboard.json
