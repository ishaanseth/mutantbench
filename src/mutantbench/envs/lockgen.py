"""Hash-pinned lockfile generation for `/envs/<pkg>-<ver>/`."""

from __future__ import annotations

from pathlib import Path


def env_dir_name(package: str, version: str) -> str:
    safe_pkg = package.lower().replace("_", "-")
    return f"{safe_pkg}-{version}"


def write_requirements_stub(output_dir: Path, package: str, version: str) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    req_path = output_dir / "requirements.in"
    req_path.write_text(f"{package}=={version}\n", encoding="utf-8")
    return req_path
