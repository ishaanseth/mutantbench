"""Post-cutoff (Split P) and pre-cutoff (Split C) PyPI package screening."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import httpx
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version

from mutantbench.discover.pypi import PyPiPackageMeta, ReleaseInfo, fetch_pypi_metadata

SplitName = Literal["P", "C"]

HEAVY_NATIVE_DEPS = frozenset(
    {
        "ctranslate2",
        "cupy",
        "faster-whisper",
        "h5py",
        "jax",
        "jaxlib",
        "keras",
        "llvmlite",
        "nibabel",
        "numba",
        "onnxruntime",
        "opencv-python",
        "opencv-python-headless",
        "pdfplumber",
        "pillow",
        "pyarrow",
        "pydicom",
        "pypdfium2",
        "pyspark",
        "qgis",
        "ray",
        "scipy",
        "soundfile",
        "tensorflow",
        "torch",
        "torchaudio",
        "torchvision",
        "transformers",
        "triton",
    }
)


@dataclass(frozen=True)
class DiscoveredPackage:
    name: str
    version: str
    split: SplitName
    first_release_date: str
    release_upload_date: str
    requires_python: str | None
    sdist_filename: str
    sdist_url: str
    sdist_sha256: str
    downloads_7d: int = 0


def supports_any_python(
    requires_python: str | None, targets: tuple[str, ...] = ("3.11", "3.12")
) -> bool:
    """Return True if requires_python allows at least one supported target CPython minor."""
    if not requires_python:
        return True
    try:
        spec = SpecifierSet(requires_python)
    except InvalidSpecifier:
        return False
    return any(Version(py) in spec for py in targets)


def _eligible_release(rel: ReleaseInfo, target_pythons: tuple[str, ...]) -> bool:
    return (
        not rel.yanked
        and rel.has_pure_python_wheel
        and rel.sdist_filename is not None
        and rel.sdist_url is not None
        and rel.sdist_sha256 is not None
        and supports_any_python(rel.requires_python, target_pythons)
    )


def screen_package_for_split(
    meta: PyPiPackageMeta,
    *,
    split: SplitName,
    cutoff_date: date,
    pre_cutoff_before: date,
    downloads_7d: int = 0,
    target_pythons: tuple[str, ...] = ("3.11", "3.12"),
    max_runtime_deps: int = 8,
) -> DiscoveredPackage | None:
    """Apply contamination split dates, pure-Python wheel, lightweight deps, and Python checks."""
    if len(meta.runtime_dependencies) > max_runtime_deps:
        return None
    if any(dep in HEAVY_NATIVE_DEPS for dep in meta.runtime_dependencies):
        return None
    if split == "P":
        if meta.first_release_date <= cutoff_date:
            return None
        candidates = [r for r in meta.releases if _eligible_release(r, target_pythons)]
    else:
        candidates = [
            r
            for r in meta.releases
            if r.upload_date <= pre_cutoff_before and _eligible_release(r, target_pythons)
        ]

    if not candidates:
        return None
    chosen = max(candidates, key=lambda r: (r.upload_date, r.version))
    assert chosen.sdist_filename and chosen.sdist_url and chosen.sdist_sha256
    return DiscoveredPackage(
        name=meta.name,
        version=chosen.version,
        split=split,
        first_release_date=meta.first_release_date.isoformat(),
        release_upload_date=chosen.upload_date.isoformat(),
        requires_python=chosen.requires_python,
        sdist_filename=chosen.sdist_filename,
        sdist_url=chosen.sdist_url,
        sdist_sha256=chosen.sdist_sha256,
        downloads_7d=downloads_7d,
    )


def discover_packages(
    candidate_names: list[tuple[str, int]],
    *,
    split: SplitName,
    cutoff_date: date,
    pre_cutoff_before: date,
    target_packages: int = 10,
    output_path: Path | None = None,
    http_client: httpx.Client | None = None,
    target_pythons: tuple[str, ...] = ("3.11", "3.12"),
) -> list[DiscoveredPackage]:
    """Screen candidate PyPI packages up to ``target_packages`` and optionally save manifest."""
    selected: list[DiscoveredPackage] = []
    seen: set[str] = set()
    for pkg_name, downloads in candidate_names:
        if len(selected) >= target_packages:
            break
        norm = pkg_name.strip().lower()
        if not norm or norm in seen:
            continue
        seen.add(norm)
        try:
            meta = fetch_pypi_metadata(pkg_name, http_client=http_client)
        except httpx.HTTPError:
            continue
        match = screen_package_for_split(
            meta,
            split=split,
            cutoff_date=cutoff_date,
            pre_cutoff_before=pre_cutoff_before,
            downloads_7d=downloads,
            target_pythons=target_pythons,
        )
        if match is not None:
            selected.append(match)

    if output_path is not None:
        write_package_manifest(selected, output_path)
    return selected


def write_package_manifest(packages: list[DiscoveredPackage], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = [asdict(p) for p in packages]
    output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def load_package_manifest(manifest_path: Path) -> list[DiscoveredPackage]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    return [DiscoveredPackage(**item) for item in raw]
