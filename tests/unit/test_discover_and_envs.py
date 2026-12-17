"""Unit tests for Day 4-5 BigQuery guard, PyPI screening, tar-slip/SHA-256, and mb-envs."""

from __future__ import annotations

import io
import json
import tarfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from mutantbench.discover.bq_downloads import (
    DEFAULT_MAX_BYTES_BILLED,
    BigQueryGuardError,
    run_guarded_pypi_downloads_query,
)
from mutantbench.discover.pypi import parse_pypi_metadata
from mutantbench.discover.screening import screen_package_for_split
from mutantbench.discover.snapshot import (
    safe_extract_archive,
    sha256_file,
    snapshot_packages,
)
from mutantbench.envs.build import generate_cloudbuild_config
from mutantbench.envs.lockgen import generate_lockfiles_for_snapshots


@dataclass
class _FakeJobConfig:
    dry_run: bool = False
    use_query_cache: bool = True
    maximum_bytes_billed: int | None = None


class _FakeBQJob:
    def __init__(self, total_bytes: int, rows: list[dict[str, Any]]) -> None:
        self.total_bytes_processed = total_bytes
        self._rows = rows

    def result(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeBQClient:
    def __init__(self, dry_run_bytes: int, rows: list[dict[str, Any]]) -> None:
        self.dry_run_bytes = dry_run_bytes
        self.rows = rows
        self.configs_seen: list[_FakeJobConfig] = []

    def query(self, query: str, job_config: Any = None) -> _FakeBQJob:
        self.configs_seen.append(job_config)
        return _FakeBQJob(self.dry_run_bytes, self.rows)


def test_bigquery_guard_blocks_oversized_scan_before_execution() -> None:
    oversized = _FakeBQClient(dry_run_bytes=DEFAULT_MAX_BYTES_BILLED + 1, rows=[])
    with pytest.raises(BigQueryGuardError):
        run_guarded_pypi_downloads_query(oversized, job_config_factory=_FakeJobConfig)
    # Only the dry-run query was issued; billable query never ran
    assert len(oversized.configs_seen) == 1
    assert oversized.configs_seen[0].dry_run is True

    ok_client = _FakeBQClient(
        dry_run_bytes=12_000_000_000,
        rows=[{"project": "freshpkg", "downloads": 4200}],
    )
    candidates, est_bytes = run_guarded_pypi_downloads_query(
        ok_client, job_config_factory=_FakeJobConfig
    )
    assert est_bytes == 12_000_000_000
    assert len(ok_client.configs_seen) == 2
    assert ok_client.configs_seen[1].maximum_bytes_billed == DEFAULT_MAX_BYTES_BILLED
    assert candidates[0].package == "freshpkg"


def _sample_pypi_payload(
    *,
    name: str,
    version: str,
    upload_ts: str,
    requires_python: str = ">=3.11",
    yanked: bool = False,
    pure_wheel: bool = True,
) -> dict[str, Any]:
    files: list[dict[str, Any]] = [
        {
            "filename": f"{name}-{version}.tar.gz",
            "packagetype": "sdist",
            "url": f"https://files.pythonhosted.org/{name}-{version}.tar.gz",
            "digests": {"sha256": "a" * 64},
            "upload_time_iso_8601": upload_ts,
            "requires_python": requires_python,
            "yanked": yanked,
        }
    ]
    if pure_wheel:
        files.append(
            {
                "filename": f"{name}-{version}-py3-none-any.whl",
                "packagetype": "bdist_wheel",
                "url": f"https://files.pythonhosted.org/{name}-{version}-py3-none-any.whl",
                "digests": {"sha256": "b" * 64},
                "upload_time_iso_8601": upload_ts,
                "requires_python": requires_python,
                "yanked": yanked,
            }
        )
    return {
        "info": {"name": name, "version": version, "requires_python": requires_python},
        "releases": {version: files},
    }


def test_screen_package_enforces_split_p_and_split_c_cutoffs_and_python_version() -> None:
    cutoff = date(2026, 12, 1)
    pre_cutoff = date(2024, 1, 31)

    post_meta = parse_pypi_metadata(
        _sample_pypi_payload(name="postpkg", version="0.1.0", upload_ts="2026-12-05T10:00:00Z")
    )
    hit_p = screen_package_for_split(
        post_meta, split="P", cutoff_date=cutoff, pre_cutoff_before=pre_cutoff
    )
    assert hit_p is not None
    assert hit_p.split == "P"
    assert hit_p.version == "0.1.0"

    # Pre-cutoff package rejected from Split P, accepted for Split C
    old_meta = parse_pypi_metadata(
        _sample_pypi_payload(name="oldpkg", version="1.2.0", upload_ts="2023-11-10T00:00:00Z")
    )
    assert (
        screen_package_for_split(
            old_meta, split="P", cutoff_date=cutoff, pre_cutoff_before=pre_cutoff
        )
        is None
    )
    hit_c = screen_package_for_split(
        old_meta, split="C", cutoff_date=cutoff, pre_cutoff_before=pre_cutoff
    )
    assert hit_c is not None
    assert hit_c.split == "C"

    # Incompatible Python version (>=3.14) rejected
    py314_meta = parse_pypi_metadata(
        _sample_pypi_payload(
            name="futurepy",
            version="0.1.0",
            upload_ts="2026-12-10T00:00:00Z",
            requires_python=">=3.14",
        )
    )
    assert (
        screen_package_for_split(
            py314_meta, split="P", cutoff_date=cutoff, pre_cutoff_before=pre_cutoff
        )
        is None
    )

    # Heavy native/GPU runtime dependency (torch) rejected; optional dev extra allowed
    heavy_payload = _sample_pypi_payload(
        name="torchwrap", version="0.1.0", upload_ts="2026-12-10T00:00:00Z"
    )
    heavy_payload["info"]["requires_dist"] = ["torch>=2.5", "pytest; extra == 'dev'"]
    heavy_meta = parse_pypi_metadata(heavy_payload)
    assert heavy_meta.runtime_dependencies == ["torch"]
    assert (
        screen_package_for_split(
            heavy_meta, split="P", cutoff_date=cutoff, pre_cutoff_before=pre_cutoff
        )
        is None
    )


def test_snapshot_rejects_tar_slip_and_sha256_mismatch(tmp_path: Path) -> None:
    # 1. Tar-slip traversal archive must be rejected
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="../escape.txt")
        data = b"pwned"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError, match="tar-slip"):
        safe_extract_archive(evil_tar, tmp_path / "out_evil")

    # 2. SHA-256 mismatch must be rejected
    good_tar = tmp_path / "good-0.1.0.tar.gz"
    with tarfile.open(good_tar, "w:gz") as tf:
        info = tarfile.TarInfo(name="good-0.1.0/tests/test_ok.py")
        data = b"def test_ok(): assert True\n"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))

    manifest = tmp_path / "pkg_manifest.json"
    manifest.write_text(
        json.dumps(
            [
                {
                    "name": "good",
                    "version": "0.1.0",
                    "split": "P",
                    "first_release_date": "2026-12-05",
                    "release_upload_date": "2026-12-05",
                    "requires_python": ">=3.11",
                    "sdist_filename": "good-0.1.0.tar.gz",
                    "sdist_url": "https://example.invalid/good-0.1.0.tar.gz",
                    "sdist_sha256": "0" * 64,
                    "downloads_7d": 500,
                }
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        snapshot_packages(manifest, tmp_path / "snaps", local_archive_dir=tmp_path)

    # 3. With matching SHA-256 -> succeeds, and offline lockgen + Cloud Build YAML work
    real_sha = sha256_file(good_tar)
    data_list = json.loads(manifest.read_text(encoding="utf-8"))
    data_list[0]["sdist_sha256"] = real_sha
    manifest.write_text(json.dumps(data_list), encoding="utf-8")

    snaps = snapshot_packages(manifest, tmp_path / "snaps", local_archive_dir=tmp_path)
    assert len(snaps) == 1
    assert snaps[0].test_file_count == 1

    locked = generate_lockfiles_for_snapshots(
        tmp_path / "snaps" / "snapshot_manifest.json",
        tmp_path / "locks",
        offline_sdist=True,
    )
    assert len(locked) == 1
    assert locked[0].env_path_in_image == "/envs/good-0.1.0"
    req_text = (tmp_path / "locks" / "good-0.1.0" / "requirements.txt").read_text(encoding="utf-8")
    assert f"--hash=sha256:{real_sha}" in req_text

    cb = generate_cloudbuild_config(
        project_id="mb-proj",
        dataset_version="v0.1-d5",
        output_path=tmp_path / "cloudbuild.envs.yaml",
    )
    assert cb.envs_image_uri == "us-central1-docker.pkg.dev/mb-proj/mutantbench/mb-envs:v0.1-d5"
    assert "docker/envs.Dockerfile" in cb.config_path.read_text(encoding="utf-8")
