"""Typed YAML configuration loaders for MutantBench."""

from __future__ import annotations

import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


def default_repo_root() -> Path:
    """Resolve repository root from MB_REPO_ROOT, source tree, CWD, or container /app."""
    env_root = os.environ.get("MB_REPO_ROOT")
    if env_root:
        p = Path(env_root)
        if (p / "config").is_dir():
            return p
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "config").is_dir():
        return candidate
    cwd = Path.cwd()
    if (cwd / "config").is_dir():
        return cwd
    app_dir = Path("/app")
    if (app_dir / "config").is_dir():
        return app_dir
    return candidate


def base_model_id(model: str) -> str:
    """Strip optional `@thinking_level` alias suffix to obtain the canonical API model ID."""
    return model.split("@", 1)[0]


def parse_utc(value: str | datetime) -> datetime:
    """Parse an ISO-8601 timestamp into timezone-aware UTC datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    normalized = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class RateWindow(BaseModel):
    effective_from: datetime
    effective_until: datetime | None = None
    input_per_million: float
    output_per_million: float
    requires_allow_repriced: bool = False


class ModelPricingSpec(BaseModel):
    family: str
    dominated_fallback_only: bool = False
    cached_input_multiplier: float | None = None
    batch_submit_deadline_utc: datetime | None = None
    batch_cancel_deadline_utc: datetime | None = None
    live_cutoff_utc: datetime | None = None
    min_headroom_usd: float | None = None
    windows: list[RateWindow]


class PricingConfig(BaseModel):
    as_of: str
    pricing_source: str
    batch_discount: float = 0.50
    cached_input_multiplier: float = 0.25
    models: dict[str, ModelPricingSpec]


class ContaminationConfig(BaseModel):
    cutoff_date: date
    pre_cutoff_before: date
    notes: str = ""


class PanelModelSpec(BaseModel):
    published_cutoff: date | None = None
    ga_date: date | None = None
    fallback_only: bool = False
    samples_k: int = 1
    variants: int = 100
    splits: list[str] = Field(default_factory=list)
    thinking_budget: int | None = None
    thinking_level: str | None = None
    expected_thinking_tokens: int = 0
    max_output_tokens: int = 4096
    optional: bool = False


class ModelsConfig(BaseModel):
    contamination: ContaminationConfig
    flash_lite_fallback_chain: list[str]
    panel: dict[str, PanelModelSpec]


class GeminiBudgetConfig(BaseModel):
    pool_total_usd: float = 70.0
    mutantbench_cap_usd: float = 30.0
    pit_alpha_cap_usd: float = 30.0
    reserve_usd: float = 10.0
    dev_live_cap_usd: float = 3.0
    pilot_max_tasks_per_model: int = 20
    pilot_output_safety_factor: float = 1.2
    pilot_live_cutoff_utc: datetime


class GcpBudgetConfig(BaseModel):
    pool_total_usd: float = 300.0
    mutantbench_target_usd: float = 100.0
    pit_alpha_target_usd: float = 150.0
    reserve_usd: float = 50.0
    killswitch_stage1_usd: float = 50.0
    killswitch_stage1_ratio: float = 0.50
    killswitch_stage2_usd: float = 75.0
    killswitch_stage2_ratio: float = 0.75
    credit_start_date: date
    credit_expiry_date: date
    decommission_deadline: date
    region: str = "us-central1"
    billing_mode: str = "active_direct"


class BudgetsConfig(BaseModel):
    gemini: GeminiBudgetConfig
    gcp: GcpBudgetConfig


class PackageSelectionConfig(BaseModel):
    min_packages_post_cutoff: int = 25
    max_packages_post_cutoff: int = 30
    min_packages_pre_cutoff: int = 8
    max_packages_pre_cutoff: int = 10
    bq_download_window_days: int = 7
    bq_max_bytes_billed: int = 50_000_000_000
    supported_python_versions: list[str] = Field(default_factory=lambda: ["3.11", "3.12"])


class FunctionFilterConfig(BaseModel):
    min_loc: int = 5
    max_loc: int = 80
    min_cyclomatic_complexity: int = 3
    min_reference_line_coverage: float = 0.60
    min_mutants: int = 10
    max_mutants: int = 40
    fallback_max_mutants: int = 25
    max_tasks_per_package: int = 20
    forbidden_calls: list[str] = Field(default_factory=list)


class SelectionConfig(BaseModel):
    package_selection: PackageSelectionConfig
    function_filter: FunctionFilterConfig


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    return data


def load_pricing_config(config_dir: Path | None = None) -> PricingConfig:
    base = config_dir or (default_repo_root() / "config")
    return PricingConfig.model_validate(_read_yaml(base / "pricing.yaml"))


def load_models_config(config_dir: Path | None = None) -> ModelsConfig:
    base = config_dir or (default_repo_root() / "config")
    return ModelsConfig.model_validate(_read_yaml(base / "models.yaml"))


def load_budgets_config(config_dir: Path | None = None) -> BudgetsConfig:
    base = config_dir or (default_repo_root() / "config")
    return BudgetsConfig.model_validate(_read_yaml(base / "budgets.yaml"))


def load_selection_config(config_dir: Path | None = None) -> SelectionConfig:
    base = config_dir or (default_repo_root() / "config")
    return SelectionConfig.model_validate(_read_yaml(base / "selection.yaml"))
