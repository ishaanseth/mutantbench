"""Budget-alert Pub/Sub Cloud Run Function kill switch for MutantBench.

Stage 1 (>= 50% of $100 target, i.e., >= $50 actual):
  - Write gs://<bucket>/control/LOCKED sentinel
  - Resize worker MIG to 0
  - Delete all Compute Engine instances labelled app=mutantbench
  - Cancel running Cloud Run Job executions
  - Pause Cloud Scheduler jobs

Stage 2 (>= 75% of $100 target, i.e., >= $75 actual):
  - Execute all Stage 1 actions
  - Unlink the project's billing account (hard stop)
"""

from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import functions_framework

logger = logging.getLogger("mutantbench.killswitch")
logging.basicConfig(level=logging.INFO)

DEFAULT_STAGE1_USD = 50.0
DEFAULT_STAGE2_USD = 75.0
DEFAULT_STAGE1_RATIO = 0.50
DEFAULT_STAGE2_RATIO = 0.75


@dataclass(frozen=True)
class BudgetNotification:
    budget_display_name: str
    cost_amount: float
    budget_amount: float
    alert_threshold_exceeded: float | None = None
    currency_code: str = "USD"
    dry_run: bool = False

    @property
    def ratio(self) -> float:
        if self.budget_amount <= 0:
            return 0.0
        return self.cost_amount / self.budget_amount


@dataclass
class KillSwitchResult:
    stage_triggered: int
    dry_run: bool
    actions_taken: list[str] = field(default_factory=list)


class PlatformActions(Protocol):
    """Injectable GCP platform operations for idempotent execution and unit testing."""

    def write_lock_sentinel(self, bucket: str, payload: dict[str, Any]) -> None: ...
    def resize_mig_zero(self, project_id: str, zone: str, mig_name: str) -> None: ...
    def delete_labelled_instances(self, project_id: str, label_filter: str) -> list[str]: ...
    def cancel_cloud_run_executions(self, project_id: str, region: str) -> list[str]: ...
    def pause_scheduler_jobs(self, project_id: str, region: str) -> list[str]: ...
    def unlink_project_billing(self, project_id: str) -> None: ...


class GcpPlatformActions:
    """Production GCP adapter using official Google Cloud Python SDKs."""

    def write_lock_sentinel(self, bucket: str, payload: dict[str, Any]) -> None:
        from google.cloud import storage  # type: ignore[import-untyped]

        client = storage.Client()
        blob = client.bucket(bucket).blob("control/LOCKED")
        blob.upload_from_string(json.dumps(payload, indent=2), content_type="application/json")

    def resize_mig_zero(self, project_id: str, zone: str, mig_name: str) -> None:
        from google.cloud import compute_v1  # type: ignore[import-untyped]

        client = compute_v1.InstanceGroupManagersClient()
        try:
            client.resize(project=project_id, zone=zone, instance_group_manager=mig_name, size=0)
        except Exception as exc:  # pragma: no cover - idempotent if MIG already deleted
            logger.warning("resize_mig_zero skipped/failed for %s: %s", mig_name, exc)

    def delete_labelled_instances(self, project_id: str, label_filter: str) -> list[str]:
        from google.cloud import compute_v1  # type: ignore[import-untyped]

        client = compute_v1.InstancesClient()
        deleted: list[str] = []
        agg_list = client.aggregated_list(
            request=compute_v1.AggregatedListInstancesRequest(
                project=project_id,
                filter=label_filter,
            )
        )
        for zone_path, scoped in agg_list:
            zone = zone_path.split("/")[-1]
            for inst in getattr(scoped, "instances", []) or []:
                client.delete(project=project_id, zone=zone, instance=inst.name)
                deleted.append(f"{zone}/{inst.name}")
        return deleted

    def cancel_cloud_run_executions(self, project_id: str, region: str) -> list[str]:
        from google.cloud import run_v2  # type: ignore[import-untyped]

        client = run_v2.ExecutionsClient()
        parent = f"projects/{project_id}/locations/{region}/jobs/-"
        cancelled: list[str] = []
        for execution in client.list_executions(parent=parent):
            if getattr(execution, "running_count", 0) > 0:
                client.cancel_execution(name=execution.name)
                cancelled.append(execution.name)
        return cancelled

    def pause_scheduler_jobs(self, project_id: str, region: str) -> list[str]:
        from google.cloud import scheduler_v1  # type: ignore[import-untyped]

        client = scheduler_v1.CloudSchedulerClient()
        parent = f"projects/{project_id}/locations/{region}"
        paused: list[str] = []
        for job in client.list_jobs(parent=parent):
            if job.state != scheduler_v1.Job.State.PAUSED:
                client.pause_job(name=job.name)
                paused.append(job.name)
        return paused

    def unlink_project_billing(self, project_id: str) -> None:
        from google.cloud import billing_v1  # type: ignore[import-untyped]

        client = billing_v1.CloudBillingClient()
        client.update_project_billing_info(
            name=f"projects/{project_id}",
            project_billing_info=billing_v1.ProjectBillingInfo(billing_account_name=""),
        )


