"""Unit tests for hardened Docker sandbox CLI arguments, mount safety, and execution paths."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

from mutantbench.config import default_repo_root
from mutantbench.sandbox.limits import SandboxLimits
from mutantbench.sandbox.runner import DockerSandboxRunner

TOY_PKG = default_repo_root() / "tests" / "fixtures" / "toy_pkg"


def test_docker_sandbox_command_uses_safe_bind_mount_and_tmpfs_mode_1777(tmp_path: Path) -> None:
    spaced_dir = tmp_path / "API Credit" / "work dir"
    spaced_dir.mkdir(parents=True)
    runner = DockerSandboxRunner(
        image="mb-runner-base:latest",
        limits=SandboxLimits(
            runtime="runsc",
            memory="2g",
            cpus="1",
            pids_limit=256,
            tmpfs_size="256m",
            timeout_seconds=15,
        ),
    )
    cmd = runner.build_docker_command(
        host_work_dir=spaced_dir,
        container_cmd=["python", "-m", "pytest", "-q"],
        container_name="mb-test-1",
    )
    assert "--runtime=runsc" in cmd
    assert "--network=none" in cmd
    assert "--read-only" in cmd
    assert "--memory=2g" in cmd
    assert "--cpus=1" in cmd
    assert "--pids-limit=256" in cmd
    assert "/tmp:rw,nosuid,nodev,mode=1777,size=256m" in cmd
    assert "--mount" in cmd
    mount_val = cmd[cmd.index("--mount") + 1]
    assert mount_val.startswith("type=bind,src=")
    assert mount_val.endswith(",dst=/work,ro")
    assert "API Credit" in mount_val


def test_docker_runner_extracts_coverage_marker_and_kills_on_timeout() -> None:
    runner = DockerSandboxRunner(
        image="mb-runner-base:ci",
        limits=SandboxLimits(runtime="runc", timeout_seconds=5),
    )
    fake_stdout = '1 passed\n---MB_COV_START---\n{"files": {}}\n'
    completed = subprocess.CompletedProcess(
        args=["docker"], returncode=0, stdout=fake_stdout, stderr=""
    )
    with patch("mutantbench.sandbox.runner.subprocess.run", return_value=completed):
        res = runner.run_pytest(
            package_dir=TOY_PKG,
            test_code="def test_ok(): assert True\n",
            collect_coverage=True,
        )
    assert res.returncode == 0
    assert res.timed_out is False
    assert res.coverage_json == '{"files": {}}'

    # Timeout path invokes `docker kill <container_name>`
    calls: list[list[str]] = []

    def _side_effect(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    with patch("mutantbench.sandbox.runner.subprocess.run", side_effect=_side_effect):
        res_to = runner.run_pytest(
            package_dir=TOY_PKG,
            test_code="def test_slow(): pass\n",
            timeout_seconds=1,
        )
    assert res_to.timed_out is True
    assert res_to.returncode == 124
    assert any(c[:2] == ["docker", "kill"] for c in calls)


def test_docker_runner_uses_env_python_and_src_pythonpath(tmp_path: Path) -> None:
    pkg = tmp_path / "src_pkg"
    (pkg / "src" / "demo").mkdir(parents=True)
    (pkg / "src" / "demo" / "__init__.py").write_text("", encoding="utf-8")

    runner = DockerSandboxRunner(
        image="mb-envs:v1",
        limits=SandboxLimits(runtime="runc", timeout_seconds=5),
    )
    captured: list[list[str]] = []

    def _fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured.append(cmd)
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="1 passed\n", stderr="")

    with patch("mutantbench.sandbox.runner.subprocess.run", side_effect=_fake_run):
        res = runner.run_pytest(
            package_dir=pkg,
            test_code="def test_ok(): assert True\n",
            env_name="more-itertools-10.1.0",
        )
    assert res.returncode == 0
    assert len(captured) == 1
    cmd = captured[0]
    assert "PYTHONPATH=/work/pkg/src:/work/pkg" in cmd
    assert any("/envs/more-itertools-10.1.0/bin/python" in tok for tok in cmd)
