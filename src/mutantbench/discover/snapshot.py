"""Secure sdist snapshotting with SHA-256 verification, tar-slip guard, and test presence gate."""

from __future__ import annotations

import hashlib
import json
import shutil
import tarfile
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

from mutantbench.discover.screening import DiscoveredPackage, load_package_manifest


@dataclass(frozen=True)
class SnapshottedPackage:
    name: str
    version: str
    split: str
    sdist_filename: str
    sdist_sha256: str
    archive_path: str
    extracted_dir: str
    gcs_raw_uri: str
    test_file_count: int


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_member_path(dest_root: Path, member_name: str) -> Path:
    if member_name.startswith(("/", "\\")) or ":" in Path(member_name).parts[0]:
        raise ValueError(f"Unsafe absolute archive path: {member_name}")
    target = (dest_root / member_name).resolve()
    root_resolved = dest_root.resolve()
    if root_resolved != target and root_resolved not in target.parents:
        raise ValueError(f"Archive path traversal detected (tar-slip): {member_name}")
    return target


def safe_extract_archive(archive_path: Path, dest_dir: Path) -> Path:
    """Extract .tar.gz or .zip archive while blocking path traversal and symlink escapes."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    if archive_path.name.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                target = _validate_member_path(dest_dir, info.filename)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    else:
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    raise ValueError(f"Refusing symlink/hardlink in untrusted sdist: {member.name}")
                target = _validate_member_path(dest_dir, member.name)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    extracted = tf.extractfile(member)
                    if extracted is not None:
                        with extracted, target.open("wb") as dst:
                            shutil.copyfileobj(extracted, dst)

    # Unwrap single top-level directory common to PyPI sdists (<pkg>-<ver>/)
    entries = [p for p in dest_dir.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return dest_dir


def find_test_files(package_root: Path) -> list[Path]:
    """Locate pytest test files inside an extracted package source tree."""
    found: list[Path] = []
    for py_file in package_root.rglob("*.py"):
        rel_parts = [p.lower() for p in py_file.relative_to(package_root).parts]
        name = py_file.name
        if (
            "tests" in rel_parts
            or "test" in rel_parts
            or name.startswith("test_")
            or name.endswith("_test.py")
        ):
            if name != "__init__.py":
                found.append(py_file)
    return sorted(found)


def snapshot_packages(
    manifest_path: Path,
    output_dir: Path,
    *,
    gcs_bucket: str = "mutantbench-artifacts",
    http_client: httpx.Client | None = None,
    local_archive_dir: Path | None = None,
    require_tests: bool = True,
) -> list[SnapshottedPackage]:
    """Download/copy sdists, verify SHA-256, safely extract, gate on tests, and emit manifest."""
    packages: list[DiscoveredPackage] = load_package_manifest(manifest_path)
    archives_dir = output_dir / "archives"
    extracted_root = output_dir / "extracted"
    archives_dir.mkdir(parents=True, exist_ok=True)
    extracted_root.mkdir(parents=True, exist_ok=True)

    results: list[SnapshottedPackage] = []
    for pkg in packages:
        archive_dest = archives_dir / pkg.sdist_filename
        if local_archive_dir is not None:
            local_src = local_archive_dir / pkg.sdist_filename
            if not local_src.exists():
                raise FileNotFoundError(f"Offline archive not found: {local_src}")
            shutil.copy2(local_src, archive_dest)
        else:
            if http_client is not None:
                resp = http_client.get(pkg.sdist_url, timeout=30.0)
            else:
                resp = httpx.get(pkg.sdist_url, timeout=30.0, follow_redirects=True)
            resp.raise_for_status()
            archive_dest.write_bytes(resp.content)

        actual_sha = sha256_file(archive_dest)
        if actual_sha.lower() != pkg.sdist_sha256.lower():
            archive_dest.unlink(missing_ok=True)
            raise ValueError(
                f"SHA-256 mismatch for {pkg.name}=={pkg.version}: "
                f"expected {pkg.sdist_sha256}, got {actual_sha}"
            )

        extract_target = extracted_root / f"{pkg.name}-{pkg.version}"
        if extract_target.exists():
            shutil.rmtree(extract_target)
        pkg_root = safe_extract_archive(archive_dest, extract_target)
        test_files = find_test_files(pkg_root)
        if require_tests and not test_files:
            shutil.rmtree(extract_target, ignore_errors=True)
            continue

        gcs_uri = f"gs://{gcs_bucket}/raw/{pkg.name}/{pkg.version}/{pkg.sdist_filename}"
        results.append(
            SnapshottedPackage(
                name=pkg.name,
                version=pkg.version,
                split=pkg.split,
                sdist_filename=pkg.sdist_filename,
                sdist_sha256=actual_sha,
                archive_path=str(archive_dest),
                extracted_dir=str(pkg_root),
                gcs_raw_uri=gcs_uri,
                test_file_count=len(test_files),
            )
        )

    manifest_out = output_dir / "snapshot_manifest.json"
    manifest_out.write_text(
        json.dumps([asdict(r) for r in results], indent=2) + "\n", encoding="utf-8"
    )
    return results


def load_snapshot_manifest(path: Path) -> list[SnapshottedPackage]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [SnapshottedPackage(**item) for item in raw]
