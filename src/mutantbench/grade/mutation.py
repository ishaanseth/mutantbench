"""Sequential sandboxed mutant execution (`pytest -x` with per-mutant timeout)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from mutantbench.mutate.operators import Mutant
from mutantbench.sandbox.runner import SandboxRunner

MutantOutcome = Literal["killed", "survived", "timeout"]


@dataclass(frozen=True)
class MutantRunResult:
    mutant_id: str
    operator: str
    line: int
    description: str
    outcome: MutantOutcome
    duration_ms: int


def execute_mutants(
    *,
    runner: SandboxRunner,
    package_dir: Path,
    module_relpath: str,
    test_code: str,
    mutants: list[Mutant],
    per_mutant_timeout_seconds: int = 15,
    env_name: str | None = None,
) -> list[MutantRunResult]:
    """Run generated test suite against each mutant and record killed/survived/timeout."""
    results: list[MutantRunResult] = []
    for mutant in mutants:
        res = runner.run_pytest(
            package_dir=package_dir,
            test_code=test_code,
            module_relpath=module_relpath,
            module_override_source=mutant.mutated_source,
            collect_coverage=False,
            fail_fast=True,
            timeout_seconds=per_mutant_timeout_seconds,
            env_name=env_name,
        )
        if res.timed_out:
            outcome: MutantOutcome = "timeout"
        elif res.returncode != 0:
            outcome = "killed"
        else:
            outcome = "survived"
        results.append(
            MutantRunResult(
                mutant_id=mutant.mutant_id,
                operator=mutant.operator,
                line=mutant.line,
                description=mutant.description,
                outcome=outcome,
                duration_ms=res.duration_ms,
            )
        )
    return results
