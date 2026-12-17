"""Day-85 GCP credit decommission deadline & Always-Free compliance checklist."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

CREDIT_START_DATE = date(2026, 12, 16)
CREDIT_EXPIRY_DATE = date(2027, 3, 18)
DECOMMISSION_DEADLINE = date(2027, 3, 11)  # 7 days before credit expiry

ALWAYS_FREE_LIMITS = {
    "gcs_us_central1_gb": 5.0,
    "bigquery_storage_gb": 10.0,
    "artifact_registry_gb": 0.5,
    "cloud_scheduler_jobs": 3,
}


@dataclass(frozen=True)
class DecommissionStatus:
    as_of: date
    credit_start_date: date
    credit_expiry_date: date
    decommission_deadline: date
    days_until_deadline: int
    days_until_expiry: int
    action_required_now: bool
    checklist: list[str]


def evaluate_decommission_status(as_of: date | None = None) -> DecommissionStatus:
    """Compute countdown to the hardcoded 2027-03-11 decommission deadline."""
    today = as_of or date.today()
    days_to_deadline = (DECOMMISSION_DEADLINE - today).days
    days_to_expiry = (CREDIT_EXPIRY_DATE - today).days
    checklist = [
        "Delete all Compute Engine VMs, MIGs, instance templates, and persistent disks.",
        "Delete Cloud Build triggers and prune Artifact Registry to <= 0.5 GB.",
        "Verify GCS bucket storage in us-central1 is <= 5.0 GB (Always Free tier).",
        "Verify BigQuery dataset storage is <= 10.0 GB (Always Free tier).",
        "Confirm Cloud Run jobs are scale-to-zero and Cloud Scheduler has <= 3 jobs.",
        "Confirm static leaderboard is served on GitHub Pages ($0/mo).",
        "Confirm monthly refresh runs on GitHub Actions with Flash-Lite Batch (~$2/mo Gemini).",
    ]
    return DecommissionStatus(
        as_of=today,
        credit_start_date=CREDIT_START_DATE,
        credit_expiry_date=CREDIT_EXPIRY_DATE,
        decommission_deadline=DECOMMISSION_DEADLINE,
        days_until_deadline=days_to_deadline,
        days_until_expiry=days_to_expiry,
        action_required_now=days_to_deadline <= 0,
        checklist=checklist,
    )


def check_always_free_compliance(
    *,
    gcs_gb: float,
    bq_gb: float,
    ar_gb: float,
    scheduler_jobs: int,
) -> list[str]:
    """Return list of Always Free limit violations (empty means compliant)."""
    violations: list[str] = []
    if gcs_gb > ALWAYS_FREE_LIMITS["gcs_us_central1_gb"]:
        violations.append(f"GCS {gcs_gb:.2f} GB > {ALWAYS_FREE_LIMITS['gcs_us_central1_gb']} GB")
    if bq_gb > ALWAYS_FREE_LIMITS["bigquery_storage_gb"]:
        violations.append(
            f"BigQuery {bq_gb:.2f} GB > {ALWAYS_FREE_LIMITS['bigquery_storage_gb']} GB"
        )
    if ar_gb > ALWAYS_FREE_LIMITS["artifact_registry_gb"]:
        violations.append(
            f"Artifact Registry {ar_gb:.2f} GB > {ALWAYS_FREE_LIMITS['artifact_registry_gb']} GB"
        )
    if scheduler_jobs > ALWAYS_FREE_LIMITS["cloud_scheduler_jobs"]:
        violations.append(
            f"Cloud Scheduler {scheduler_jobs} jobs > "
            f"{int(ALWAYS_FREE_LIMITS['cloud_scheduler_jobs'])}"
        )
    return violations
