"""Unit tests for the GCP budget kill switch Cloud Run Function."""

from __future__ import annotations

import base64
import json
from typing import Any

from main import (
    BudgetNotification,
    decode_budget_message,
    process_budget_notification,
)


class FakePlatformActions:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.billing_unlinked = False

    def write_lock_sentinel(self, bucket: str, payload: dict[str, Any]) -> None:
        self.calls.append(("write_lock_sentinel", (bucket, payload["stage"])))

    def resize_mig_zero(self, project_id: str, zone: str, mig_name: str) -> None:
        self.calls.append(("resize_mig_zero", (project_id, zone, mig_name)))

    def delete_labelled_instances(self, project_id: str, label_filter: str) -> list[str]:
        self.calls.append(("delete_labelled_instances", (project_id, label_filter)))
        return ["us-central1-a/mb-worker-1"]

    def cancel_cloud_run_executions(self, project_id: str, region: str) -> list[str]:
        self.calls.append(("cancel_cloud_run_executions", (project_id, region)))
        return ["exec-1"]

    def pause_scheduler_jobs(self, project_id: str, region: str) -> list[str]:
        self.calls.append(("pause_scheduler_jobs", (project_id, region)))
        return ["reaper"]

    def unlink_project_billing(self, project_id: str) -> None:
        self.billing_unlinked = True
        self.calls.append(("unlink_project_billing", project_id))


def test_decode_base64_pubsub_payload() -> None:
    payload = {
        "budgetDisplayName": "mutantbench-budget",
        "costAmount": 52.5,
        "budgetAmount": 100.0,
        "alertThresholdExceeded": 0.5,
        "currencyCode": "USD",
    }
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")
    notif = decode_budget_message(encoded)
    assert notif.cost_amount == 52.5
    assert notif.budget_amount == 100.0
    assert notif.ratio == 0.525
    assert notif.dry_run is False


def test_below_50_percent_is_noop() -> None:
    fake = FakePlatformActions()
    notif = BudgetNotification("mutantbench-budget", cost_amount=49.99, budget_amount=100.0)
    res = process_budget_notification(notif, actions=fake, project_id="mb-proj", bucket="mb-bucket")
    assert res.stage_triggered == 0
    assert fake.calls == []
    assert fake.billing_unlinked is False


def test_stage1_at_50_dollars_soft_stops_without_unlinking_billing() -> None:
    fake = FakePlatformActions()
    notif = BudgetNotification("mutantbench-budget", cost_amount=50.0, budget_amount=100.0)
    res = process_budget_notification(notif, actions=fake, project_id="mb-proj", bucket="mb-bucket")
    assert res.stage_triggered == 1
    assert res.dry_run is False
    assert fake.billing_unlinked is False
    names = [name for name, _ in fake.calls]
    assert names == [
        "write_lock_sentinel",
        "resize_mig_zero",
        "delete_labelled_instances",
        "cancel_cloud_run_executions",
        "pause_scheduler_jobs",
    ]


def test_stage2_at_75_dollars_unlinks_billing() -> None:
    fake = FakePlatformActions()
    notif = BudgetNotification("mutantbench-budget", cost_amount=75.0, budget_amount=100.0)
    res = process_budget_notification(notif, actions=fake, project_id="mb-proj", bucket="mb-bucket")
    assert res.stage_triggered == 2
    assert fake.billing_unlinked is True
    assert fake.calls[-1] == ("unlink_project_billing", "mb-proj")


def test_dry_run_makes_zero_mutations() -> None:
    fake = FakePlatformActions()
    notif = BudgetNotification(
        "mutantbench-budget", cost_amount=80.0, budget_amount=100.0, dry_run=True
    )
    res = process_budget_notification(notif, actions=fake, project_id="mb-proj", bucket="mb-bucket")
    assert res.stage_triggered == 2
    assert res.dry_run is True
    assert fake.calls == []
    assert fake.billing_unlinked is False
    assert any("unlink_project_billing" in item for item in res.actions_taken)


def test_idempotent_duplicate_delivery() -> None:
    fake = FakePlatformActions()
    notif = BudgetNotification("mutantbench-budget", cost_amount=55.0, budget_amount=100.0)
    res1 = process_budget_notification(
        notif, actions=fake, project_id="mb-proj", bucket="mb-bucket"
    )
    res2 = process_budget_notification(
        notif, actions=fake, project_id="mb-proj", bucket="mb-bucket"
    )
    assert res1.stage_triggered == 1
    assert res2.stage_triggered == 1
    assert len(fake.calls) == 10


def test_non_usd_inr_currency_uses_ratio_not_raw_usd_numbers() -> None:
    # 80 INR out of 8,500 INR is ~0.94% (< 50%) and must NOT trigger Stage 1/2
    fake0 = FakePlatformActions()
    notif0 = BudgetNotification(
        "mutantbench-budget", cost_amount=80.0, budget_amount=8500.0, currency_code="INR"
    )
    res0 = process_budget_notification(
        notif0, actions=fake0, project_id="mb-proj", bucket="mb-bucket"
    )
    assert res0.stage_triggered == 0
    assert fake0.calls == []
    assert fake0.billing_unlinked is False

    # 50% (4,250 / 8,500 INR) -> Stage 1 soft-stop only
    fake1 = FakePlatformActions()
    notif1 = BudgetNotification(
        "mutantbench-budget", cost_amount=4250.0, budget_amount=8500.0, currency_code="INR"
    )
    res1 = process_budget_notification(
        notif1, actions=fake1, project_id="mb-proj", bucket="mb-bucket"
    )
    assert res1.stage_triggered == 1
    assert fake1.billing_unlinked is False

    # 75% (6,375 / 8,500 INR) -> Stage 2 billing unlink
    fake2 = FakePlatformActions()
    notif2 = BudgetNotification(
        "mutantbench-budget", cost_amount=6375.0, budget_amount=8500.0, currency_code="INR"
    )
    res2 = process_budget_notification(
        notif2, actions=fake2, project_id="mb-proj", bucket="mb-bucket"
    )
    assert res2.stage_triggered == 2
    assert fake2.billing_unlinked is True


def test_ephemeral_mode_without_mig_skips_resize_and_deletes_labelled_instances() -> None:
    fake = FakePlatformActions()
    notif = BudgetNotification(
        "mutantbench-budget", cost_amount=4250.0, budget_amount=8500.0, currency_code="INR"
    )
    res = process_budget_notification(
        notif, actions=fake, project_id="mb-proj", bucket="mb-bucket", mig_name=""
    )
    assert res.stage_triggered == 1
    names = [name for name, _ in fake.calls]
    assert "resize_mig_zero" not in names
    assert "delete_labelled_instances" in names
