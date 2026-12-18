"""Single-pass reference coverage + AST + libcst mutant task selection pipeline (Day 4-5)."""

from __future__ import annotations

import ast
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from mutantbench.config import FunctionFilterConfig
from mutantbench.discover.snapshot import SnapshottedPackage, load_snapshot_manifest
from mutantbench.envs.lockgen import env_dir_name
from mutantbench.grade.coverage import parse_function_coverage
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.sampling import sample_mutants
from mutantbench.sandbox.runner import SandboxRunner
from mutantbench.select.reference import meets_reference_coverage
from mutantbench.select.static_filters import analyze_function

SKIP_DIR_NAMES = {"tests", "test", "docs", "examples", "scripts", ".git", "__pycache__", "build"}
SKIP_FILE_NAMES = {"setup.py", "conftest.py", "_version.py", "__main__.py"}


@dataclass(frozen=True)
class SelectedTask:
    task_id: str
    package: str
    version: str
    split: str
    module_relpath: str
    function_name: str
    start_line: int
    end_line: int
    loc: int
    cyclomatic_complexity: int
    reference_line_coverage: float
    reference_branch_coverage: float
    mutants_total: int
    mutants_sampled: int


def discover_source_modules(package_root: Path) -> list[Path]:
    """Find candidate non-test Python source modules inside an extracted sdist."""
    src_root = package_root / "src" if (package_root / "src").is_dir() else package_root
    modules: list[Path] = []
    for py_file in sorted(src_root.rglob("*.py")):
        rel_parts = [p.lower() for p in py_file.relative_to(package_root).parts]
        if any(part in SKIP_DIR_NAMES for part in rel_parts[:-1]):
            continue
        if (
            py_file.name in SKIP_FILE_NAMES
            or py_file.name.startswith("test_")
            or py_file.name.endswith("_test.py")
        ):
            continue
        modules.append(py_file)
    return modules


def _list_top_level_functions(source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    return [
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")
    ]


def _select_for_snapshot(
    snap: SnapshottedPackage,
    *,
    filter_cfg: FunctionFilterConfig,
    runner: SandboxRunner,
    seed: int,
    timeout_seconds: int,
) -> tuple[list[SelectedTask], list[dict[str, object]]]:
    pkg_root = Path(snap.extracted_dir)
    if not pkg_root.is_dir():
        return [], []

    cov_run = runner.run_pytest(
        package_dir=pkg_root,
        test_code=None,
        collect_coverage=True,
        fail_fast=False,
        timeout_seconds=timeout_seconds,
        env_name=env_dir_name(snap.name, snap.version),
    )
    if cov_run.timed_out or not cov_run.coverage_json:
        print(
            f"[mb-select] {snap.name}=={snap.version} ({snap.split}): "
            f"rc={cov_run.returncode}, timed_out={cov_run.timed_out}, selected=0",
            flush=True,
        )
        return [], []

    pkg_tasks: list[SelectedTask] = []
    mutant_records: list[dict[str, object]] = []
    for mod_path in discover_source_modules(pkg_root):
        if len(pkg_tasks) >= filter_cfg.max_tasks_per_package:
            break
        source = mod_path.read_text(encoding="utf-8")
        relpath = mod_path.relative_to(pkg_root).as_posix()

        for fn_name in _list_top_level_functions(source):
            if len(pkg_tasks) >= filter_cfg.max_tasks_per_package:
                break
            metrics = analyze_function(source, fn_name, filter_cfg)
            if not metrics.eligible:
                continue

            fn_cov = parse_function_coverage(
                cov_run.coverage_json,
                module_relpath=relpath,
                start_line=metrics.start_line,
                end_line=metrics.end_line,
            )
            if not meets_reference_coverage(fn_cov.line_coverage, filter_cfg):
                continue

            all_mutants = generate_mutants(source, fn_name)
            if len(all_mutants) < filter_cfg.min_mutants:
                continue
            sampled = sample_mutants(all_mutants, max_mutants=filter_cfg.max_mutants, seed=seed)

            task_id = f"{snap.name}=={snap.version}:{relpath}:{fn_name}"
            pkg_tasks.append(
                SelectedTask(
                    task_id=task_id,
                    package=snap.name,
                    version=snap.version,
                    split=snap.split,
                    module_relpath=relpath,
                    function_name=fn_name,
                    start_line=metrics.start_line,
                    end_line=metrics.end_line,
                    loc=metrics.loc,
                    cyclomatic_complexity=metrics.cyclomatic_complexity,
                    reference_line_coverage=fn_cov.line_coverage,
                    reference_branch_coverage=fn_cov.branch_coverage,
                    mutants_total=len(all_mutants),
                    mutants_sampled=len(sampled),
                )
            )
            for m in sampled:
                mutant_records.append(
                    {
                        "task_id": task_id,
                        "mutant_id": m.mutant_id,
                        "operator": m.operator,
                        "line": m.line,
                        "description": m.description,
                        "mutated_source": m.mutated_source,
                    }
                )
    print(
        f"[mb-select] {snap.name}=={snap.version} ({snap.split}): "
        f"rc={cov_run.returncode}, selected={len(pkg_tasks)}",
        flush=True,
    )
    return pkg_tasks, mutant_records


def select_tasks_from_snapshots(
    snapshot_manifest_path: Path,
    output_dir: Path,
    *,
    filter_cfg: FunctionFilterConfig,
    runner: SandboxRunner,
    seed: int = 42,
    timeout_seconds: int = 180,
    workers: int = 1,
) -> tuple[list[SelectedTask], int]:
    """Select eligible functions across snapshotted packages using one coverage pass per package."""
    snapshots: list[SnapshottedPackage] = load_snapshot_manifest(snapshot_manifest_path)
    output_dir.mkdir(parents=True, exist_ok=True)

    if workers <= 1:
        per_snap = [
            _select_for_snapshot(
                snap,
                filter_cfg=filter_cfg,
                runner=runner,
                seed=seed,
                timeout_seconds=timeout_seconds,
            )
            for snap in snapshots
        ]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            per_snap = list(
                pool.map(
                    lambda snap: _select_for_snapshot(
                        snap,
                        filter_cfg=filter_cfg,
                        runner=runner,
                        seed=seed,
                        timeout_seconds=timeout_seconds,
                    ),
                    snapshots,
                )
            )

    selected_tasks: list[SelectedTask] = []
    mutants_written = 0
    mutants_jsonl = output_dir / "mutants.jsonl"
    with mutants_jsonl.open("w", encoding="utf-8") as mfh:
        for tasks_chunk, muts_chunk in per_snap:
            selected_tasks.extend(tasks_chunk)
            for rec in muts_chunk:
                mfh.write(json.dumps(rec) + "\n")
                mutants_written += 1

    manifest_path = output_dir / "tasks_manifest.json"
    manifest_path.write_text(
        json.dumps([asdict(t) for t in selected_tasks], indent=2) + "\n", encoding="utf-8"
    )
    return selected_tasks, mutants_written
