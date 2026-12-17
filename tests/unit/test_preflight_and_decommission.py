"""Unit tests for GCP quota preflight fallback ladder and Day-85 decommission."""

from __future__ import annotations

from datetime import date

from mutantbench.infra.decommission import (
    CREDIT_EXPIRY_DATE,
    CREDIT_START_DATE,
    DECOMMISSION_DEADLINE,
    check_always_free_compliance,
    evaluate_decommission_status,
)
from mutantbench.infra.preflight import (
    DEFAULT_PROJECT_ID,
    DEFAULT_REGION,
    DEFAULT_ZONE,
    parse_quota_payloads,
)
from mutantbench.infra.teardown import build_teardown_commands
from mutantbench.store.bq import load_table_schema


def _region_payload(cpus: int, preemptible: int, c2d: int, ssd_gb: int = 250) -> dict[str, object]:
    return {
        "quotas": [
            {"metric": "CPUS", "limit": cpus, "usage": 0},
            {"metric": "PREEMPTIBLE_CPUS", "limit": preemptible, "usage": 0},
            {"metric": "C2D_CPUS", "limit": c2d, "usage": 0},
            {"metric": "SSD_TOTAL_GB", "limit": ssd_gb, "usage": 0},
        ]
    }


def _project_payload(all_regions: int) -> dict[str, object]:
    return {"quotas": [{"metric": "CPUS_ALL_REGIONS", "limit": all_regions, "usage": 0}]}


def test_quota_fallback_ladder_all_tiers() -> None:
    s64 = parse_quota_payloads(_region_payload(72, 64, 64), _project_payload(100))
    assert s64.usable_vcpu == 64
    assert s64.pool_plan.tier_name == "tier_64_vcpu"
    assert s64.pool_plan.instance_count == 2
    assert s64.pool_plan.machine_type == "c2d-highcpu-32"

    s32 = parse_quota_payloads(_region_payload(32, 0, 32), _project_payload(64))
    assert s32.usable_vcpu == 32
    assert s32.pool_plan.tier_name == "tier_32_vcpu"

    s16 = parse_quota_payloads(_region_payload(24, 16, 24), _project_payload(32))
    assert s16.usable_vcpu == 16
    assert s16.pool_plan.instance_count == 2
    assert s16.pool_plan.machine_type == "c2d-highcpu-8"

    s8 = parse_quota_payloads(_region_payload(8, 8, 8), _project_payload(8))
    assert s8.usable_vcpu == 8
    assert s8.pool_plan.tier_name == "tier_8_vcpu"
    assert s8.pool_plan.max_mutants_per_function == 40

    s_low = parse_quota_payloads(_region_payload(4, 4, 4), _project_payload(8))
    assert s_low.usable_vcpu == 4
    assert s_low.pool_plan.backend == "cloud_run_jobs"
    assert s_low.pool_plan.max_mutants_per_function == 25

    s_stockout = parse_quota_payloads(
        _region_payload(64, 64, 64), _project_payload(64), spot_stockout=True
    )
    assert s_stockout.pool_plan.backend == "cloud_run_jobs"
    assert s_stockout.pool_plan.max_mutants_per_function == 25


def test_decommission_deadline_hardcoded_and_compliance() -> None:
    assert CREDIT_START_DATE == date(2026, 12, 16)
    assert CREDIT_EXPIRY_DATE == date(2027, 3, 18)
    assert DECOMMISSION_DEADLINE == date(2027, 3, 11)

    before = evaluate_decommission_status(as_of=date(2026, 12, 17))
    assert before.days_until_deadline == 84
    assert before.action_required_now is False

    on_deadline = evaluate_decommission_status(as_of=date(2027, 3, 11))
    assert on_deadline.days_until_deadline == 0
    assert on_deadline.action_required_now is True

    assert check_always_free_compliance(gcs_gb=2.5, bq_gb=4.0, ar_gb=0.3, scheduler_jobs=2) == []
    violations = check_always_free_compliance(gcs_gb=6.0, bq_gb=12.0, ar_gb=0.8, scheduler_jobs=4)
    assert len(violations) == 4


def test_teardown_commands_cover_mig_instances_disks_and_cloud_run() -> None:
    plan = build_teardown_commands()
    joined = "\n".join(plan.commands)
    assert "instance-groups managed resize" in joined
    assert "labels.app=mutantbench" in joined
    assert "run jobs executions list" in joined


def test_measured_project_quota_selects_8_vcpu_spot_with_headroom() -> None:
    assert DEFAULT_PROJECT_ID == "mutantbench-ishaanseth"
    assert DEFAULT_REGION == "us-central1"
    assert DEFAULT_ZONE == "us-central1-a"

    snap = parse_quota_payloads(
        _region_payload(cpus=200, preemptible=0, c2d=100, ssd_gb=250),
        _project_payload(all_regions=12),
    )
    assert snap.usable_vcpu == 12
    assert snap.ssd_total_gb == 250
    assert snap.recommended_disk_type == "pd-balanced"
    assert snap.recommended_disk_size_gb == 30
    assert snap.pool_plan.tier_name == "tier_8_vcpu"
    assert snap.pool_plan.instance_count == 1
    assert snap.pool_plan.machine_type == "c2d-highcpu-8"
    assert snap.pool_plan.max_mutants_per_function == 40

    # Scales to c2d-highcpu-32 only once CPUS_ALL_REGIONS >= 32
    snap_32 = parse_quota_payloads(
        _region_payload(cpus=200, preemptible=0, c2d=100, ssd_gb=250),
        _project_payload(all_regions=32),
    )
    assert snap_32.pool_plan.machine_type == "c2d-highcpu-32"
    assert snap_32.pool_plan.instance_count == 1


def test_all_8_bigquery_schemas_define_partition_and_cluster_fields() -> None:
    all_tables = (
        "packages",
        "tasks",
        "task_variants",
        "mutants",
        "generations",
        "executions",
        "mutant_results",
        "llm_ledger",
    )
    clustered = {"generations", "executions", "mutant_results", "llm_ledger"}
    for tbl in all_tables:
        cols = {c["name"]: c["type"] for c in load_table_schema(tbl)}
        assert cols.get("run_date") == "DATE", f"{tbl} missing DATE run_date"
        if tbl in clustered:
            assert cols.get("model") == "STRING", f"{tbl} missing STRING model"
