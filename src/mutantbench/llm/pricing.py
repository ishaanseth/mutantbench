"""Date-aware Gemini pricing calculations including thinking tokens and Batch discounts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from mutantbench.config import (
    ModelPricingSpec,
    PricingConfig,
    RateWindow,
    base_model_id,
    parse_utc,
)

CallMode = Literal["batch", "live"]


@dataclass(frozen=True)
class EffectiveRates:
    model: str
    mode: CallMode
    input_per_million: float
    output_per_million: float
    cached_input_per_million: float
    requires_allow_repriced: bool


def resolve_model_spec(pricing_cfg: PricingConfig, model: str) -> ModelPricingSpec:
    if model in pricing_cfg.models:
        return pricing_cfg.models[model]
    base = base_model_id(model)
    if base in pricing_cfg.models:
        return pricing_cfg.models[base]
    raise KeyError(f"Unknown model in pricing config: {model}")


def resolve_model_window(
    pricing_cfg: PricingConfig,
    model: str,
    at_utc: datetime | None = None,
) -> RateWindow:
    """Resolve the active pricing window for a model at a given UTC timestamp."""
    ts = parse_utc(at_utc) if at_utc is not None else datetime.now(UTC)
    spec = resolve_model_spec(pricing_cfg, model)
    matched: RateWindow | None = None
    for window in sorted(spec.windows, key=lambda w: parse_utc(w.effective_from)):
        start = parse_utc(window.effective_from)
        end = parse_utc(window.effective_until) if window.effective_until is not None else None
        if ts >= start and (end is None or ts < end):
            matched = window
    if matched is None:
        raise ValueError(f"No active pricing window for {model} at {ts.isoformat()}")
    return matched


def resolve_effective_rates(
    pricing_cfg: PricingConfig,
    model: str,
    mode: CallMode,
    at_utc: datetime | None = None,
) -> EffectiveRates:
    """Return effective input, output, and cached-input rates per 1M tokens."""
    spec = resolve_model_spec(pricing_cfg, model)
    window = resolve_model_window(pricing_cfg, model, at_utc=at_utc)
    multiplier = pricing_cfg.batch_discount if mode == "batch" else 1.0
    in_rate = window.input_per_million * multiplier
    out_rate = window.output_per_million * multiplier
    cache_mult = (
        spec.cached_input_multiplier
        if spec.cached_input_multiplier is not None
        else pricing_cfg.cached_input_multiplier
    )
    cached_rate = in_rate * cache_mult
    return EffectiveRates(
        model=model,
        mode=mode,
        input_per_million=in_rate,
        output_per_million=out_rate,
        cached_input_per_million=cached_rate,
        requires_allow_repriced=window.requires_allow_repriced,
    )


def compute_cost_usd(
    pricing_cfg: PricingConfig,
    model: str,
    mode: CallMode,
    prompt_tokens: int,
    candidates_tokens: int,
    thoughts_tokens: int = 0,
    cached_tokens: int = 0,
    at_utc: datetime | None = None,
    assume_zero_cache: bool = False,
) -> float:
    """Compute USD cost for a Gemini call; thinking tokens are billed at the output rate."""
    if min(prompt_tokens, candidates_tokens, thoughts_tokens, cached_tokens) < 0:
        raise ValueError("Token counts must be non-negative")
    effective_cached = 0 if assume_zero_cache else min(cached_tokens, prompt_tokens)
    uncached_prompt = prompt_tokens - effective_cached
    billable_output = candidates_tokens + thoughts_tokens

    rates = resolve_effective_rates(pricing_cfg, model, mode, at_utc=at_utc)
    input_cost = (uncached_prompt / 1_000_000.0) * rates.input_per_million
    cached_cost = (effective_cached / 1_000_000.0) * rates.cached_input_per_million
    output_cost = (billable_output / 1_000_000.0) * rates.output_per_million
    return round(input_cost + cached_cost + output_cost, 8)
