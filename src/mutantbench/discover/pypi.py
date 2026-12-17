"""PyPI JSON metadata fetcher and release artifact parser."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    upload_date: date
    yanked: bool
    requires_python: str | None
    has_pure_python_wheel: bool
    sdist_filename: str | None
    sdist_url: str | None
    sdist_sha256: str | None


@dataclass(frozen=True)
class PyPiPackageMeta:
    name: str
    latest_version: str
    first_release_date: date
    has_pure_python_wheel: bool
    has_sdist: bool
    releases: list[ReleaseInfo]


def _parse_upload_date(raw: Any) -> date | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def parse_pypi_metadata(payload: dict[str, Any]) -> PyPiPackageMeta:
    """Parse PyPI `/pypi/<pkg>/json` response into per-release dates, URLs, and digests."""
    info = payload["info"]
    raw_releases: dict[str, list[dict[str, Any]]] = payload.get("releases", {})
    all_dates: list[date] = []
    parsed_releases: list[ReleaseInfo] = []
    any_pure_wheel = False
    any_sdist = False

    for ver, files in raw_releases.items():
        if not files:
            continue
        ver_dates: list[date] = []
        yanked = False
        req_py: str | None = None
        pure_wheel = False
        sdist_filename: str | None = None
        sdist_url: str | None = None
        sdist_sha256: str | None = None

        for f in files:
            d = _parse_upload_date(f.get("upload_time_iso_8601"))
            if d is not None:
                ver_dates.append(d)
                all_dates.append(d)
            if f.get("yanked"):
                yanked = True
            if req_py is None and isinstance(f.get("requires_python"), str):
                req_py = f["requires_python"]
            ptype = f.get("packagetype")
            fname = str(f.get("filename", ""))
            if ptype == "bdist_wheel" and "py3-none-any" in fname:
                pure_wheel = True
                any_pure_wheel = True
            if ptype == "sdist" and (fname.endswith(".tar.gz") or fname.endswith(".zip")):
                sdist_filename = fname
                sdist_url = str(f.get("url", "")) or None
                digests = f.get("digests") or {}
                if isinstance(digests, dict) and digests.get("sha256"):
                    sdist_sha256 = str(digests["sha256"])
                any_sdist = True

        if ver_dates:
            parsed_releases.append(
                ReleaseInfo(
                    version=ver,
                    upload_date=min(ver_dates),
                    yanked=yanked,
                    requires_python=req_py
                    or (str(info["requires_python"]) if info.get("requires_python") else None),
                    has_pure_python_wheel=pure_wheel,
                    sdist_filename=sdist_filename,
                    sdist_url=sdist_url,
                    sdist_sha256=sdist_sha256,
                )
            )

    parsed_releases.sort(key=lambda r: (r.upload_date, r.version))
    first_date = min(all_dates) if all_dates else date.today()
    return PyPiPackageMeta(
        name=str(info["name"]),
        latest_version=str(info["version"]),
        first_release_date=first_date,
        has_pure_python_wheel=any_pure_wheel,
        has_sdist=any_sdist,
        releases=parsed_releases,
    )


def fetch_pypi_metadata(
    package_name: str,
    *,
    http_client: httpx.Client | None = None,
    timeout_s: float = 15.0,
) -> PyPiPackageMeta:
    url = f"https://pypi.org/pypi/{package_name}/json"
    if http_client is not None:
        resp = http_client.get(url, timeout=timeout_s)
    else:
        resp = httpx.get(url, timeout=timeout_s)
    resp.raise_for_status()
    return parse_pypi_metadata(resp.json())
