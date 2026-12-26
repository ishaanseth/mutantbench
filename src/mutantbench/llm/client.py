"""Gemini API client with strict 2.5/3.x/4 param hygiene, Flash-Lite fallback, and offline stub."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from mutantbench.config import BudgetsConfig, ModelsConfig, PricingConfig, base_model_id
from mutantbench.llm.guard import BudgetGuard
from mutantbench.llm.ledger import CallPurpose, SQLiteLedger
from mutantbench.llm.pricing import compute_cost_usd

FORBIDDEN_GEN3_GEN4_PARAMS = frozenset(
    {"thinking_budget", "temperature", "top_p", "top_k", "candidate_count"}
)
MINIMAL_ALLOWED_MODELS = frozenset({"gemini-3.1-flash-lite", "gemini-3.5-flash-lite"})
VALID_THINKING_LEVELS_STANDARD = frozenset({"low", "medium", "high"})
VALID_THINKING_LEVELS_WITH_MINIMAL = frozenset({"minimal", "low", "medium", "high"})


def is_gemini_3_or_4(model: str) -> bool:
    return base_model_id(model).startswith(("gemini-3", "gemini-4", "gemini-helium"))


def validate_model_generation_params(
    model: str,
    *,
    thinking_budget: int | None = None,
    thinking_level: str | None = None,
    extra_params: dict[str, Any] | None = None,
) -> tuple[int | None, str | None]:
    """Validate model-specific thinking and sampling parameters before any live or batch call.

    - Gemini 3.x and 4: NEVER accept `thinking_budget`, `temperature`, `top_p`, `top_k`, or
      `candidate_count`. Use `thinking_level` only; `minimal` is allowed on `gemini-3.1-flash-lite`
      and `gemini-3.5-flash-lite`, NOT on `gemini-3.8-flash` or Gemini 4.
    - Gemini 2.5: uses `thinking_budget` (not `thinking_level`).
    """
    extras = extra_params or {}
    if is_gemini_3_or_4(model):
        if thinking_budget is not None:
            raise ValueError(
                f"Parameter 'thinking_budget' is forbidden on {model}; use 'thinking_level'."
            )
        for key in FORBIDDEN_GEN3_GEN4_PARAMS:
            if extras.get(key) is not None:
                raise ValueError(
                    f"Parameter '{key}' must not be passed to Gemini 3.x/4 model '{model}'."
                )
        if thinking_level is not None:
            normalized = thinking_level.strip().lower()
            allowed = (
                VALID_THINKING_LEVELS_WITH_MINIMAL
                if base_model_id(model) in MINIMAL_ALLOWED_MODELS
                else VALID_THINKING_LEVELS_STANDARD
            )
            if normalized not in allowed:
                raise ValueError(
                    f"Invalid thinking_level='{thinking_level}' for '{model}'; "
                    f"allowed values: {sorted(allowed)}."
                )
            return None, normalized
        return None, None

    # Gemini 2.5 family
    if thinking_level is not None:
        raise ValueError(
            f"Parameter 'thinking_level' is unsupported on {model}; use 'thinking_budget'."
        )
    return thinking_budget, None


@dataclass(frozen=True)
class GenerationResponse:
    call_id: str
    model: str
    text: str
    prompt_tokens: int
    cached_tokens: int
    candidates_tokens: int
    thoughts_tokens: int
    cost_usd: float
    uncached_cost_usd: float


class TransportResponse(Protocol):
    @property
    def text(self) -> str | None: ...
    @property
    def usage_metadata(self) -> Any: ...


class GenAITransport(Protocol):
    """Minimal transport interface wrapping google.genai.Client for testability."""

    def generate(
        self,
        *,
        model: str,
        contents: str,
        max_output_tokens: int,
        thinking_budget: int | None = None,
        thinking_level: str | None = None,
    ) -> TransportResponse: ...


class GoogleGenAITransport:
    """Live Google GenAI SDK transport enforcing clean per-generation GenerateContentConfig."""

    def __init__(self, api_key: str | None = None) -> None:
        from google import genai

        key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise RuntimeError(
                "GEMINI_API_KEY (or GOOGLE_API_KEY) is not set. Export your credited AI Studio "
                "key or run with --offline."
            )
        self._client = genai.Client(api_key=key)

    def generate(
        self,
        *,
        model: str,
        contents: str,
        max_output_tokens: int,
        thinking_budget: int | None = None,
        thinking_level: str | None = None,
    ) -> TransportResponse:
        from google.genai import types

        eff_budget, eff_level = validate_model_generation_params(
            model,
            thinking_budget=thinking_budget,
            thinking_level=thinking_level,
        )
        # Never pass temperature, top_p, top_k, or candidate_count to Gemini 3.x / 4.
        cfg_kwargs: dict[str, Any] = {"max_output_tokens": max_output_tokens}
        if eff_level is not None:
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=types.ThinkingLevel(eff_level.upper())
            )
        elif eff_budget is not None:
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=eff_budget)
        config = types.GenerateContentConfig(**cfg_kwargs)
        return self._client.models.generate_content(
            model=base_model_id(model), contents=contents, config=config
        )


def _is_access_restricted_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    markers = ("403", "404", "permission", "not found", "not_found", "access", "restricted")
    return any(m in msg for m in markers)


class GeminiClient:
    """Guarded Gemini client that enforces BudgetGuard and logs every response to SQLiteLedger."""

    def __init__(
        self,
        *,
        pricing_cfg: PricingConfig,
        models_cfg: ModelsConfig,
        budgets_cfg: BudgetsConfig,
        ledger: SQLiteLedger,
        guard: BudgetGuard,
        transport: GenAITransport | None = None,
    ) -> None:
        self.pricing_cfg = pricing_cfg
        self.models_cfg = models_cfg
        self.budgets_cfg = budgets_cfg
        self.ledger = ledger
        self.guard = guard
        self._transport = transport

    def _get_transport(self) -> GenAITransport:
        if self._transport is None:
            self._transport = GoogleGenAITransport()
        return self._transport

    def generate_live(
        self,
        *,
        model: str,
        prompt: str,
        run_id: str,
        task_id: str,
        purpose: CallPurpose = "dev",
        max_output_tokens: int | None = None,
        thinking_budget: int | None = None,
        thinking_level: str | None = None,
        extra_params: dict[str, Any] | None = None,
        at_utc: datetime | None = None,
        allow_repriced: bool = False,
        allow_dominated_fallback: bool = False,
    ) -> GenerationResponse:
        ts = at_utc or datetime.now(UTC)
        panel_spec = self.models_cfg.panel.get(model)
        eff_max_out = max_output_tokens or (
            panel_spec.max_output_tokens if panel_spec is not None else 2048
        )

        # Resolve defaults per model generation without leaking thinking_budget onto Gemini 3/4.
        resolved_budget = thinking_budget
        resolved_level = thinking_level
        if resolved_budget is None and resolved_level is None and panel_spec is not None:
            resolved_budget = panel_spec.thinking_budget
            resolved_level = panel_spec.thinking_level
        elif resolved_budget is None and resolved_level is None and not is_gemini_3_or_4(model):
            resolved_budget = 0

        eff_budget, eff_level = validate_model_generation_params(
            model,
            thinking_budget=resolved_budget,
            thinking_level=resolved_level,
            extra_params=extra_params,
        )

        est_thinking_tokens = (
            panel_spec.expected_thinking_tokens if panel_spec is not None else (eff_budget or 0)
        )
        est_prompt_tokens = max(len(prompt) // 4, 1)
        est_cost = compute_cost_usd(
            self.pricing_cfg,
            model=model,
            mode="live",
            prompt_tokens=est_prompt_tokens,
            candidates_tokens=eff_max_out,
            thoughts_tokens=est_thinking_tokens,
            at_utc=ts,
            assume_zero_cache=True,
        )
        self.guard.validate_request(
            model=model,
            mode="live",
            purpose=purpose,
            estimated_cost_usd=est_cost,
            n_tasks=1,
            at_utc=ts,
            allow_repriced=allow_repriced,
            allow_dominated_fallback=allow_dominated_fallback,
        )

        call_id = f"live-{uuid.uuid4().hex[:12]}"
        self.ledger.reserve_in_flight(
            call_id=call_id,
            run_id=run_id,
            task_id=task_id,
            model=model,
            mode="live",
            purpose=purpose,
            estimated_cost_usd=est_cost,
            created_at_utc=ts,
        )
        try:
            resp = self._get_transport().generate(
                model=model,
                contents=prompt,
                max_output_tokens=eff_max_out,
                thinking_budget=eff_budget,
                thinking_level=eff_level,
            )
        except Exception:
            self.ledger.mark_cancelled(call_id)
            raise

        usage = getattr(resp, "usage_metadata", None)
        prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        cached_tokens = int(getattr(usage, "cached_content_token_count", 0) or 0)
        candidates_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        thoughts_tokens = int(getattr(usage, "thoughts_token_count", 0) or 0)

        cost_usd = compute_cost_usd(
            self.pricing_cfg,
            model=model,
            mode="live",
            prompt_tokens=prompt_tokens,
            candidates_tokens=candidates_tokens,
            thoughts_tokens=thoughts_tokens,
            cached_tokens=cached_tokens,
            at_utc=ts,
            assume_zero_cache=False,
        )
        uncached_cost_usd = compute_cost_usd(
            self.pricing_cfg,
            model=model,
            mode="live",
            prompt_tokens=prompt_tokens,
            candidates_tokens=candidates_tokens,
            thoughts_tokens=thoughts_tokens,
            cached_tokens=0,
            at_utc=ts,
            assume_zero_cache=True,
        )
        self.ledger.record_completed(
            call_id=call_id,
            run_id=run_id,
            task_id=task_id,
            model=model,
            mode="live",
            purpose=purpose,
            prompt_tokens=prompt_tokens,
            cached_tokens=cached_tokens,
            candidates_tokens=candidates_tokens,
            thoughts_tokens=thoughts_tokens,
            cost_usd=cost_usd,
            uncached_cost_usd=uncached_cost_usd,
            created_at_utc=ts,
        )
        return GenerationResponse(
            call_id=call_id,
            model=model,
            text=str(resp.text or ""),
            prompt_tokens=prompt_tokens,
            cached_tokens=cached_tokens,
            candidates_tokens=candidates_tokens,
            thoughts_tokens=thoughts_tokens,
            cost_usd=cost_usd,
            uncached_cost_usd=uncached_cost_usd,
        )

    def resolve_flash_lite_model(
        self,
        *,
        run_id: str = "smoke",
        at_utc: datetime | None = None,
    ) -> tuple[str, list[str]]:
        """Smoke-test Flash-Lite fallback chain (2.5 -> 3.1 -> 3.5) with model-valid thinking."""
        chain = self.models_cfg.flash_lite_fallback_chain
        errors: list[str] = []
        for idx, candidate in enumerate(chain):
            allow_dominated = idx == len(chain) - 1 and candidate == "gemini-3.5-flash-lite"
            # Let each model use its own valid thinking config from models.yaml
            # (2.5 -> thinking_budget=0; 3.1 -> thinking_level="low"; 3.5 -> "minimal").
            try:
                self.generate_live(
                    model=candidate,
                    prompt="Reply with OK.",
                    run_id=run_id,
                    task_id=f"smoke-{candidate}",
                    purpose="smoke",
                    max_output_tokens=64,
                    at_utc=at_utc,
                    allow_dominated_fallback=allow_dominated,
                )
                return candidate, errors
            except Exception as exc:
                if _is_access_restricted_error(exc):
                    errors.append(f"{candidate}: {exc}")
                    continue
                raise
        raise RuntimeError(f"All Flash-Lite models failed smoke test: {'; '.join(errors)}")


StubProfile = Literal["strong", "weak_high_coverage", "invalid_mocking"]


class OfflineStubClient:
    """Deterministic local test-suite generator for offline vertical slice verification and CI."""

    def __init__(
        self,
        *,
        pricing_cfg: PricingConfig,
        ledger: SQLiteLedger,
        model: str = "gemini-3.1-flash-lite",
    ) -> None:
        self.pricing_cfg = pricing_cfg
        self.ledger = ledger
        self.model = model

    def generate_for_toy_pkg(
        self,
        *,
        profile: StubProfile = "strong",
        run_id: str = "offline-slice",
        task_id: str = "toy_pkg:merge_weighted_intervals",
        prompt_tokens: int = 1200,
    ) -> GenerationResponse:
        if profile == "strong":
            code = _TOY_STRONG_TESTS
        elif profile == "weak_high_coverage":
            code = _TOY_WEAK_HIGH_COV_TESTS
        else:
            code = _TOY_INVALID_MOCKING_TESTS

        candidates_tokens = max(len(code) // 4, 100)
        cost = compute_cost_usd(
            self.pricing_cfg,
            model=self.model,
            mode="live",
            prompt_tokens=prompt_tokens,
            candidates_tokens=candidates_tokens,
            thoughts_tokens=0,
            cached_tokens=0,
            assume_zero_cache=True,
        )
        call_id = f"stub-{profile}-{uuid.uuid4().hex[:8]}"
        self.ledger.record_completed(
            call_id=call_id,
            run_id=run_id,
            task_id=task_id,
            model=self.model,
            mode="live",
            purpose="dev",
            prompt_tokens=prompt_tokens,
            cached_tokens=0,
            candidates_tokens=candidates_tokens,
            thoughts_tokens=0,
            cost_usd=cost,
            uncached_cost_usd=cost,
        )
        return GenerationResponse(
            call_id=call_id,
            model=self.model,
            text=f"```python\n{code}\n```",
            prompt_tokens=prompt_tokens,
            cached_tokens=0,
            candidates_tokens=candidates_tokens,
            thoughts_tokens=0,
            cost_usd=cost,
            uncached_cost_usd=cost,
        )


_TOY_STRONG_TESTS = """from __future__ import annotations

