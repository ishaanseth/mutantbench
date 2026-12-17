"""End-to-end Day 4-5 integration test: discover -> snapshot -> build-envs -> select."""

from __future__ import annotations

import io
import json
import tarfile
from datetime import date
from pathlib import Path

import httpx

from mutantbench.config import default_repo_root, load_selection_config
from mutantbench.discover.screening import discover_packages
from mutantbench.discover.snapshot import sha256_file, snapshot_packages
from mutantbench.envs.build import generate_cloudbuild_config
from mutantbench.envs.lockgen import generate_lockfiles_for_snapshots
from mutantbench.sandbox.runner import LocalSubprocessSandboxRunner
from mutantbench.select.pipeline import select_tasks_from_snapshots

TOY_INTERVALS = (
    default_repo_root() / "tests" / "fixtures" / "toy_pkg" / "toy_pkg" / "intervals.py"
).read_text(encoding="utf-8")


def _build_sdist(dest: Path, root_name: str, files: dict[str, str]) -> str:
    with tarfile.open(dest, "w:gz") as tf:
        for rel, content in files.items():
            encoded = content.encode("utf-8")
            info = tarfile.TarInfo(name=f"{root_name}/{rel}")
            info.size = len(encoded)
            tf.addfile(info, io.BytesIO(encoded))
    return sha256_file(dest)


def test_day4_5_pipeline_end_to_end_multi_package_sdist(tmp_path: Path) -> None:
    archives_dir = tmp_path / "mirror"
    archives_dir.mkdir()

    # Package 1: valid post-cutoff package with 1 eligible covered function + 1 uncovered/IO fn
    pkg1_src = (
        TOY_INTERVALS
        + "\n\ndef uncovered_helper(x: int) -> int:\n"
        + "    if x > 0 and x < 10:\n"
        + "        if x % 2 == 0:\n"
        + "            return x + 5\n"
        + "    return x - 1\n"
    )
    pkg1_tests = (
        "import pytest\n"
        "from alpha_intervals.core import merge_weighted_intervals\n\n"
        "def test_alpha_ref() -> None:\n"
        "    assert merge_weighted_intervals([]) == []\n"
        "    assert merge_weighted_intervals([(1, 3, 2.0), (3, 5, 4.0), (10, 11, 1.0)]) == [\n"
        "        (1, 5, 3.0), (10, 11, 1.0)\n"
        "    ]\n"
        "    with pytest.raises(ValueError):\n"
        "        merge_weighted_intervals([(5, 2, 1.0)])\n"
        "    with pytest.raises(ValueError):\n"
        "        merge_weighted_intervals([(1, 2, 1.0)], max_gap=-1)\n"
    )
    sha1 = _build_sdist(
        archives_dir / "alpha-intervals-0.2.0.tar.gz",
        "alpha-intervals-0.2.0",
        {
            "src/alpha_intervals/__init__.py": "",
            "src/alpha_intervals/core.py": pkg1_src,
            "tests/test_core.py": pkg1_tests,
        },
    )

    # Package 2: post-cutoff package with NO tests in sdist -> dropped during snapshot
    sha2 = _build_sdist(
        archives_dir / "notests-pkg-0.1.0.tar.gz",
        "notests-pkg-0.1.0",
        {
            "notests_pkg/__init__.py": "",
            "notests_pkg/mod.py": TOY_INTERVALS,
        },
    )

    pypi_responses = {
        "/pypi/alpha-intervals/json": {
            "info": {"name": "alpha-intervals", "version": "0.2.0", "requires_python": ">=3.11"},
            "releases": {
                "0.2.0": [
                    {
                        "filename": "alpha-intervals-0.2.0.tar.gz",
                        "packagetype": "sdist",
                        "url": "https://mirror.local/alpha-intervals-0.2.0.tar.gz",
                        "digests": {"sha256": sha1},
                        "upload_time_iso_8601": "2026-12-08T12:00:00Z",
                    },
                    {
                        "filename": "alpha_intervals-0.2.0-py3-none-any.whl",
                        "packagetype": "bdist_wheel",
                        "url": "https://mirror.local/alpha_intervals-0.2.0-py3-none-any.whl",
                        "digests": {"sha256": "c" * 64},
                        "upload_time_iso_8601": "2026-12-08T12:00:00Z",
                    },
                ]
            },
        },
        "/pypi/notests-pkg/json": {
            "info": {"name": "notests-pkg", "version": "0.1.0", "requires_python": ">=3.11"},
            "releases": {
                "0.1.0": [
                    {
                        "filename": "notests-pkg-0.1.0.tar.gz",
                        "packagetype": "sdist",
                        "url": "https://mirror.local/notests-pkg-0.1.0.tar.gz",
                        "digests": {"sha256": sha2},
                        "upload_time_iso_8601": "2026-12-09T12:00:00Z",
                    },
                    {
                        "filename": "notests_pkg-0.1.0-py3-none-any.whl",
                        "packagetype": "bdist_wheel",
                        "url": "https://mirror.local/notests_pkg-0.1.0-py3-none-any.whl",
                        "digests": {"sha256": "d" * 64},
                        "upload_time_iso_8601": "2026-12-09T12:00:00Z",
                    },
                ]
            },
        },
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        body = pypi_responses.get(request.url.path)
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, json=body)

    client = httpx.Client(transport=httpx.MockTransport(_handler))

    # Stage 1: Discover
    pkg_manifest = tmp_path / "manifests" / "packages_P.json"
    discovered = discover_packages(
        [("alpha-intervals", 1200), ("notests-pkg", 800)],
        split="P",
        cutoff_date=date(2026, 12, 1),
        pre_cutoff_before=date(2024, 1, 31),
        target_packages=10,
        output_path=pkg_manifest,
        http_client=client,
    )
    assert len(discovered) == 2

    # Stage 2: Snapshot (drops notests-pkg because sdist lacks tests)
    snaps = snapshot_packages(
        pkg_manifest,
        tmp_path / "snapshots",
        local_archive_dir=archives_dir,
    )
    assert [s.name for s in snaps] == ["alpha-intervals"]

    # Stage 3: Build-envs (hash-pinned lockfile + Cloud Build YAML)
    snap_manifest = tmp_path / "snapshots" / "snapshot_manifest.json"
    locked = generate_lockfiles_for_snapshots(
        snap_manifest,
        tmp_path / "envs" / "locks",
        offline_sdist=True,
    )
    assert len(locked) == 1
    cb_plan = generate_cloudbuild_config(
        project_id="mutantbench-prod",
        dataset_version="v0.1-d5",
        output_path=tmp_path / "envs" / "cloudbuild.envs.yaml",
    )
    assert cb_plan.config_path.exists()

    # Stage 4: Select (single-pass package coverage keeps merge_weighted_intervals, drops uncovered)
    selection = load_selection_config()
    tasks, mutant_count = select_tasks_from_snapshots(
        snap_manifest,
        tmp_path / "selected",
        filter_cfg=selection.function_filter,
        runner=LocalSubprocessSandboxRunner(timeout_seconds=30),
    )
    assert len(tasks) == 1
    assert tasks[0].function_name == "merge_weighted_intervals"
    assert tasks[0].reference_line_coverage >= 0.80
    assert tasks[0].mutants_sampled == 40
    assert mutant_count == 40

    mutants_lines = (
        (tmp_path / "selected" / "mutants.jsonl").read_text(encoding="utf-8").splitlines()
    )
    assert len(mutants_lines) == 40
    first_mutant = json.loads(mutants_lines[0])
    assert first_mutant["task_id"] == tasks[0].task_id
