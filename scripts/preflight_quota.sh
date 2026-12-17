#!/usr/bin/env bash
set -euo pipefail

PROJECT="${GCP_PROJECT_ID:-mutantbench-ishaanseth}"
REGION="${GCP_REGION:-us-central1}"
ZONES="${GCP_ZONES:-${REGION}-a,${REGION}-b,${REGION}-c,${REGION}-f}"

if ! command -v gcloud >/dev/null 2>&1; then
  echo "ERROR: gcloud CLI is not installed or not on PATH." >&2
  echo "Install Google Cloud SDK or run this script in GCP Cloud Shell." >&2
  exit 1
fi

if ! command -v jq >/dev/null 2>&1; then
  echo "ERROR: jq is required to parse gcloud JSON output." >&2
  exit 1
fi

echo "==> Inspecting regional quotas in ${REGION} (project: ${PROJECT})"
# Note: `describe` subcommands reject --filter; parse --format=json with jq.
REGION_JSON=$(gcloud compute regions describe "${REGION}" --project="${PROJECT}" --format=json)

echo "==> Inspecting project-wide CPU quotas (project: ${PROJECT})"
PROJECT_JSON=$(gcloud compute project-info describe --project="${PROJECT}" --format=json)

echo "==> Checking c2d-highcpu availability across zones: ${ZONES}"
MACHINES_JSON=$(gcloud compute machine-types list \
  --project="${PROJECT}" \
  --zones="${ZONES}" \
  --filter="name:(c2d-highcpu-8 c2d-highcpu-16 c2d-highcpu-32)" \
  --format=json)

jq -n \
  --arg project "${PROJECT}" \
  --arg region "${REGION}" \
  --argjson reg "${REGION_JSON}" \
  --argjson proj "${PROJECT_JSON}" \
  --argjson mt "${MACHINES_JSON}" '
  def avail($arr; $metric):
    (($arr.quotas // []) | map(select(.metric == $metric)) | first)
    | if . == null then 0 else ((.limit - .usage) | floor | if . < 0 then 0 else . end) end;

  (avail($reg; "CPUS")) as $cpus
  | (avail($reg; "PREEMPTIBLE_CPUS")) as $preempt
  | (avail($reg; "C2D_CPUS")) as $c2d
  | (avail($reg; "SSD_TOTAL_GB")) as $ssd_gb
  | (avail($proj; "CPUS_ALL_REGIONS")) as $all_reg
  | (if $preempt > 0 then $preempt else $cpus end) as $spot_base
  | ([$spot_base, $c2d, $all_reg] | min) as $usable
  | (if $usable >= 64 then {tier: "tier_64_vcpu", pool: "2 x c2d-highcpu-32 Spot", machine_type: "c2d-highcpu-32", instances: 2, max_mutants: 40}
     elif $usable >= 32 then {tier: "tier_32_vcpu", pool: "1 x c2d-highcpu-32 Spot", machine_type: "c2d-highcpu-32", instances: 1, max_mutants: 40}
     elif $usable >= 16 then {tier: "tier_16_vcpu", pool: "2 x c2d-highcpu-8 Spot", machine_type: "c2d-highcpu-8", instances: 2, max_mutants: 40}
     elif $usable >= 8 then {tier: "tier_8_vcpu", pool: "1 x c2d-highcpu-8 Spot", machine_type: "c2d-highcpu-8", instances: 1, max_mutants: 40}
     else {tier: "fallback_cloud_run_jobs", pool: "Cloud Run Jobs fallback", machine_type: null, instances: 0, max_mutants: 25}
     end) as $plan
  | (if $ssd_gb >= ($plan.instances * 30) then "pd-balanced" else "pd-standard" end) as $disk_type
  | {
      project_id: $project,
      region: $region,
      CPUS: $cpus,
      PREEMPTIBLE_CPUS: $preempt,
      C2D_CPUS: $c2d,
      SSD_TOTAL_GB: $ssd_gb,
      CPUS_ALL_REGIONS: $all_reg,
      usable_vcpu: $usable,
      selected_tier: $plan.tier,
      selected_pool: $plan.pool,
      machine_type: $plan.machine_type,
      instance_count: $plan.instances,
      recommended_disk: ($disk_type + " (30 GB)"),
      max_mutants_per_function: $plan.max_mutants,
      c2d_zones_available: ($mt | group_by(.name) | map({(.[0].name): map(.zone | split("/") | last)}) | add // {})
    }
'