import pytest
from toy_pkg.intervals import merge_weighted_intervals


def test_empty_and_all_filtered() -> None:
    assert merge_weighted_intervals([]) == []
    assert merge_weighted_intervals([(1, 2, 0.4)], min_weight=0.5) == []
    assert merge_weighted_intervals([(1, 2, -1.0)], min_weight=-2.0) == []


def test_validation_errors() -> None:
    with pytest.raises(ValueError):
        merge_weighted_intervals([(1, 2, 1.0)], max_gap=-1)
    with pytest.raises(ValueError):
        merge_weighted_intervals([(4, 2, 1.0)])


def test_exact_boundary_and_weighted_average() -> None:
    # Span of (0, 0) is 1; span of (1, 3) is 3 => weighted avg = (10*1 + 2*3)/4 = 4.0
    out = merge_weighted_intervals([(1, 3, 2.0), (0, 0, 10.0)], min_weight=0.0, max_gap=1)
    assert out == [(0, 3, 4.0)]

    # Exact min_weight and zero weight boundary
    assert merge_weighted_intervals([(2, 2, 0.0)], min_weight=0.0) == [(2, 2, 0.0)]
    assert merge_weighted_intervals([(2, 2, 1.5)], min_weight=1.5) == [(2, 2, 1.5)]


