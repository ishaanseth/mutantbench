"""Pre-flight GCP regional & global vCPU and disk quota inspection."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mutantbench.infra.pool import PoolPlan, select_worker_pool

DEFAULT_PROJECT_ID = "mutantbench-ishaanseth"
DEFAULT_REGION = "us-central1"
DEFAULT_ZONE = "us-central1-a"
DEFAULT_DISK_SIZE_GB = 30


@dataclass(frozen=True)
class QuotaSnapshot:
    region: str
    cpus: int
    preemptible_cpus: int
    c2d_cpus: int
    cpus_all_regions: int
    usable_vcpu: int
    pool_plan: PoolPlan
    ssd_total_gb: int = 0
    recommended_disk_type: str = "pd-balanced"
    recommended_disk_size_gb: int = DEFAULT_DISK_SIZE_GB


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
    region: str = DEFAULT_REGION,
    spot_stockout: bool = False,
) -> QuotaSnapshot:
    """Compute usable Spot vCPUs and select worker pool from gcloud JSON payloads."""
    cpus = _extract_quota_available(region_payload, "CPUS")
    preemptible_cpus = _extract_quota_available(region_payload, "PREEMPTIBLE_CPUS")
    c2d_cpus = _extract_quota_available(region_payload, "C2D_CPUS")
    ssd_total_gb = _extract_quota_available(region_payload, "SSD_TOTAL_GB")
    cpus_all_regions = _extract_quota_available(project_payload, "CPUS_ALL_REGIONS")

    # Spot VMs draw from PREEMPTIBLE_CPUS when non-zero, otherwise standard CPUS.
    spot_base = preemptible_cpus if preemptible_cpus > 0 else cpus
    candidates = [spot_base, cpus_all_regions]
    if c2d_cpus > 0:
        candidates.append(c2d_cpus)
    else:
        candidates.append(0)
    usable = max(min(candidates), 0)
    plan = select_worker_pool(usable, spot_stockout=spot_stockout)

    required_ssd = plan.instance_count * DEFAULT_DISK_SIZE_GB
    disk_type = (
        "pd-standard"
        if (ssd_total_gb > 0 and required_ssd > 0 and ssd_total_gb < required_ssd)
        else "pd-balanced"
    )
    return QuotaSnapshot(
        region=region,
        cpus=cpus,
        preemptible_cpus=preemptible_cpus,
        c2d_cpus=c2d_cpus,
        cpus_all_regions=cpus_all_regions,
        usable_vcpu=usable,
        pool_plan=plan,
        ssd_total_gb=ssd_total_gb,
        recommended_disk_type=disk_type,
        recommended_disk_size_gb=DEFAULT_DISK_SIZE_GB,
    )


def resolve_gcp_binary(name: str) -> str:
    """Resolve `gcloud` or `bq` cross-platform, checking standard Windows Cloud SDK paths."""
    found = shutil.which(name)
    if found:
        return found

    candidate_dirs: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidate_dirs.append(
            Path(local_app_data) / "Google" / "Cloud SDK" / "google-cloud-sdk" / "bin"
        )
    candidate_dirs.extend(
        [
            Path(r"C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin"),
            Path(r"C:\Program Files\Google\Cloud SDK\google-cloud-sdk\bin"),
            Path.home() / "google-cloud-sdk" / "bin",
        ]
    )
    path_parts = os.environ.get("PATH", "").split(os.pathsep)
    for d in candidate_dirs:
        if d.is_dir():
            d_str = str(d)
            if d_str not in path_parts:
                os.environ["PATH"] = d_str + os.pathsep + os.environ.get("PATH", "")
                path_parts.insert(0, d_str)
            found = shutil.which(name)
            if found:
                return found

    raise FileNotFoundError(
        f"{name} CLI not found on PATH or standard Cloud SDK directories. "
        "Install Google Cloud SDK and authenticate before launching cloud compute."
    )


def run_gcloud_preflight(
    region: str = DEFAULT_REGION,
    project: str | None = DEFAULT_PROJECT_ID,
) -> QuotaSnapshot:
    """Query live GCP quotas via gcloud CLI (`--format=json`, no `--filter` on describe)."""
    gcloud_bin = resolve_gcp_binary("gcloud")

    project_args = ["--project", project] if project else []
    region_cmd = [
        gcloud_bin,
        "compute",
        "regions",
        "describe",
        region,
        *project_args,
        "--format=json",
    ]
    proj_cmd = [
        gcloud_bin,
        "compute",
        "project-info",
        "describe",
        *project_args,
        "--format=json",
    ]
    region_res = subprocess.run(region_cmd, capture_output=True, text=True, check=True)
    proj_res = subprocess.run(proj_cmd, capture_output=True, text=True, check=True)
    return parse_quota_payloads(
        json.loads(region_res.stdout),
        json.loads(proj_res.stdout),
        region=region,
    )
