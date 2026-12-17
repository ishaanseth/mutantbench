"""Unit tests for Day 6: Split O variants, pilot calibrator, worker loop, and BQ load jobs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from mutantbench.config import (
    default_repo_root,
    load_budgets_config,
    load_models_config,
    load_pricing_config,
    load_selection_config,
)
from mutantbench.grade.scoring import grade_suite
from mutantbench.llm.guard import BudgetGuard
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.llm.pilot import run_pilot
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.sampling import sample_mutants
from mutantbench.obfuscate.rename import obfuscate_function
from mutantbench.obfuscate.variants import build_task_variants
from mutantbench.queue.local import LocalQueue
from mutantbench.queue.worker import ExecutionJob, run_worker_loop
from mutantbench.sandbox.runner import LocalSubprocessSandboxRunner, SandboxRunResult
from mutantbench.select.static_filters import analyze_function, extract_function_node
from mutantbench.store.bq import load_jsonl_to_bigquery, load_table_schema

TOY_PKG = default_repo_root() / "tests" / "fixtures" / "toy_pkg"
TOY_REL = "toy_pkg/intervals.py"
TOY_FN = "merge_weighted_intervals"


def _seed_manifests(tmp_path: Path) -> tuple[Path, Path]:
    src = (TOY_PKG / TOY_REL).read_text(encoding="utf-8")
    metrics = analyze_function(src, TOY_FN, load_selection_config().function_filter)

    snap_manifest = tmp_path / "snapshot_manifest.json"
    snap_manifest.write_text(
        json.dumps(
            [
                {
                    "name": "toy_pkg",
                    "version": "0.1.0",
                    "split": "P",
                    "sdist_filename": "toy_pkg-0.1.0.tar.gz",
                    "sdist_sha256": "a" * 64,
                    "archive_path": str(tmp_path / "toy_pkg-0.1.0.tar.gz"),
                    "extracted_dir": str(TOY_PKG),
                    "gcs_raw_uri": "gs://mutantbench-ishaanseth-mb-artifacts/raw/toy_pkg/0.1.0/toy_pkg-0.1.0.tar.gz",
                    "test_file_count": 1,
                }
            ]
        ),
        encoding="utf-8",
    )

    tasks_manifest = tmp_path / "tasks_manifest.json"
    tasks_manifest.write_text(
        json.dumps(
            [
                {
                    "task_id": "toy_pkg==0.1.0:toy_pkg/intervals.py:merge_weighted_intervals",
                    "package": "toy_pkg",
                    "version": "0.1.0",
                    "split": "P",
                    "module_relpath": TOY_REL,
                    "function_name": TOY_FN,
                    "start_line": metrics.start_line,
                    "end_line": metrics.end_line,
                    "loc": metrics.loc,
                    "cyclomatic_complexity": metrics.cyclomatic_complexity,
                    "reference_line_coverage": 0.9,
                    "reference_branch_coverage": 0.85,
                    "mutants_total": 61,
                    "mutants_sampled": 20,
                }
            ]
        ),
        encoding="utf-8",
    )
    return tasks_manifest, snap_manifest


def test_split_o_variants_and_offline_pilot_calibration(tmp_path: Path) -> None:
    tasks_manifest, snap_manifest = _seed_manifests(tmp_path)

    variants, mutants_written = build_task_variants(
        tasks_manifest,
        snap_manifest,
        tmp_path / "variants",
        max_obfuscated_per_split=10,
        max_mutants=20,
        seed=42,
    )
    assert len(variants) == 2
    orig = [v for v in variants if not v.obfuscated][0]
    obf = [v for v in variants if v.obfuscated][0]
    assert obf.split == "O"
    assert obf.function_name == "fn_0"
    assert obf.mutants_sampled == orig.mutants_sampled == 20
    assert mutants_written == 40

    pricing = load_pricing_config()
    models_cfg = load_models_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(tmp_path / "pilot_ledger.sqlite3")
    guard = BudgetGuard(pricing, budgets, ledger)

    calibs = run_pilot(
        tmp_path / "variants" / "task_variants.json",
        snap_manifest,
        tmp_path / "pilot",
        models=["gemini-2.5-flash-lite", "gemini-3.1-flash-lite"],
        live=False,
        ledger=ledger,
        pricing_cfg=pricing,
        models_cfg=models_cfg,
        budgets_cfg=budgets,
        guard=guard,
        max_tasks_per_model=2,
    )
    assert len(calibs) == 2
    for c in calibs:
        assert c.tasks_run == 2
        assert c.parse_success_rate == 1.0
        assert c.p95_output_tokens >= c.p50_output_tokens > 0
    assert (tmp_path / "pilot" / "pilot_calibration.json").is_file()
    gen_lines = (tmp_path / "pilot" / "generations.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(gen_lines) == 4


class _FastMockSandbox:
    def run_pytest(
        self,
        *,
        package_dir: Path,
        test_code: str | None = None,
        module_relpath: str | None = None,
        module_override_source: str | None = None,
        collect_coverage: bool = False,
        fail_fast: bool = False,
        timeout_seconds: int | None = None,
        extra_pythonpath_rel: str | None = None,
        env_name: str | None = None,
    ) -> SandboxRunResult:
        if collect_coverage:
            cov = {"files": {TOY_REL: {"executed_lines": [10, 11, 12], "missing_lines": []}}}
            return SandboxRunResult(0, "1 passed", "", False, 15, coverage_json=json.dumps(cov))
        # Mutants fail (killed), original code passes
        rc = 1 if module_override_source is not None else 0
        return SandboxRunResult(rc, "ok", "", False, 10)


def test_worker_loop_grades_triggers_idle_shutdown_and_respects_lock(tmp_path: Path) -> None:
    src = (TOY_PKG / TOY_REL).read_text(encoding="utf-8")
    mutants = sample_mutants(generate_mutants(src, TOY_FN), max_mutants=3, seed=42)

    q: LocalQueue[ExecutionJob] = LocalQueue()
    q.push(
        ExecutionJob(
            generation_id="gen-1",
            variant_id="v1",
            task_id="t1",
            model="gemini-2.5-flash-lite",
            package_dir=TOY_PKG,
            module_relpath=TOY_REL,
            function_name=TOY_FN,
            start_line=10,
            end_line=12,
            test_code="def test_ok(): assert True\n",
            mutants=mutants,
        )
    )

    shutdown_called = False

    def _on_shutdown() -> None:
        nonlocal shutdown_called
        shutdown_called = True

    summary = run_worker_loop(
        q,
        _FastMockSandbox(),
        tmp_path / "out",
        idle_threshold_seconds=600,
        poll_interval_seconds=200.0,
        sleep_fn=lambda _: None,
        shutdown_hook=_on_shutdown,
        flakiness_runs=1,
    )
    assert summary.jobs_processed == 1
    assert summary.stopped_reason == "idle_timeout"
    assert summary.shutdown_triggered is True
    assert shutdown_called is True

    # Verify JSONL rows conform to BigQuery schema column names
    exec_row = json.loads(summary.executions_jsonl.read_text(encoding="utf-8").splitlines()[0])
    exec_cols = {c["name"] for c in load_table_schema("executions")}
    assert set(exec_row.keys()) == exec_cols

    mut_rows = [
        json.loads(ln)
        for ln in summary.mutant_results_jsonl.read_text(encoding="utf-8").splitlines()
    ]
    assert len(mut_rows) == 3
    mut_cols = {c["name"] for c in load_table_schema("mutant_results")}
    assert set(mut_rows[0].keys()) == mut_cols

    # Verify LOCKED sentinel halts immediately without processing queued jobs
    q2: LocalQueue[ExecutionJob] = LocalQueue()
    q2.push(
        ExecutionJob(
            generation_id="gen-2",
            variant_id="v1",
            task_id="t1",
            model="gemini-2.5-flash-lite",
            package_dir=TOY_PKG,
            module_relpath=TOY_REL,
            function_name=TOY_FN,
            start_line=10,
            end_line=12,
            test_code="def test_ok(): assert True\n",
            mutants=mutants,
        )
    )
    locked_summary = run_worker_loop(
        q2,
        _FastMockSandbox(),
        tmp_path / "out_locked",
        lock_check=lambda: True,
        sleep_fn=lambda _: None,
    )
    assert locked_summary.jobs_processed == 0
    assert locked_summary.stopped_reason == "lock_sentinel"


@dataclass
class _FakeLoadJobConfig:
    source_format: str
    write_disposition: str
    autodetect: bool
    ignore_unknown_values: bool = False


class _FakeLoadJob:
    job_id = "bq-free-load-123"

    def result(self) -> None:
        return None


class _FakeBQLoader:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, _FakeLoadJobConfig]] = []

    def load_table_from_uri(
        self, uri: str, table_id: str, job_config: _FakeLoadJobConfig
    ) -> _FakeLoadJob:
        self.calls.append((uri, table_id, job_config))
        return _FakeLoadJob()


def test_bigquery_ingestion_uses_free_load_jobs_not_streaming() -> None:
    loader = _FakeBQLoader()
    job_id = load_jsonl_to_bigquery(
        table_name="executions",
        gcs_uri="gs://mutantbench-ishaanseth-mb-artifacts/results/r1/executions.jsonl",
        bq_client=loader,
        job_config_factory=_FakeLoadJobConfig,
    )
    assert job_id == "bq-free-load-123"
    assert len(loader.calls) == 1
    uri, table_id, cfg = loader.calls[0]
    assert table_id == "mutantbench-ishaanseth.mutantbench.executions"
    assert cfg.source_format == "NEWLINE_DELIMITED_JSON"
    assert cfg.write_disposition == "WRITE_APPEND"
    assert cfg.autodetect is False
    assert cfg.ignore_unknown_values is True


def test_split_o_obfuscated_suite_grades_cleanly_in_real_subprocess_sandbox() -> None:
    """Prove Split O (`fn_0`) passes 3x validity, coverage, and mutants despite __init__ export."""
    orig_src = (TOY_PKG / TOY_REL).read_text(encoding="utf-8")
    obf = obfuscate_function(orig_src, TOY_FN)
    fn_node = extract_function_node(obf.obfuscated_source, obf.obfuscated_function)
    obf_mutants = sample_mutants(
        generate_mutants(obf.obfuscated_source, obf.obfuscated_function),
        max_mutants=5,
        seed=42,
    )
    obf_test_code = (
        "import pytest\n"
        "from toy_pkg.intervals import fn_0\n\n"
        "def test_obf_behavior() -> None:\n"
        "    assert fn_0([]) == []\n"
        "    assert fn_0([(1, 3, 2.0), (3, 5, 4.0), (10, 11, 1.0)], 0.5, 0) == [\n"
        "        (1, 5, 3.0), (10, 11, 1.0)\n"
        "    ]\n"
        "    with pytest.raises(ValueError):\n"
        "        fn_0([(5, 2, 1.0)])\n"
        "    with pytest.raises(ValueError):\n"
        "        fn_0([(1, 2, 1.0)], 0.0, -1)\n"
    )
    report = grade_suite(
        runner=LocalSubprocessSandboxRunner(timeout_seconds=20),
        package_dir=TOY_PKG,
        module_relpath=TOY_REL,
        target_function=obf.obfuscated_function,
        start_line=fn_node.lineno,
        end_line=fn_node.end_lineno or fn_node.lineno,
        test_code=obf_test_code,
        mutants=obf_mutants,
        unmutated_module_source=obf.obfuscated_source,
        original_function_name=TOY_FN,
        flakiness_runs=2,
    )
    assert report.valid is True
    assert report.coverage.line_coverage >= 0.80
    assert report.raw_kill_rate >= 0.60

    # Leaking the original function symbol inside an obfuscated test suite must be rejected
    leaked_code = "from toy_pkg.intervals import merge_weighted_intervals\ndef test_x(): pass\n"
    leaked = grade_suite(
        runner=LocalSubprocessSandboxRunner(timeout_seconds=10),
        package_dir=TOY_PKG,
        module_relpath=TOY_REL,
        target_function=obf.obfuscated_function,
        start_line=fn_node.lineno,
        end_line=fn_node.end_lineno or fn_node.lineno,
        test_code=leaked_code,
        mutants=obf_mutants,
        unmutated_module_source=obf.obfuscated_source,
        original_function_name=TOY_FN,
        flakiness_runs=1,
    )
    assert leaked.valid is False
    assert leaked.validity.failure_reason is not None
    assert "leaked_original_symbol_in_obfuscated_test" in leaked.validity.failure_reason
