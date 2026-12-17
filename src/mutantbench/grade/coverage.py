"""Target-function line and branch coverage extraction via coverage.py JSON."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from mutantbench.sandbox.runner import SandboxRunner


@dataclass(frozen=True)
class FunctionCoverage:
    line_coverage: float
    branch_coverage: float
    executed_lines: int
    total_lines: int
    executed_branches: int
    total_branches: int


def parse_function_coverage(
    coverage_json_text: str,
    *,
    module_relpath: str,
    start_line: int,
    end_line: int,
) -> FunctionCoverage:
    """Extract line and branch coverage strictly within [start_line, end_line] of target module."""
    data = json.loads(coverage_json_text)
    files: dict[str, dict[str, object]] = data.get("files", {})
    norm_target = module_relpath.replace("\\", "/")

    matched_entry: dict[str, object] | None = None
    for file_path, entry in files.items():
        if file_path.replace("\\", "/").endswith(norm_target):
            matched_entry = entry
            break

    if matched_entry is None:
        return FunctionCoverage(0.0, 0.0, 0, 0, 0, 0)

    exec_lines = [
        int(ln)
        for ln in matched_entry.get("executed_lines", [])  # type: ignore[union-attr]
        if start_line <= int(ln) <= end_line
    ]
    miss_lines = [
        int(ln)
        for ln in matched_entry.get("missing_lines", [])  # type: ignore[union-attr]
        if start_line <= int(ln) <= end_line
    ]
    total_lines = len(exec_lines) + len(miss_lines)
    line_cov = len(exec_lines) / total_lines if total_lines > 0 else 0.0

    raw_exec_br = matched_entry.get("executed_branches", [])
    raw_miss_br = matched_entry.get("missing_branches", [])
    exec_br = [
        br
        for br in (raw_exec_br if isinstance(raw_exec_br, list) else [])
        if isinstance(br, list) and br and start_line <= int(br[0]) <= end_line
    ]
    miss_br = [
        br
        for br in (raw_miss_br if isinstance(raw_miss_br, list) else [])
        if isinstance(br, list) and br and start_line <= int(br[0]) <= end_line
    ]
    total_br = len(exec_br) + len(miss_br)
    branch_cov = len(exec_br) / total_br if total_br > 0 else line_cov

    return FunctionCoverage(
        line_coverage=round(line_cov, 6),
        branch_coverage=round(branch_cov, 6),
        executed_lines=len(exec_lines),
        total_lines=total_lines,
        executed_branches=len(exec_br),
        total_branches=total_br,
    )


def measure_function_coverage(
    *,
    runner: SandboxRunner,
    package_dir: Path,
    test_code: str,
    module_relpath: str,
    start_line: int,
    end_line: int,
    unmutated_module_source: str | None = None,
    timeout_seconds: int = 20,
    env_name: str | None = None,
) -> FunctionCoverage:
    res = runner.run_pytest(
        package_dir=package_dir,
        test_code=test_code,
        module_relpath=module_relpath if unmutated_module_source is not None else None,
        module_override_source=unmutated_module_source,
        collect_coverage=True,
        fail_fast=False,
        timeout_seconds=timeout_seconds,
        env_name=env_name,
    )
    if res.returncode != 0 or not res.coverage_json:
        return FunctionCoverage(0.0, 0.0, 0, 0, 0, 0)
    return parse_function_coverage(
        res.coverage_json,
        module_relpath=module_relpath,
        start_line=start_line,
        end_line=end_line,
    )
