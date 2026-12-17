"""Spot VM worker loop with LOCKED sentinel gate, BigQuery JSONL output, and idle self-shutdown."""

from __future__ import annotations

import json
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from mutantbench.grade.scoring import grade_suite
from mutantbench.mutate.operators import Mutant
from mutantbench.sandbox.runner import SandboxRunner

DEFAULT_IDLE_SHUTDOWN_SECONDS = 600


def should_self_shutdown(
    idle_seconds: float, threshold: int = DEFAULT_IDLE_SHUTDOWN_SECONDS
) -> bool:
    """Return True once the worker queue has remained empty past the idle threshold."""
    return idle_seconds >= threshold


@dataclass(frozen=True)
class ExecutionJob:
    generation_id: str
    variant_id: str
    task_id: str
    model: str
    package_dir: Path
    module_relpath: str
    function_name: str
    start_line: int
    end_line: int
    test_code: str
    mutants: list[Mutant]
    unmutated_module_source: str | None = None
    original_function_name: str | None = None
    env_name: str | None = None


class JobQueue(Protocol):
    def pop(self) -> ExecutionJob | None: ...


@dataclass(frozen=True)
class WorkerRunSummary:
    jobs_processed: int
    executions_jsonl: Path
    mutant_results_jsonl: Path
    stopped_reason: Literal["lock_sentinel", "idle_timeout", "max_jobs_reached"]
    shutdown_triggered: bool


def default_poweroff_hook() -> None:
    """Layer 2 auto-teardown on Spot VMs (triggers instance_termination_action=DELETE)."""
    subprocess.run(["sudo", "poweroff"], check=False)


def run_worker_loop(
    queue: JobQueue,
    runner: SandboxRunner,
    output_dir: Path,
    *,
    lock_check: Callable[[], bool] | None = None,
    idle_threshold_seconds: int = DEFAULT_IDLE_SHUTDOWN_SECONDS,
    poll_interval_seconds: float = 5.0,
    max_jobs: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    shutdown_hook: Callable[[], None] | None = None,
    flakiness_runs: int = 3,
    per_mutant_timeout_seconds: int = 15,
    workers: int = 1,
) -> WorkerRunSummary:
    """Consume grading jobs, write BigQuery-ready JSONL shards, and self-shutdown when idle."""
    output_dir.mkdir(parents=True, exist_ok=True)
    executions_path = output_dir / "executions.jsonl"
    mutant_results_path = output_dir / "mutant_results.jsonl"

    jobs_done = 0
    idle_seconds = 0.0
    stopped_reason: Literal["lock_sentinel", "idle_timeout", "max_jobs_reached"] = "idle_timeout"
    shutdown_triggered = False

    def _grade_and_format(job: ExecutionJob) -> tuple[dict[str, object], list[dict[str, object]]]:
        t0 = time.perf_counter()
        report = grade_suite(
            runner=runner,
            package_dir=job.package_dir,
            module_relpath=job.module_relpath,
            target_function=job.function_name,
            start_line=job.start_line,
            end_line=job.end_line,
            test_code=job.test_code,
            mutants=job.mutants,
            unmutated_module_source=job.unmutated_module_source,
            original_function_name=job.original_function_name,
            flakiness_runs=flakiness_runs,
            per_mutant_timeout_seconds=per_mutant_timeout_seconds,
            env_name=job.env_name,
        )
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        run_date = datetime.now(UTC).date().isoformat()
        execution_id = f"exec-{uuid.uuid4().hex[:12]}"
        exec_row: dict[str, object] = {
            "run_date": run_date,
            "execution_id": execution_id,
            "generation_id": job.generation_id,
            "variant_id": job.variant_id,
            "task_id": job.task_id,
            "model": job.model,
            "valid": report.valid,
            "validity_failure": report.validity.failure_reason,
            "line_coverage": report.coverage.line_coverage,
            "branch_coverage": report.coverage.branch_coverage,
            "raw_kill_rate": report.raw_kill_rate,
            "killable_kill_rate": report.killable_kill_rate,
            "sandbox_startup_ms": elapsed_ms,
        }
        mut_rows: list[dict[str, object]] = [
            {
                "run_date": run_date,
                "execution_id": execution_id,
                "generation_id": job.generation_id,
                "task_id": job.task_id,
                "model": job.model,
                "mutant_id": mres.mutant_id,
                "operator": mres.operator,
                "outcome": mres.outcome,
                "duration_ms": mres.duration_ms,
            }
            for mres in report.mutant_results
        ]
        return exec_row, mut_rows

    if workers <= 1:
        with (
            executions_path.open("a", encoding="utf-8") as efh,
            mutant_results_path.open("a", encoding="utf-8") as mfh,
        ):
            while True:
                if lock_check is not None and lock_check():
                    stopped_reason = "lock_sentinel"
                    break
                if max_jobs is not None and jobs_done >= max_jobs:
                    stopped_reason = "max_jobs_reached"
                    break

                job = queue.pop()
                if job is None:
                    if should_self_shutdown(idle_seconds, idle_threshold_seconds):
                        stopped_reason = "idle_timeout"
                        if shutdown_hook is not None:
                            shutdown_hook()
                            shutdown_triggered = True
                        break
                    sleep_fn(poll_interval_seconds)
                    idle_seconds += poll_interval_seconds
                    continue

                idle_seconds = 0.0
                exec_row, mut_rows = _grade_and_format(job)
                efh.write(json.dumps(exec_row) + "\n")
                efh.flush()
                for mrow in mut_rows:
                    mfh.write(json.dumps(mrow) + "\n")
                mfh.flush()
                jobs_done += 1
    else:
        state_lock = threading.Lock()
        stop_event = threading.Event()
        claimed = 0

        def _worker_thread(efh_w: object, mfh_w: object) -> None:
            nonlocal jobs_done, claimed, stopped_reason
            while not stop_event.is_set():
                with state_lock:
                    if lock_check is not None and lock_check():
                        stopped_reason = "lock_sentinel"
                        stop_event.set()
                        return
                    if max_jobs is not None and claimed >= max_jobs:
                        stopped_reason = "max_jobs_reached"
                        stop_event.set()
                        return
                    job = queue.pop()
                    if job is None:
                        return
                    claimed += 1

                exec_row, mut_rows = _grade_and_format(job)
                with state_lock:
                    efh.write(json.dumps(exec_row) + "\n")
                    efh.flush()
                    for mrow in mut_rows:
                        mfh.write(json.dumps(mrow) + "\n")
                    mfh.flush()
                    jobs_done += 1

        with (
            executions_path.open("a", encoding="utf-8") as efh,
            mutant_results_path.open("a", encoding="utf-8") as mfh,
            ThreadPoolExecutor(max_workers=workers) as pool,
        ):
            futures = [pool.submit(_worker_thread, efh, mfh) for _ in range(workers)]
            for fut in futures:
                fut.result()

        if stopped_reason == "idle_timeout" and shutdown_hook is not None:
            shutdown_hook()
            shutdown_triggered = True

    return WorkerRunSummary(
        jobs_processed=jobs_done,
        executions_jsonl=executions_path,
        mutant_results_jsonl=mutant_results_path,
        stopped_reason=stopped_reason,
        shutdown_triggered=shutdown_triggered,
    )