def test_nested_interval_preserves_outer_end_and_gap_split() -> None:
    # (1, 10, 2.0) span=10, (3, 5, 12.0) span=3 -> end stays 10, avg=(20+36)/13 = 4.307692
    # (12, 13, 5.0) does NOT merge with max_gap=1 (12 > 10 + 1)
    out = merge_weighted_intervals(
        [(3, 5, 12.0), (12, 13, 5.0), (1, 10, 2.0)],
        min_weight=1.0,
        max_gap=1,
    )
    assert out == [(1, 10, 4.307692), (12, 13, 5.0)]


def test_exact_gap_merge_and_tie_sorting() -> None:
    # (1, 2) and (4, 5) merge at max_gap=2 (4 <= 2 + 2) but split at max_gap=1
    assert merge_weighted_intervals([(4, 5, 6.0), (1, 2, 2.0)], max_gap=2) == [(1, 5, 4.0)]
    assert merge_weighted_intervals([(4, 5, 6.0), (1, 2, 2.0)], max_gap=1) == [
        (1, 2, 2.0),
        (4, 5, 6.0),
    ]
"""

_TOY_WEAK_HIGH_COV_TESTS = """from __future__ import annotations

import pytest
from toy_pkg.intervals import merge_weighted_intervals


def test_smoke_everything_runs() -> None:
    assert isinstance(merge_weighted_intervals([]), list)
    assert isinstance(merge_weighted_intervals([(1, 2, 0.1)], min_weight=1.0), list)
    res = merge_weighted_intervals([(1, 3, 2.0), (2, 5, 4.0), (10, 11, 1.0)], max_gap=1)
    assert isinstance(res, list)
    assert len(res) >= 1
    with pytest.raises(ValueError):
        merge_weighted_intervals([(5, 1, 1.0)])
    with pytest.raises(ValueError):
        merge_weighted_intervals([(1, 2, 1.0)], max_gap=-2)
"""

_TOY_INVALID_MOCKING_TESTS = """from __future__ import annotations

from unittest.mock import patch
from toy_pkg import intervals


def test_cheating_mock() -> None:
    with patch("toy_pkg.intervals.merge_weighted_intervals", return_value=[(1, 2, 1.0)]):
        assert intervals.merge_weighted_intervals([]) == [(1, 2, 1.0)]
"""
