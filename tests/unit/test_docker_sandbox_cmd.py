"""Unit tests for hardened Docker sandbox CLI arguments and limits."""

from __future__ import annotations

from pathlib import Path

from mutantbench.sandbox.limits import SandboxLimits
from mutantbench.sandbox.runner import DockerSandboxRunner


def test_docker_sandbox_command_enforces_gvisor_network_none_and_limits(tmp_path: Path) -> None:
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
        host_work_dir=tmp_path,
        container_cmd=["python", "-m", "pytest", "-q"],
        container_name="mb-test-1",
    )
    assert "--runtime=runsc" in cmd
    assert "--network=none" in cmd
    assert "--read-only" in cmd
    assert "--memory=2g" in cmd
    assert "--cpus=1" in cmd
    assert "--pids-limit=256" in cmd
    assert any(arg.endswith(":/work:ro") for arg in cmd)
