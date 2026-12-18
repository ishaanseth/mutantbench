"""Hash-pinned uv lockfile generation for `/envs/<pkg>-<ver>/` layered images."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from mutantbench.discover.snapshot import SnapshottedPackage, load_snapshot_manifest


@dataclass(frozen=True)
class LockedEnvSpec:
    package: str
    version: str
    env_name: str
    env_path_in_image: str
    requirements_file: str
    python_version: str
    sdist_sha256: str


def env_dir_name(package: str, version: str) -> str:
    safe_pkg = package.lower().replace("_", "-")
    return f"{safe_pkg}-{version}"


def write_requirements_stub(output_dir: Path, package: str, version: str) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    req_path = output_dir / "requirements.in"
    req_path.write_text(f"{package}=={version}\n", encoding="utf-8")
    return req_path


def generate_lockfiles_for_snapshots(
    snapshot_manifest_path: Path,
    locks_root: Path,
    *,
    python_version: str = "3.11",
    offline_sdist: bool = True,
    skip_unresolvable: bool = True,
) -> list[LockedEnvSpec]:
    """Generate hash-pinned lockfiles per snapshotted package plus `locks_root/manifest.json`."""
    snapshots: list[SnapshottedPackage] = load_snapshot_manifest(snapshot_manifest_path)
    locks_root.mkdir(parents=True, exist_ok=True)
    locked: list[LockedEnvSpec] = []

    uv_bin = shutil.which("uv")
    for snap in snapshots:
        env_name = env_dir_name(snap.name, snap.version)
        pkg_lock_dir = locks_root / env_name
        req_in = write_requirements_stub(pkg_lock_dir, snap.name, snap.version)
        req_txt = pkg_lock_dir / "requirements.txt"

        if offline_sdist:
            # Deterministic offline hash-pinned requirement referencing verified sdist SHA-256
            req_txt.write_text(
                f"# Hash-pinned by MutantBench from verified PyPI sdist\n"
                f"{snap.name}=={snap.version} \\\n"
                f"    --hash=sha256:{snap.sdist_sha256}\n",
                encoding="utf-8",
            )
        else:
            if uv_bin is None:
                raise FileNotFoundError("uv binary not found on PATH for online lock compilation")
            try:
                subprocess.run(
                    [
                        uv_bin,
                        "pip",
                        "compile",
                        str(req_in),
                        "--generate-hashes",
                        "--python-version",
                        python_version,
                        "--python-platform",
                        "x86_64-unknown-linux-gnu",
                        "--no-build",
                        "-o",
                        str(req_txt),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except subprocess.CalledProcessError as exc:
                if not skip_unresolvable:
                    raise
                print(
                    f"WARNING: skipping unresolvable package {snap.name}=={snap.version}: "
                    f"{(exc.stderr or '').strip()[:200]}",
                    file=sys.stderr,
                )
                shutil.rmtree(pkg_lock_dir, ignore_errors=True)
                continue

        locked.append(
            LockedEnvSpec(
                package=snap.name,
                version=snap.version,
                env_name=env_name,
                env_path_in_image=f"/envs/{env_name}",
                requirements_file=str(req_txt.relative_to(locks_root)).replace("\\", "/"),
                python_version=python_version,
                sdist_sha256=snap.sdist_sha256,
            )
        )

    manifest_path = locks_root / "manifest.json"
    manifest_path.write_text(
        json.dumps([asdict(item) for item in locked], indent=2) + "\n", encoding="utf-8"
    )
    return locked
