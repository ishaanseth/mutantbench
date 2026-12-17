"""Validity gate: AST parse, anti-mocking/anti-network check, and 3x flakiness pass."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from mutantbench.sandbox.runner import SandboxRunner

FORBIDDEN_TEST_IMPORTS = {"socket", "urllib", "requests", "httpx", "subprocess"}


@dataclass(frozen=True)
class ValidityReport:
    valid: bool
    passes_completed: int
    required_passes: int
    failure_reason: str | None = None


def check_static_suite_safety(test_code: str, target_function: str) -> str | None:
    """Reject syntax errors, network/subprocess imports, and mocking/patching of target."""
    try:
        tree = ast.parse(test_code)
    except SyntaxError as exc:
        return f"syntax_error: {exc.msg} (line {exc.lineno})"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_TEST_IMPORTS:
                    return f"forbidden_import: {root}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in FORBIDDEN_TEST_IMPORTS:
                return f"forbidden_import: {root}"
        elif isinstance(node, ast.Call):
            func_text = ast.unparse(node.func)
            if any(tok in func_text for tok in ("patch", "setattr")):
                args_text = " ".join(ast.unparse(a) for a in node.args)
                if target_function in args_text:
                    return f"target_mocking_detected: {func_text}({args_text})"
    return None


def validate_test_suite(
    *,
    runner: SandboxRunner,
    package_dir: Path,
    test_code: str,
    target_function: str,
    flakiness_runs: int = 3,
    timeout_seconds: int = 20,
) -> ValidityReport:
    """Run static safety checks followed by ``flakiness_runs`` consecutive unmutated passes."""
    static_err = check_static_suite_safety(test_code, target_function)
    if static_err is not None:
        return ValidityReport(
            valid=False,
            passes_completed=0,
            required_passes=flakiness_runs,
            failure_reason=static_err,
        )

    for attempt in range(1, flakiness_runs + 1):
        res = runner.run_pytest(
            package_dir=package_dir,
            test_code=test_code,
            collect_coverage=False,
            fail_fast=True,
            timeout_seconds=timeout_seconds,
        )
        if res.timed_out:
            return ValidityReport(
                valid=False,
                passes_completed=attempt - 1,
                required_passes=flakiness_runs,
                failure_reason=f"timeout_on_run_{attempt}",
            )
        if res.returncode != 0:
            interesting = [
                ln.strip()
                for ln in (res.stdout + "\n" + res.stderr).splitlines()
                if ln.lstrip().startswith(("E ", "FAILED ", "ERROR "))
            ]
            summary = " | ".join(interesting)[:400] if interesting else res.stdout.strip()[:400]
            return ValidityReport(
                valid=False,
                passes_completed=attempt - 1,
                required_passes=flakiness_runs,
                failure_reason=f"failed_on_run_{attempt}: {summary}",
            )

    return ValidityReport(
        valid=True,
        passes_completed=flakiness_runs,
        required_passes=flakiness_runs,
        failure_reason=None,
    )
