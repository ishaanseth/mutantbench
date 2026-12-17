"""Manual teardown command generator for Compute Engine VMs, disks, MIGs, and Cloud Run."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TeardownPlan:
    region: str
    zone: str
    mig_name: str
    label_filter: str
    commands: list[str]


def build_teardown_commands(
    *,
    region: str = "us-central1",
    zone: str = "us-central1-a",
    mig_name: str = "mb-workers-mig",
    label_filter: str = "labels.app=mutantbench",
) -> TeardownPlan:
    """Generate the ordered gcloud commands required to stop all billable compute."""
    cmds = [
        f"gcloud compute instance-groups managed resize {mig_name} --zone={zone} --size=0",
        f"gcloud compute instance-groups managed delete {mig_name} --zone={zone} --quiet",
        f"gcloud compute instances list --filter='{label_filter}' --format='value(name,zone)'",
        f"gcloud compute disks list --filter='{label_filter}' --format='value(name,zone)'",
        (
            f"gcloud run jobs executions list --region={region} "
            "--filter='status.runningCount>0' --format='value(name)'"
        ),
    ]
    return TeardownPlan(
        region=region,
        zone=zone,
        mig_name=mig_name,
        label_filter=label_filter,
        commands=cmds,
    )
