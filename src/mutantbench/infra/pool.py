"""Spot VM / Cloud Run Jobs fallback ladder sizing from GCP vCPU quotas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ExecutionBackend = Literal["spot_vm", "cloud_run_jobs"]


@dataclass(frozen=True)
class PoolPlan:
    tier_name: str
    backend: ExecutionBackend
    instance_count: int
    machine_type: str | None
    vcpus_total: int
    max_mutants_per_function: int
    notes: str


def select_worker_pool(usable_vcpu: int, spot_stockout: bool = False) -> PoolPlan:
    """Map usable regional/global Spot vCPUs to the COST_GUARDRAILS.md fallback ladder."""
    if spot_stockout or usable_vcpu < 8:
        return PoolPlan(
            tier_name="fallback_cloud_run_jobs",
            backend="cloud_run_jobs",
            instance_count=0,
            machine_type=None,
            vcpus_total=max(usable_vcpu, 0),
            max_mutants_per_function=25,
            notes="Usable vCPUs < 8 or Spot stockout: use Cloud Run Jobs with 25-mutant cap.",
        )
    if usable_vcpu >= 64:
        return PoolPlan(
            tier_name="tier_64_vcpu",
            backend="spot_vm",
            instance_count=2,
            machine_type="c2d-highcpu-32",
            vcpus_total=64,
            max_mutants_per_function=40,
            notes="2 x c2d-highcpu-32 Spot (~8h wall clock for full sweep).",
        )
    if usable_vcpu >= 32:
        return PoolPlan(
            tier_name="tier_32_vcpu",
            backend="spot_vm",
            instance_count=1,
            machine_type="c2d-highcpu-32",
            vcpus_total=32,
            max_mutants_per_function=40,
            notes="1 x c2d-highcpu-32 Spot (~16h wall clock for full sweep).",
        )
    if usable_vcpu >= 16:
        return PoolPlan(
            tier_name="tier_16_vcpu",
            backend="spot_vm",
            instance_count=2,
            machine_type="c2d-highcpu-8",
            vcpus_total=16,
            max_mutants_per_function=40,
            notes="2 x c2d-highcpu-8 Spot (~32h wall clock for full sweep).",
        )
    return PoolPlan(
        tier_name="tier_8_vcpu",
        backend="spot_vm",
        instance_count=1,
        machine_type="c2d-highcpu-8",
        vcpus_total=8,
        max_mutants_per_function=40,
        notes="1 x c2d-highcpu-8 Spot (~65h wall clock; within 8-vCPU ceiling).",
    )
