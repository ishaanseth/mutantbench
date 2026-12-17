"""Aggregate grading score computation (validity, raw kill rate, killable kill rate, gap)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mutantbench.grade.coverage import FunctionCoverage, measure_function_coverage
from mutantbench.grade.mutation import MutantRunResult, execute_mutants
from mutantbench.grade.validity import ValidityReport, validate_test_suite
from mutantbench.mutate.operators import Mutant
from mutantbench.sandbox.runner import SandboxRunner


@dataclass(frozen=True)
class SuiteGradeReport:
    valid: bool
    validity: ValidityReport
    coverage: FunctionCoverage
    mutants_total: int
    mutants_killed: int
    mutants_timeout: int
    mutants_survived: int
    raw_kill_rate: float
    killable_kill_rate: float
    coverage_mutation_gap: float
    mutant_results: list[MutantRunResult]


def compute_scores(
    *,
    validity: ValidityReport,
    coverage: FunctionCoverage,
    mutant_results: list[MutantRunResult],
    killable_mutant_ids: set[str] | None = None,
) -> SuiteGradeReport:
    """Compute raw and killable mutation kill rates; invalid suites score 0.0."""
    total = len(mutant_results)
    if not validity.valid or total == 0:
        return SuiteGradeReport(
            valid=validity.valid,
            validity=validity,
            coverage=coverage,
            mutants_total=total,
            mutants_killed=0,
            mutants_timeout=0,
            mutants_survived=total,
            raw_kill_rate=0.0,
            killable_kill_rate=0.0,
            coverage_mutation_gap=round(coverage.line_coverage, 6),
            mutant_results=mutant_results,
        )

    killed_ids = {r.mutant_id for r in mutant_results if r.outcome in ("killed", "timeout")}
    killed = sum(1 for r in mutant_results if r.outcome == "killed")
    timed_out = sum(1 for r in mutant_results if r.outcome == "timeout")
    survived = sum(1 for r in mutant_results if r.outcome == "survived")

    raw_rate = (killed + timed_out) / total
    if killable_mutant_ids is not None:
        denom = len(killable_mutant_ids)
        killable_rate = len(killed_ids & killable_mutant_ids) / denom if denom > 0 else 0.0
    else:
        killable_rate = raw_rate

    return SuiteGradeReport(
        valid=True,
        validity=validity,
        coverage=coverage,
        mutants_total=total,
        mutants_killed=killed,
        mutants_timeout=timed_out,
        mutants_survived=survived,
        raw_kill_rate=round(raw_rate, 6),
        killable_kill_rate=round(killable_rate, 6),
        coverage_mutation_gap=round(coverage.line_coverage - raw_rate, 6),
        mutant_results=mutant_results,
    )


def grade_suite(
    *,
    runner: SandboxRunner,
    package_dir: Path,
    module_relpath: str,
    target_function: str,
    start_line: int,
    end_line: int,
    test_code: str,
    mutants: list[Mutant],
    killable_mutant_ids: set[str] | None = None,
    flakiness_runs: int = 3,
    per_mutant_timeout_seconds: int = 15,
) -> SuiteGradeReport:
    """Execute the 3-stage grading pipeline: validity gate -> coverage -> mutation."""
    validity = validate_test_suite(
        runner=runner,
        package_dir=package_dir,
        test_code=test_code,
        target_function=target_function,
        flakiness_runs=flakiness_runs,
    )
    if not validity.valid:
        empty_cov = FunctionCoverage(0.0, 0.0, 0, 0, 0, 0)
        return compute_scores(
            validity=validity,
            coverage=empty_cov,
            mutant_results=[],
            killable_mutant_ids=killable_mutant_ids,
        )

    cov = measure_function_coverage(
        runner=runner,
        package_dir=package_dir,
        test_code=test_code,
        module_relpath=module_relpath,
        start_line=start_line,
        end_line=end_line,
    )
    mutant_results = execute_mutants(
        runner=runner,
        package_dir=package_dir,
        module_relpath=module_relpath,
        test_code=test_code,
        mutants=mutants,
        per_mutant_timeout_seconds=per_mutant_timeout_seconds,
    )
    return compute_scores(
        validity=validity,
        coverage=cov,
        mutant_results=mutant_results,
        killable_mutant_ids=killable_mutant_ids,
    )
