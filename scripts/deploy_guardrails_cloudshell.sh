#!/usr/bin/env bash
set -euo pipefail

# Idempotent Cloud Shell deployment of MutantBench $0/hr guardrails (worker_target_size=0).
# Requires env vars: GCP_PROJECT_ID, GCP_PROJECT_NUMBER, GCP_BILLING_ACCOUNT_ID.
: "${GCP_PROJECT_ID:?Set GCP_PROJECT_ID before running}"
: "${GCP_PROJECT_NUMBER:?Set GCP_PROJECT_NUMBER before running}"
: "${GCP_BILLING_ACCOUNT_ID:?Set GCP_BILLING_ACCOUNT_ID before running}"

REGION="${GCP_REGION:-us-central1}"
MACHINE_TYPE="${MB_WORKER_MACHINE_TYPE:-c2d-highcpu-8}"

cd "$(dirname "$0")/../infra/terraform"

terraform init
terraform apply \
  -var="project_id=${GCP_PROJECT_ID}" \
  -var="project_number=${GCP_PROJECT_NUMBER}" \
  -var="billing_account_id=${GCP_BILLING_ACCOUNT_ID}" \
  -var="region=${REGION}" \
  -var="worker_machine_type=${MACHINE_TYPE}" \
  -var="worker_target_size=0"

echo "==> Publishing synthetic dryRun=true budget alert to verify kill switch..."
gcloud pubsub topics publish budget-alerts \
  --project="${GCP_PROJECT_ID}" \
  --message='{"budgetDisplayName":"mutantbench-budget","costAmount":51.0,"budgetAmount":100.0,"currencyCode":"USD","dryRun":true}'

echo "==> Waiting 10s then fetching kill-switch logs..."
sleep 10
gcloud functions logs read mb-budget-killswitch \
  --gen2 \
  --region="${REGION}" \
  --project="${GCP_PROJECT_ID}" \
  --limit=10
