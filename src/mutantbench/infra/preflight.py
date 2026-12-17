"""Pre-flight GCP regional & global vCPU quota inspection."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

from mutantbench.infra.pool import PoolPlan, select_worker_pool


@dataclass(frozen=True)
class QuotaSnapshot:
    region: str
    cpus: int
    preemptible_cpus: int
    c2d_cpus: int
    cpus_all_regions: int
    usable_vcpu: int
    pool_plan: PoolPlan


def _extract_quota_available(payload: dict[str, Any], metric_name: str) -> int:
    quotas = payload.get("quotas", [])
    if not isinstance(quotas, list):
        return 0
    for item in quotas:
        if isinstance(item, dict) and item.get("metric") == metric_name:
            limit = float(item.get("limit", 0.0))
            usage = float(item.get("usage", 0.0))
            return max(int(limit - usage), 0)
    return 0


def parse_quota_payloads(
    region_payload: dict[str, Any],
    project_payload: dict[str, Any],
    *,
    region: str = "us-central1",
    spot_stockout: bool = False,
) -> QuotaSnapshot:
    """Compute usable Spot vCPUs and select worker pool from gcloud JSON payloads."""
    cpus = _extract_quota_available(region_payload, "CPUS")
    preemptible_cpus = _extract_quota_available(region_payload, "PREEMPTIBLE_CPUS")
    c2d_cpus = _extract_quota_available(region_payload, "C2D_CPUS")
    cpus_all_regions = _extract_quota_available(project_payload, "CPUS_ALL_REGIONS")

    # Spot VMs draw from PREEMPTIBLE_CPUS when non-zero, otherwise standard CPUS.
    spot_base = preemptible_cpus if preemptible_cpus > 0 else cpus
    candidates = [spot_base, cpus_all_regions]
    if c2d_cpus > 0:
        candidates.append(c2d_cpus)
    else:
        # C2D_CPUS == 0 means C2D family is unavailable in this project/region.
        candidates.append(0)
    usable = max(min(candidates), 0)
    plan = select_worker_pool(usable, spot_stockout=spot_stockout)
    return QuotaSnapshot(
        region=region,
        cpus=cpus,
        preemptible_cpus=preemptible_cpus,
        c2d_cpus=c2d_cpus,
        cpus_all_regions=cpus_all_regions,
        usable_vcpu=usable,
        pool_plan=plan,
    )


def run_gcloud_preflight(region: str = "us-central1", project: str | None = None) -> QuotaSnapshot:
    """Query live GCP quotas via gcloud CLI. Raises FileNotFoundError if gcloud is missing."""
    gcloud_bin = shutil.which("gcloud")
    if gcloud_bin is None:
        raise FileNotFoundError(
            "gcloud CLI not found on PATH. Install Google Cloud SDK or run "
            "`scripts/preflight_quota.sh` inside GCP Cloud Shell before launching compute."
        )

    project_args = ["--project", project] if project else []
    region_cmd = [
        gcloud_bin,
        "compute",
        "regions",
        "describe",
        region,
        *project_args,
        "--format=json(quotas)",
    ]
    proj_cmd = [
        gcloud_bin,
        "compute",
        "project-info",
        "describe",
        *project_args,
        "--format=json(quotas)",
    ]
    region_res = subprocess.run(region_cmd, capture_output=True, text=True, check=True)
    proj_res = subprocess.run(proj_cmd, capture_output=True, text=True, check=True)
    return parse_quota_payloads(
        json.loads(region_res.stdout),
        json.loads(proj_res.stdout),
        region=region,
    )
