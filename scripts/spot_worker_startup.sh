#!/usr/bin/env bash
set -euo pipefail

# Ephemeral Container-Optimized OS (COS) Spot VM startup script.
# Zero external IP / zero Cloud NAT: uses Private Google Access for GCS + Artifact Registry.
# ALWAYS powers off on exit so instance_termination_action=DELETE removes VM + disk cleanly.

LOG_FILE="/var/lib/docker/mb_work/worker.log"
mkdir -p /var/lib/docker/mb_work/tmp /var/lib/docker/mb_home
exec > >(tee -a "${LOG_FILE}") 2>&1

META_BASE="http://metadata.google.internal/computeMetadata/v1/instance/attributes"
meta() {
  curl -sf -H "Metadata-Flavor: Google" "${META_BASE}/$1" 2>/dev/null || echo "${2:-}"
}

BUCKET="$(meta mb_bucket mutantbench-ishaanseth-mb-artifacts)"
JOB_ID="$(meta mb_job_id job-unset)"
JOB_MODE="$(meta mb_job_mode execute)"
PROJECT_ID="$(meta mb_project_id mutantbench-ishaanseth)"
REGION="$(meta mb_region us-central1)"
VERSION="$(meta mb_dataset_version v1)"
WORKERS="$(meta mb_workers 6)"

STATUS="failed"
ACTIVE_RUNTIME="runc"
START_EPOCH="$(date -u +%s)"

upload_gcs_file() {
  local local_path="$1"
  local obj_path="$2"
  local token
  token="$(curl -sf -H "Metadata-Flavor: Google" \
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token" \
    | sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p')"
  local encoded
  encoded="$(printf '%s' "${obj_path}" | sed 's|/|%2F|g')"
  curl -sf -X POST \
    -H "Authorization: Bearer ${token}" \
    -H "Content-Type: application/octet-stream" \
    --data-binary "@${local_path}" \
    "https://storage.googleapis.com/upload/storage/v1/b/${BUCKET}/o?uploadType=media&name=${encoded}" \
    >/dev/null || true
}

