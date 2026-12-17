#!/usr/bin/env bash
set -euo pipefail

REGION="${GCP_REGION:-us-central1}"
PROJECT="${GCP_PROJECT_ID:-}"

if ! command -v gcloud >/dev/null 2>&1; then
  echo "ERROR: gcloud CLI is not installed or not on PATH." >&2
  echo "Install Google Cloud SDK or run this script in GCP Cloud Shell." >&2
  exit 1
fi

PROJECT_FLAG=()
if [[ -n "${PROJECT}" ]]; then
  PROJECT_FLAG=(--project "${PROJECT}")
fi

echo "==> Inspecting regional quotas in ${REGION}"
REGION_JSON=$(gcloud compute regions describe "${REGION}" "${PROJECT_FLAG[@]}" --format="json(quotas)")
echo "==> Inspecting project-wide CPU quotas"
PROJECT_JSON=$(gcloud compute project-info describe "${PROJECT_FLAG[@]}" --format="json(quotas)")

python3 - "${REGION}" "${REGION_JSON}" "${PROJECT_JSON}" <<'PY'
import json, sys

region = sys.argv[1]
region_q = {q["metric"]: int(q["limit"] - q["usage"]) for q in json.loads(sys.argv[2]).get("quotas", [])}
project_q = {q["metric"]: int(q["limit"] - q["usage"]) for q in json.loads(sys.argv[3]).get("quotas", [])}

cpus = region_q.get("CPUS", 0)
preempt = region_q.get("PREEMPTIBLE_CPUS", 0)
c2d = region_q.get("C2D_CPUS", 0)
all_reg = project_q.get("CPUS_ALL_REGIONS", 0)
spot_base = preempt if preempt > 0 else cpus
usable = max(min(spot_base, c2d, all_reg), 0)

if usable >= 64:
    tier = "2 x c2d-highcpu-32 Spot (max_mutants=40)"
elif usable >= 32:
    tier = "1 x c2d-highcpu-32 Spot (max_mutants=40)"
elif usable >= 16:
    tier = "2 x c2d-highcpu-8 Spot (max_mutants=40)"
elif usable >= 8:
    tier = "1 x c2d-highcpu-8 Spot (max_mutants=40)"
else:
    tier = "Cloud Run Jobs fallback (max_mutants=25)"

print(json.dumps({
    "region": region,
    "CPUS": cpus,
    "PREEMPTIBLE_CPUS": preempt,
    "C2D_CPUS": c2d,
    "CPUS_ALL_REGIONS": all_reg,
    "usable_vcpu": usable,
    "selected_tier": tier,
}, indent=2))
PY
