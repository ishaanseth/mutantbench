"""Reference test suite coverage gate for candidate tasks."""

from __future__ import annotations

from mutantbench.config import FunctionFilterConfig


def meets_reference_coverage(line_coverage: float, cfg: FunctionFilterConfig) -> bool:
    """Return True if reference tests meet or exceed the minimum line coverage threshold."""
    return line_coverage >= cfg.min_reference_line_coverage
