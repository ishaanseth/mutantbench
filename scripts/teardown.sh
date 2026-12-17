#!/usr/bin/env bash
set -euo pipefail

REGION="${GCP_REGION:-us-central1}"
ZONE="${GCP_ZONE:-us-central1-a}"
MIG_NAME="${MB_MIG_NAME:-mb-workers-mig}"

echo "==> 1. Resizing and deleting worker MIG ${MIG_NAME} (${ZONE})"
gcloud compute instance-groups managed resize "${MIG_NAME}" --zone="${ZONE}" --size=0 || true
gcloud compute instance-groups managed delete "${MIG_NAME}" --zone="${ZONE}" --quiet || true

echo "==> 2. Deleting all Compute Engine instances with label app=mutantbench"
gcloud compute instances list --filter="labels.app=mutantbench" --format="value(name,zone)" \
  | while read -r name zone; do
      [[ -z "${name}" ]] && continue
      gcloud compute instances delete "${name}" --zone="${zone}" --quiet
    done

echo "==> 3. Deleting orphaned persistent disks with label app=mutantbench"
gcloud compute disks list --filter="labels.app=mutantbench" --format="value(name,zone)" \
  | while read -r name zone; do
      [[ -z "${name}" ]] && continue
      gcloud compute disks delete "${name}" --zone="${zone}" --quiet
    done

echo "==> 4. Cancelling active Cloud Run Job executions in ${REGION}"
gcloud run jobs executions list --region="${REGION}" --filter="status.runningCount>0" --format="value(name)" \
  | while read -r exec_name; do
      [[ -z "${exec_name}" ]] && continue
      gcloud run jobs executions cancel "${exec_name}" --region="${REGION}" --quiet
    done

echo "==> Teardown complete."