finish_and_poweroff() {
  local end_epoch
  end_epoch="$(date -u +%s)"
  local elapsed=$((end_epoch - START_EPOCH))
  cat > /var/lib/docker/mb_work/DONE.json <<EOF
{
  "job_id": "${JOB_ID}",
  "mode": "${JOB_MODE}",
  "status": "${STATUS}",
  "runtime": "${ACTIVE_RUNTIME}",
  "workers": ${WORKERS},
  "elapsed_seconds": ${elapsed},
  "finished_at_utc": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
EOF
  upload_gcs_file "${LOG_FILE}" "jobs/${JOB_ID}/worker.log"
  upload_gcs_file "/var/lib/docker/mb_work/DONE.json" "jobs/${JOB_ID}/DONE.json"
  sync
  echo "==> Job ${JOB_ID} finished (${STATUS}, ${elapsed}s). Powering off Spot VM for DELETE..."
  sudo poweroff || poweroff || true
}
trap finish_and_poweroff EXIT

echo "==> Starting MutantBench COS Spot worker: job=${JOB_ID} mode=${JOB_MODE} version=${VERSION} workers=${WORKERS}"

# Check LOCKED sentinel before doing any work
TOKEN="$(curl -sf -H "Metadata-Flavor: Google" \
  "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token" \
  | sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p')"
if curl -sf -H "Authorization: Bearer ${TOKEN}" \
  "https://storage.googleapis.com/storage/v1/b/${BUCKET}/o/control%2FLOCKED" >/dev/null 2>&1; then
  echo "LOCKED sentinel detected in gs://${BUCKET}/control/LOCKED; aborting immediately."
  STATUS="locked"
  exit 0
fi

# Authenticate Docker against Artifact Registry via COS built-in docker-credential-gcr
export HOME="/var/lib/docker/mb_home"
docker-credential-gcr configure-docker --registries="${REGION}-docker.pkg.dev"

ENVS_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/mutantbench/mb-envs:${VERSION}"
WORKER_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/mutantbench/mb-worker:${VERSION}"

echo "==> Pulling ${ENVS_IMAGE} and ${WORKER_IMAGE} over Private Google Access..."
docker pull "${ENVS_IMAGE}"
docker tag "${ENVS_IMAGE}" "mb-envs:active"
docker pull "${WORKER_IMAGE}"

# Attempt gVisor runsc install over Private Google Access (storage.googleapis.com)
echo "==> Attempting gVisor runsc setup on exec-remounted /var/lib/mb_bin..."
if mkdir -p /var/lib/mb_bin \
  && mount --bind /var/lib/mb_bin /var/lib/mb_bin \
  && mount -o remount,exec /var/lib/mb_bin \
  && curl -sfL "https://storage.googleapis.com/gvisor/releases/release/latest/x86_64/runsc" -o /var/lib/mb_bin/runsc \
  && chmod 0755 /var/lib/mb_bin/runsc \
  && /var/lib/mb_bin/runsc --version; then
  cat > /etc/docker/daemon.json <<'JSON'
{
  "runtimes": {
    "runsc": {
      "path": "/var/lib/mb_bin/runsc"
    }
  }
}
JSON
  systemctl restart docker
  if docker run --rm --runtime=runsc --network=none --read-only mb-envs:active python -c "print('runsc-ok')"; then
    ACTIVE_RUNTIME="runsc"
    echo "==> Verified gVisor runsc runtime!"
  else
    echo "==> runsc smoke test failed; falling back to hardened runc."
    ACTIVE_RUNTIME="runc"
  fi
else
  echo "==> gVisor setup unavailable on this COS host; using hardened runc."
  ACTIVE_RUNTIME="runc"
fi

WORK="/var/lib/docker/mb_work/run"
mkdir -p "${WORK}"

echo "==> Downloading gs://${BUCKET}/jobs/${JOB_ID}/input.tar.gz ..."
curl -sfL -H "Authorization: Bearer ${TOKEN}" \
  "https://storage.googleapis.com/storage/v1/b/${BUCKET}/o/jobs%2F${JOB_ID}%2Finput.tar.gz?alt=media" \
  -o "${WORK}/input.tar.gz"
tar -xzf "${WORK}/input.tar.gz" -C "${WORK}"

# Rewrite snapshot_manifest.json extracted_dir paths relative to ${WORK}
docker run --rm \
  -v /var/lib/docker/mb_work:/var/lib/docker/mb_work \
  -w "${WORK}" \
  --entrypoint python \
  "${WORKER_IMAGE}" -c "
import json
from pathlib import Path
mf = Path('data/snapshots/snapshot_manifest.json')
if mf.is_file():
    rows = json.loads(mf.read_text(encoding='utf-8'))
    for r in rows:
        p = str(r['extracted_dir']).replace('\\\\', '/')
        idx = p.find('data/snapshots/')
        if idx >= 0:
            r['extracted_dir'] = str(Path.cwd() / p[idx:])
    mf.write_text(json.dumps(rows, indent=2) + '\n', encoding='utf-8')
"

if [[ "${JOB_MODE}" == "select" ]]; then
  echo "==> Running mb select + mb variants inside Docker (${ACTIVE_RUNTIME}, workers=${WORKERS})..."
  docker run --rm \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v /var/lib/docker/mb_work:/var/lib/docker/mb_work \
    -w "${WORK}" \
    -e TMPDIR=/var/lib/docker/mb_work/tmp \
    -e MB_RUNNER_IMAGE=mb-envs:active \
    -e SANDBOX_RUNTIME="${ACTIVE_RUNTIME}" \
    "${WORKER_IMAGE}" select \
      --snapshot-manifest data/snapshots/snapshot_manifest.json \
      --output-dir data/selected \
      --sandbox docker \
      --workers "${WORKERS}"

  docker run --rm \
    -v /var/lib/docker/mb_work:/var/lib/docker/mb_work \
    -w "${WORK}" \
    "${WORKER_IMAGE}" variants \
      --tasks-manifest data/selected/tasks_manifest.json \
      --snapshot-manifest data/snapshots/snapshot_manifest.json \
      --output-dir data/variants \
      --max-obfuscated-per-split 100

  tar -czf "${WORK}/output.tar.gz" -C "${WORK}" data/selected data/variants
  upload_gcs_file "${WORK}/output.tar.gz" "jobs/${JOB_ID}/output.tar.gz"
  STATUS="succeeded"
elif [[ "${JOB_MODE}" == "execute" ]]; then
  echo "==> Running mb execute inside Docker (${ACTIVE_RUNTIME}, workers=${WORKERS})..."
  docker run --rm \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v /var/lib/docker/mb_work:/var/lib/docker/mb_work \
    -w "${WORK}" \
    -e TMPDIR=/var/lib/docker/mb_work/tmp \
    -e MB_RUNNER_IMAGE=mb-envs:active \
    -e SANDBOX_RUNTIME="${ACTIVE_RUNTIME}" \
    "${WORKER_IMAGE}" execute \
      --generations-jsonl data/batches/all_generations.jsonl \
      --variants-manifest data/variants/task_variants.json \
      --variant-mutants-jsonl data/variants/variant_mutants.jsonl \
      --snapshot-manifest data/snapshots/snapshot_manifest.json \
      --output-dir data/results \
      --sandbox docker \
      --workers "${WORKERS}"

  tar -czf "${WORK}/output.tar.gz" -C "${WORK}" data/results
  upload_gcs_file "${WORK}/output.tar.gz" "jobs/${JOB_ID}/output.tar.gz"
  upload_gcs_file "${WORK}/data/results/executions.jsonl" "jobs/${JOB_ID}/executions.jsonl"
  upload_gcs_file "${WORK}/data/results/mutant_results.jsonl" "jobs/${JOB_ID}/mutant_results.jsonl"
  STATUS="succeeded"
else
  echo "ERROR: Unknown mb_job_mode='${JOB_MODE}'"
  exit 1
fi
