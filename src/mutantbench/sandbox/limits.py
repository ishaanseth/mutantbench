"""Resource and isolation limits for sandboxed pytest execution."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class SandboxLimits:
    runtime: str = "runsc"
    memory: str = "2g"
    cpus: str = "1"
    pids_limit: int = 256
    tmpfs_size: str = "256m"
    timeout_seconds: int = 20

    @classmethod
    def from_env(cls, timeout_seconds: int = 20) -> SandboxLimits:
        runtime = os.environ.get("SANDBOX_RUNTIME", "runsc")
        return cls(runtime=runtime, timeout_seconds=timeout_seconds)
