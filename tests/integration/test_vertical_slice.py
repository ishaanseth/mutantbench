"""End-to-end Day 2-3 local vertical slice integration tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mutantbench.config import default_repo_root, load_pricing_config, load_selection_config
from mutantbench.grade.scoring import grade_suite
from mutantbench.llm.client import OfflineStubClient
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.sampling import sample_mutants
from mutantbench.prompts.builder import extract_python_code
from mutantbench.sandbox.limits import SandboxLimits
from mutantbench.sandbox.runner import (
    DockerSandboxRunner,
    LocalSubprocessSandboxRunner,
    is_docker_daemon_available,
)
from mutantbench.select.static_filters import analyze_function

TOY_PKG = default_repo_root() / "tests" / "fixtures" / "toy_pkg"
TOY_REL = "toy_pkg/intervals.py"
TOY_FN = "merge_weighted_intervals"


def test_vertical_slice_proves_strong_vs_weak_coverage_gap_and_mocking_rejection(
    tmp_path: Path,
) -> None:
    source = (TOY_PKG / TOY_REL).read_text(encoding="utf-8")
    selection = load_selection_config()
    pricing = load_pricing_config()
    ledger = SQLiteLedger(tmp_path / "slice_ledger.sqlite3")
    stub = OfflineStubClient(pricing_cfg=pricing, ledger=ledger)
    runner = LocalSubprocessSandboxRunner(timeout_seconds=20)

    metrics = analyze_function(source, TOY_FN, selection.function_filter)
    assert metrics.eligible is True

    all_mutants = generate_mutants(source, TOY_FN)
    sampled = sample_mutants(all_mutants, max_mutants=20, seed=42)
    assert len(sampled) == 20

    # 1. Strong test suite: valid 3x, high line coverage AND high mutation kill rate
    strong_resp = stub.generate_for_toy_pkg(profile="strong")
    strong_report = grade_suite(
        runner=runner,
        package_dir=TOY_PKG,
        module_relpath=TOY_REL,
        target_function=TOY_FN,
        start_line=metrics.start_line,
        end_line=metrics.end_line,
        test_code=extract_python_code(strong_resp.text),
        mutants=sampled,
    )
    assert strong_report.valid is True
    assert strong_report.validity.passes_completed == 3
    assert strong_report.coverage.line_coverage >= 0.90
    assert strong_report.raw_kill_rate >= 0.80

    # 2. Weak high-coverage suite: executes >=85% of lines but fails to kill many mutants
    weak_resp = stub.generate_for_toy_pkg(profile="weak_high_coverage")
    weak_report = grade_suite(
        runner=runner,
        package_dir=TOY_PKG,
        module_relpath=TOY_REL,
        target_function=TOY_FN,
        start_line=metrics.start_line,
        end_line=metrics.end_line,
        test_code=extract_python_code(weak_resp.text),
        mutants=sampled,
    )
    assert weak_report.valid is True
    assert weak_report.coverage.line_coverage >= 0.85
    assert weak_report.raw_kill_rate < strong_report.raw_kill_rate
    assert weak_report.coverage_mutation_gap > 0.25

    # 3. Cheating mocking suite: rejected immediately by validity gate with score 0.0
    cheat_resp = stub.generate_for_toy_pkg(profile="invalid_mocking")
    cheat_report = grade_suite(
        runner=runner,
        package_dir=TOY_PKG,
        module_relpath=TOY_REL,
        target_function=TOY_FN,
        start_line=metrics.start_line,
        end_line=metrics.end_line,
        test_code=extract_python_code(cheat_resp.text),
        mutants=sampled,
    )
    assert cheat_report.valid is False
    assert cheat_report.validity.failure_reason is not None
    assert "target_mocking_detected" in cheat_report.validity.failure_reason
    assert cheat_report.raw_kill_rate == 0.0

    # 4. Ledger recorded all 3 calls cleanly
    summary = ledger.summary()
    assert summary.total_calls == 3
    assert summary.spent_usd > 0.0


@pytest.mark.docker
def test_docker_sandbox_runs_strong_suite_in_container() -> None:
    """Executed in CI (ubuntu-latest with runc) or locally when Docker daemon is running."""
    if not is_docker_daemon_available():
        pytest.skip("Docker daemon is not running on this host; verified via CI ubuntu-latest runc")
    image = os.environ.get("MB_RUNNER_IMAGE", "mb-runner-base:ci")
    runtime = os.environ.get("SANDBOX_RUNTIME", "runc")
    runner = DockerSandboxRunner(
        image=image,
        limits=SandboxLimits(runtime=runtime, timeout_seconds=30),
    )
    ref_code = (TOY_PKG / "tests" / "test_intervals_ref.py").read_text(encoding="utf-8")
    res = runner.run_pytest(package_dir=TOY_PKG, test_code=ref_code, collect_coverage=True)
    assert res.returncode == 0
    assert res.coverage_json is not None
