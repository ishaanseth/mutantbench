"""Docker (gVisor/runc) and isolated local subprocess sandbox runners."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mutantbench.sandbox.limits import SandboxLimits


@dataclass(frozen=True)
class SandboxRunResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int
    coverage_json: str | None = None


class SandboxRunner(Protocol):
    def run_pytest(
        self,
        *,
        package_dir: Path,
        test_code: str | None = None,
        module_relpath: str | None = None,
        module_override_source: str | None = None,
        collect_coverage: bool = False,
        fail_fast: bool = False,
        timeout_seconds: int | None = None,
        extra_pythonpath_rel: str | None = None,
        env_name: str | None = None,
    ) -> SandboxRunResult: ...


def is_docker_daemon_available(timeout_seconds: int = 5) -> bool:
    """Return True if the Docker CLI can reach a running Docker daemon."""
    if shutil.which("docker") is None:
        return False
    try:
        proc = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _ensure_world_readable(root: Path) -> None:
    """Ensure read-only bind-mounted temp workspace is readable by non-root uid 10001 on Linux."""
    try:
        os.chmod(root, 0o755)
        for dirpath, dirnames, filenames in os.walk(root):
            base = Path(dirpath)
            for d in dirnames:
                os.chmod(base / d, 0o755)
            for f in filenames:
                os.chmod(base / f, 0o644)
    except OSError:
        pass


def _prepare_workspace(
    work_dir: Path,
    *,
    package_dir: Path,
    test_code: str | None,
    module_relpath: str | None,
    module_override_source: str | None,
) -> Path:
    dest_pkg = work_dir / "pkg"
    shutil.copytree(
        package_dir,
        dest_pkg,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", ".git"),
    )
    if module_relpath is not None and module_override_source is not None:
        target_file = dest_pkg / module_relpath
        target_file.write_text(module_override_source, encoding="utf-8")

    if test_code is not None:
        test_file = work_dir / "test_generated_mb.py"
        test_file.write_text(test_code, encoding="utf-8")
    _ensure_world_readable(work_dir)
    return dest_pkg


class DockerSandboxRunner:
    """Hardened Docker runner (`--runtime=runsc|runc --network=none --read-only`)."""

    def __init__(
        self,
        *,
        image: str = "mb-runner-base:latest",
        limits: SandboxLimits | None = None,
    ) -> None:
        self.image = image
        self.limits = limits or SandboxLimits.from_env()

    def build_docker_command(
        self,
        *,
        host_work_dir: Path,
        container_cmd: list[str],
        container_name: str,
        pythonpath: str = "/work/pkg",
    ) -> list[str]:
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            f"--runtime={self.limits.runtime}",
            "--network=none",
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,nosuid,nodev,mode=1777,size={self.limits.tmpfs_size}",
            f"--memory={self.limits.memory}",
            f"--cpus={self.limits.cpus}",
            f"--pids-limit={self.limits.pids_limit}",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            f"PYTHONPATH={pythonpath}",
            "--mount",
            f"type=bind,src={host_work_dir.resolve()},dst=/work,ro",
            "-w",
            "/tmp",
            self.image,
            *container_cmd,
        ]

    def run_pytest(
        self,
        *,
        package_dir: Path,
        test_code: str | None = None,
        module_relpath: str | None = None,
        module_override_source: str | None = None,
        collect_coverage: bool = False,
        fail_fast: bool = False,
        timeout_seconds: int | None = None,
        extra_pythonpath_rel: str | None = None,
        env_name: str | None = None,
    ) -> SandboxRunResult:
        timeout = timeout_seconds or self.limits.timeout_seconds
        with tempfile.TemporaryDirectory(prefix="mb-docker-") as tmp:
            work_dir = Path(tmp)
            dest_pkg = _prepare_workspace(
                work_dir,
                package_dir=package_dir,
                test_code=test_code,
                module_relpath=module_relpath,
                module_override_source=module_override_source,
            )
            py_paths = ["/work/pkg"]
            if extra_pythonpath_rel:
                py_paths.insert(0, f"/work/pkg/{extra_pythonpath_rel.strip('/')}")
            elif (dest_pkg / "src").is_dir():
                py_paths.insert(0, "/work/pkg/src")
            pythonpath = ":".join(py_paths)

            pytest_args = [
                "-q",
                "--tb=short",
                "--basetemp=/tmp/pytest",
                "-o",
                "cache_dir=/tmp/pytest_cache",
            ]
            if fail_fast:
                pytest_args.append("-x")
            pytest_args.append(
                "/work/test_generated_mb.py" if test_code is not None else "/work/pkg"
            )

            if env_name:
                py_setup = f'PY="/envs/{env_name}/bin/python"; [ -x "$PY" ] || PY="python"; '
                if collect_coverage:
                    shell_cmd = (
                        py_setup
                        + '"$PY" -m coverage run --branch --data-file=/tmp/.coverage -m pytest '
                        + " ".join(pytest_args)
                        + ' && "$PY" -m coverage json --data-file=/tmp/.coverage '
                        + "-o /tmp/cov.json >/dev/null"
                        + " && echo '---MB_COV_START---' && cat /tmp/cov.json"
                    )
                    container_cmd = ["sh", "-c", shell_cmd]
                else:
                    container_cmd = [
                        "sh",
                        "-c",
                        py_setup + 'exec "$PY" -m pytest ' + " ".join(pytest_args),
                    ]
            elif collect_coverage:
                shell_cmd = (
                    "coverage run --branch --data-file=/tmp/.coverage -m pytest "
                    + " ".join(pytest_args)
                    + " && coverage json --data-file=/tmp/.coverage -o /tmp/cov.json >/dev/null"
                    + " && echo '---MB_COV_START---' && cat /tmp/cov.json"
                )
                container_cmd = ["sh", "-c", shell_cmd]
            else:
                container_cmd = ["python", "-m", "pytest", *pytest_args]

            container_name = f"mb-run-{os.getpid()}-{time.time_ns() % 1_000_000}"
            cmd = self.build_docker_command(
                host_work_dir=work_dir,
                container_cmd=container_cmd,
                container_name=container_name,
                pythonpath=pythonpath,
            )
            start = time.perf_counter()
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
                elapsed_ms = int((time.perf_counter() - start) * 1000)
                stdout = proc.stdout
                cov_json: str | None = None
                marker = "---MB_COV_START---"
                if collect_coverage and marker in stdout:
                    stdout, cov_part = stdout.split(marker, 1)
                    cov_json = cov_part.strip()
                return SandboxRunResult(
                    returncode=proc.returncode,
                    stdout=stdout,
                    stderr=proc.stderr,
                    timed_out=False,
                    duration_ms=elapsed_ms,
                    coverage_json=cov_json,
                )
            except subprocess.TimeoutExpired:
                elapsed_ms = int((time.perf_counter() - start) * 1000)
                subprocess.run(["docker", "kill", container_name], capture_output=True, check=False)
                return SandboxRunResult(
                    returncode=124,
                    stdout="",
                    stderr="Sandbox container timed out",
                    timed_out=True,
                    duration_ms=elapsed_ms,
                )


class LocalSubprocessSandboxRunner:
    """Isolated local subprocess runner for Windows dev and offline CI without Docker daemon."""

    def __init__(
        self,
        *,
        timeout_seconds: int = 20,
        python_executable: Path | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.python_executable = str(python_executable) if python_executable else sys.executable

    def run_pytest(
        self,
        *,
        package_dir: Path,
        test_code: str | None = None,
        module_relpath: str | None = None,
        module_override_source: str | None = None,
        collect_coverage: bool = False,
        fail_fast: bool = False,
        timeout_seconds: int | None = None,
        extra_pythonpath_rel: str | None = None,
        env_name: str | None = None,
    ) -> SandboxRunResult:
        _ = env_name
        timeout = timeout_seconds or self.timeout_seconds
        with tempfile.TemporaryDirectory(prefix="mb-local-") as tmp:
            work_dir = Path(tmp)
            dest_pkg = _prepare_workspace(
                work_dir,
                package_dir=package_dir,
                test_code=test_code,
                module_relpath=module_relpath,
                module_override_source=module_override_source,
            )
            test_target = (
                str(work_dir / "test_generated_mb.py") if test_code is not None else str(dest_pkg)
            )
            tmp_scratch = work_dir / "tmp_scratch"
            tmp_scratch.mkdir(parents=True, exist_ok=True)

            py_paths = [str(dest_pkg)]
            if extra_pythonpath_rel:
                py_paths.insert(0, str(dest_pkg / extra_pythonpath_rel))
            elif (dest_pkg / "src").is_dir():
                py_paths.insert(0, str(dest_pkg / "src"))

            env = {
                "PATH": os.environ.get("PATH", ""),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                "TEMP": str(tmp_scratch),
                "TMP": str(tmp_scratch),
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPATH": os.pathsep.join(py_paths),
            }

            pytest_args = [
                "-q",
                "--tb=short",
                f"--basetemp={tmp_scratch / 'pytest'}",
                "-o",
                f"cache_dir={tmp_scratch / 'cache'}",
            ]
            if fail_fast:
                pytest_args.append("-x")
            pytest_args.append(test_target)

            cov_data = tmp_scratch / ".coverage"
            cov_json_path = tmp_scratch / "cov.json"
            if collect_coverage:
                cmd = [
                    self.python_executable,
                    "-m",
                    "coverage",
                    "run",
                    "--branch",
                    f"--data-file={cov_data}",
                    f"--source={dest_pkg}",
                    "-m",
                    "pytest",
                    *pytest_args,
                ]
            else:
                cmd = [self.python_executable, "-m", "pytest", *pytest_args]

            start = time.perf_counter()
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(tmp_scratch),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                elapsed_ms = int((time.perf_counter() - start) * 1000)
                return SandboxRunResult(
                    returncode=124,
                    stdout="",
                    stderr="Local sandbox subprocess timed out",
                    timed_out=True,
                    duration_ms=elapsed_ms,
                )
            elapsed_ms = int((time.perf_counter() - start) * 1000)

            cov_json_text: str | None = None
            if collect_coverage and proc.returncode == 0 and cov_data.exists():
                subprocess.run(
                    [
                        self.python_executable,
                        "-m",
                        "coverage",
                        "json",
                        f"--data-file={cov_data}",
                        "-o",
                        str(cov_json_path),
                    ],
                    cwd=str(tmp_scratch),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if cov_json_path.exists():
                    cov_json_text = cov_json_path.read_text(encoding="utf-8")

            return SandboxRunResult(
                returncode=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                timed_out=False,
                duration_ms=elapsed_ms,
                coverage_json=cov_json_text,
            )