def decode_budget_message(raw_data: str | bytes) -> BudgetNotification:
    """Decode base64 or plain JSON Pub/Sub message into a BudgetNotification."""
    if isinstance(raw_data, bytes):
        text = raw_data.decode("utf-8")
    else:
        text = raw_data
    try:
        decoded = base64.b64decode(text).decode("utf-8")
        obj = json.loads(decoded)
    except Exception:
        obj = json.loads(text)
    return BudgetNotification(
        budget_display_name=str(obj.get("budgetDisplayName", "unknown")),
        cost_amount=float(obj.get("costAmount", 0.0)),
        budget_amount=float(obj.get("budgetAmount", 0.0)),
        alert_threshold_exceeded=(
            float(obj["alertThresholdExceeded"])
            if obj.get("alertThresholdExceeded") is not None
            else None
        ),
        currency_code=str(obj.get("currencyCode", "USD")),
        dry_run=bool(obj.get("dryRun", False)),
    )


def process_budget_notification(
    notification: BudgetNotification,
    *,
    actions: PlatformActions,
    project_id: str,
    bucket: str,
    region: str = "us-central1",
    zone: str = "us-central1-a",
    mig_name: str = "mb-workers-mig",
    stage1_usd: float = DEFAULT_STAGE1_USD,
    stage2_usd: float = DEFAULT_STAGE2_USD,
    stage1_ratio: float = DEFAULT_STAGE1_RATIO,
    stage2_ratio: float = DEFAULT_STAGE2_RATIO,
) -> KillSwitchResult:
    """Evaluate a budget alert and execute Stage 1 (50% / $50) and Stage 2 (75% / $75)."""
    is_usd = notification.currency_code.strip().upper() == "USD"
    stage = 0
    if notification.ratio >= stage2_ratio or (is_usd and notification.cost_amount >= stage2_usd):
        stage = 2
    elif notification.ratio >= stage1_ratio or (is_usd and notification.cost_amount >= stage1_usd):
        stage = 1

    if stage == 0:
        logger.info(
            "Gross list spend (EXCLUDE_ALL_CREDITS) within threshold: cost=%.2f %s budget=%.2f "
            "ratio=%.4f",
            notification.cost_amount,
            notification.currency_code,
            notification.budget_amount,
            notification.ratio,
        )
        return KillSwitchResult(stage_triggered=0, dry_run=notification.dry_run, actions_taken=[])

    taken: list[str] = []
    lock_payload = {
        "locked_at_utc": datetime.now(UTC).isoformat(),
        "budget_display_name": notification.budget_display_name,
        "credit_types_treatment": "EXCLUDE_ALL_CREDITS",
        "currency_code": notification.currency_code,
        "cost_amount": notification.cost_amount,
        "budget_amount": notification.budget_amount,
        "stage": stage,
        "dry_run": notification.dry_run,
    }

    if notification.dry_run:
        taken.append(f"DRY_RUN:write_lock_sentinel:{bucket}/control/LOCKED")
        if mig_name:
            taken.append(f"DRY_RUN:resize_mig_zero:{zone}/{mig_name}")
        taken.append("DRY_RUN:delete_labelled_instances:labels.app=mutantbench")
        taken.append(f"DRY_RUN:cancel_cloud_run_executions:{region}")
        taken.append(f"DRY_RUN:pause_scheduler_jobs:{region}")
        if stage >= 2:
            taken.append(f"DRY_RUN:unlink_project_billing:{project_id}")
        logger.warning("Dry-run Stage %d actions: %s", stage, taken)
        return KillSwitchResult(stage_triggered=stage, dry_run=True, actions_taken=taken)

    # Stage 1 actions (idempotent)
    actions.write_lock_sentinel(bucket, lock_payload)
    taken.append(f"write_lock_sentinel:{bucket}/control/LOCKED")

    if mig_name:
        actions.resize_mig_zero(project_id, zone, mig_name)
        taken.append(f"resize_mig_zero:{zone}/{mig_name}")

    deleted = actions.delete_labelled_instances(project_id, "labels.app=mutantbench")
    taken.append(f"delete_labelled_instances:{len(deleted)}")

    cancelled = actions.cancel_cloud_run_executions(project_id, region)
    taken.append(f"cancel_cloud_run_executions:{len(cancelled)}")

    paused = actions.pause_scheduler_jobs(project_id, region)
    taken.append(f"pause_scheduler_jobs:{len(paused)}")

    # Stage 2 hard stop: unlink project billing
    if stage >= 2:
        actions.unlink_project_billing(project_id)
        taken.append(f"unlink_project_billing:{project_id}")

    logger.error("Kill switch executed Stage %d: %s", stage, taken)
    return KillSwitchResult(stage_triggered=stage, dry_run=False, actions_taken=taken)


def _dispatch_budget_event(cloud_event: Any) -> KillSwitchResult:
    raw_data = cloud_event.data["message"]["data"]
    notification = decode_budget_message(raw_data)
    project_id = os.environ["GCP_PROJECT_ID"]
    bucket = os.environ["MB_BUCKET"]
    region = os.environ.get("GCP_REGION", "us-central1")
    zone = os.environ.get("GCP_ZONE", "us-central1-a")
    mig_name = os.environ.get("MB_MIG_NAME", "mb-workers-mig")
    return process_budget_notification(
        notification,
        actions=GcpPlatformActions(),
        project_id=project_id,
        bucket=bucket,
        region=region,
        zone=zone,
        mig_name=mig_name,
    )


@functions_framework.cloud_event
def handle_budget_event(cloud_event: Any) -> None:
    """CloudEvent entrypoint wired to Pub/Sub topic `budget-alerts`."""
    _dispatch_budget_event(cloud_event)
