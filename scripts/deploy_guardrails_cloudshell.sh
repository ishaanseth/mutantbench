#!/usr/bin/env bash
set -euo pipefail

# Idempotent Cloud Shell deployment of MutantBench $0/hr guardrails (worker_target_size=0).
# Requires env vars: GCP_PROJECT_ID, GCP_PROJECT_NUMBER, GCP_BILLING_ACCOUNT_ID.
: "${GCP_PROJECT_ID:?Set GCP_PROJECT_ID before running}"
: "${GCP_PROJECT_NUMBER:?Set GCP_PROJECT_NUMBER before running}"
: "${GCP_BILLING_ACCOUNT_ID:?Set GCP_BILLING_ACCOUNT_ID before running}"

REGION="${GCP_REGION:-us-central1}"
MACHINE_TYPE="${MB_WORKER_MACHINE_TYPE:-c2d-highcpu-8}"
TF_VERSION="${TF_VERSION:-1.9.8}"

export PATH="${HOME}/bin:${PATH}"

ensure_terraform() {
  # Cloud Shell's default /usr/bin/terraform is a stub that prints install instructions and exits 0.
  if command -v terraform >/dev/null 2>&1 && terraform version 2>&1 | grep -q "^Terraform v"; then
    TF_BIN="$(command -v terraform)"
    echo "==> Using existing ${TF_BIN} ($(${TF_BIN} version | head -n 1))"
    return
  fi

  mkdir -p "${HOME}/bin"
  local arch
  case "$(uname -m)" in
    x86_64) arch="amd64" ;;
    aarch64|arm64) arch="arm64" ;;
    *) echo "ERROR: Unsupported architecture $(uname -m)" >&2; exit 1 ;;
  esac

  local zip="terraform_${TF_VERSION}_linux_${arch}.zip"
  local sums="terraform_${TF_VERSION}_SHA256SUMS"
  local base_url="https://releases.hashicorp.com/terraform/${TF_VERSION}"
  local tmp_dir
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' RETURN

  echo "==> Cloud Shell terraform stub detected; installing Terraform ${TF_VERSION} into ${HOME}/bin/terraform..."
  curl -fsSL "${base_url}/${zip}" -o "${tmp_dir}/${zip}"
  curl -fsSL "${base_url}/${sums}" -o "${tmp_dir}/${sums}"
  (cd "${tmp_dir}" && grep "  ${zip}\$" "${sums}" | sha256sum -c -)
  unzip -oq "${tmp_dir}/${zip}" terraform -d "${HOME}/bin"
  chmod +x "${HOME}/bin/terraform"

  TF_BIN="${HOME}/bin/terraform"
  if ! "${TF_BIN}" version 2>&1 | grep -q "^Terraform v"; then
    echo "ERROR: Failed to verify installed Terraform binary at ${TF_BIN}" >&2
    exit 1
  fi
  echo "==> Installed $("${TF_BIN}" version | head -n 1) into ${TF_BIN}"
}

ensure_terraform

echo "==> Pre-enabling core APIs and warming GCP service identities on ${GCP_PROJECT_ID}..."
gcloud services enable \
  artifactregistry.googleapis.com \
  bigquery.googleapis.com \
  billingbudgets.googleapis.com \
  cloudbilling.googleapis.com \
  cloudbuild.googleapis.com \
  cloudfunctions.googleapis.com \
  cloudresourcemanager.googleapis.com \
  cloudscheduler.googleapis.com \
  compute.googleapis.com \
  eventarc.googleapis.com \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  pubsub.googleapis.com \
  run.googleapis.com \
  secretmanager.googleapis.com \
  storage.googleapis.com \
  --project="${GCP_PROJECT_ID}"

for svc in eventarc.googleapis.com cloudfunctions.googleapis.com pubsub.googleapis.com; do
  gcloud beta services identity create --service="${svc}" --project="${GCP_PROJECT_ID}" >/dev/null 2>&1 || true
done

BILLING_CURRENCY="$(gcloud billing accounts describe "${GCP_BILLING_ACCOUNT_ID}" --format="value(currencyCode)" 2>/dev/null | tr -d '[:space:]' || true)"
if [[ -n "${MB_BUDGET_UNITS:-}" ]]; then
  BUDGET_UNITS="${MB_BUDGET_UNITS}"
elif [[ "${BILLING_CURRENCY}" == "INR" ]]; then
  BUDGET_UNITS="8500"
else
  BUDGET_UNITS="100"
fi
echo "==> Billing account currency: ${BILLING_CURRENCY:-auto} | MutantBench target budget: ${BUDGET_UNITS} ${BILLING_CURRENCY:-USD} (Stage 1 @ 50%, Stage 2 @ 75%)"

cd "$(dirname "$0")/../infra/terraform"

"${TF_BIN}" init
"${TF_BIN}" apply \
  -var="project_id=${GCP_PROJECT_ID}" \
  -var="project_number=${GCP_PROJECT_NUMBER}" \
  -var="billing_account_id=${GCP_BILLING_ACCOUNT_ID}" \
  -var="budget_currency_code=${BILLING_CURRENCY}" \
  -var="gcp_budget_target_units=${BUDGET_UNITS}" \
  -var="region=${REGION}" \
  -var="worker_machine_type=${MACHINE_TYPE}" \
  -var="worker_target_size=0"

echo "==> Verifying budget-alerts Pub/Sub topic exists..."
gcloud pubsub topics describe budget-alerts --project="${GCP_PROJECT_ID}" >/dev/null

SYNTH_COST=$((BUDGET_UNITS * 51 / 100))
SYNTH_CURRENCY="${BILLING_CURRENCY:-USD}"
echo "==> Publishing synthetic dryRun=true budget alert (${SYNTH_COST}/${BUDGET_UNITS} ${SYNTH_CURRENCY}) to verify kill switch..."
gcloud pubsub topics publish budget-alerts \
  --project="${GCP_PROJECT_ID}" \
  --message="{\"budgetDisplayName\":\"mutantbench-budget\",\"costAmount\":${SYNTH_COST}.0,\"budgetAmount\":${BUDGET_UNITS}.0,\"currencyCode\":\"${SYNTH_CURRENCY}\",\"dryRun\":true}"

echo "==> Waiting 15s for Gen 2 function cold start, then reading logs..."
sleep 15
gcloud functions logs read mb-budget-killswitch \
  --gen2 \
  --region="${REGION}" \
  --project="${GCP_PROJECT_ID}" \
  --limit=15
