"""PyPI JSON metadata fetcher for post-cutoff and pre-cutoff package screening."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx


@dataclass(frozen=True)
class PyPiPackageMeta:
    name: str
    latest_version: str
    first_release_date: date
    has_pure_python_wheel: bool
    has_sdist: bool


def parse_pypi_metadata(payload: dict[str, Any]) -> PyPiPackageMeta:
    """Parse PyPI `/pypi/<pkg>/json` response into release dates and artifact flags."""
    info = payload["info"]
    releases: dict[str, list[dict[str, Any]]] = payload.get("releases", {})
    upload_dates: list[date] = []
    has_pure_wheel = False
    has_sdist = False
    for files in releases.values():
        for f in files:
            ts = f.get("upload_time_iso_8601")
            if isinstance(ts, str):
                upload_dates.append(datetime.fromisoformat(ts.replace("Z", "+00:00")).date())
            if f.get("packagetype") == "sdist":
                has_sdist = True
            if f.get("packagetype") == "bdist_wheel" and "py3-none-any" in str(
                f.get("filename", "")
            ):
                has_pure_wheel = True
    first_date = min(upload_dates) if upload_dates else datetime.now(UTC).date()
    return PyPiPackageMeta(
        name=str(info["name"]),
        latest_version=str(info["version"]),
        first_release_date=first_date,
        has_pure_python_wheel=has_pure_wheel,
        has_sdist=has_sdist,
    )


def fetch_pypi_metadata(package_name: str, timeout_s: float = 15.0) -> PyPiPackageMeta:
    resp = httpx.get(f"https://pypi.org/pypi/{package_name}/json", timeout=timeout_s)
    resp.raise_for_status()
    return parse_pypi_metadata(resp.json())
