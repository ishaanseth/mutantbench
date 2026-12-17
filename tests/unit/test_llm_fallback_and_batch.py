"""Unit tests for Flash-Lite fallback, Gemini 3/4 param hygiene, and Batch sorting."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mutantbench.config import load_budgets_config, load_models_config, load_pricing_config
from mutantbench.llm.batch import (
    build_batch_record,
    prepare_guarded_batch_jsonl,
    should_abort_inflight_batch,
)
from mutantbench.llm.client import GeminiClient, validate_model_generation_params
from mutantbench.llm.guard import BudgetGuard
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.prompts.builder import PromptSpec, build_prompt


@dataclass
class _FakeUsage:
    prompt_token_count: int
    cached_content_token_count: int
    candidates_token_count: int
    thoughts_token_count: int


@dataclass
class _FakeResponse:
    text: str | None
    usage_metadata: _FakeUsage


class _FallbackFakeTransport:
    def __init__(self, fail_models: set[str]) -> None:
        self.fail_models = fail_models
        self.calls: list[tuple[str, int | None, str | None]] = []

    def generate(
        self,
        *,
        model: str,
        contents: str,
        max_output_tokens: int,
        thinking_budget: int | None = None,
        thinking_level: str | None = None,
    ) -> _FakeResponse:
        self.calls.append((model, thinking_budget, thinking_level))
        if model in self.fail_models:
            raise RuntimeError(f"403 PERMISSION_DENIED: access restricted for {model}")
        return _FakeResponse(
            text="OK",
            usage_metadata=_FakeUsage(
                prompt_token_count=100,
                cached_content_token_count=20,
                candidates_token_count=5,
                thoughts_token_count=50,
            ),
        )


def test_parameter_hygiene_blocks_forbidden_params_on_gemini_3_and_4() -> None:
    # Gemini 2.5 uses thinking_budget, not thinking_level
    assert validate_model_generation_params("gemini-2.5-flash-lite", thinking_budget=0) == (0, None)
    with pytest.raises(ValueError, match="thinking_level"):
        validate_model_generation_params("gemini-2.5-flash-lite", thinking_level="low")

    # Gemini 3.x / 4 reject thinking_budget and sampling overrides
    for model in (
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-4-carbon",
    ):
        with pytest.raises(ValueError, match="thinking_budget"):
            validate_model_generation_params(model, thinking_budget=512)
        for bad_key in ("temperature", "top_p", "top_k", "candidate_count"):
            with pytest.raises(ValueError, match=bad_key):
                validate_model_generation_params(
                    model,
                    thinking_level="low",
                    extra_params={bad_key: 0.2},
                )

    # minimal is allowed on 3.5-flash-lite and 3.1-flash-lite, NOT on 3.8-flash or Gemini 4
    assert validate_model_generation_params("gemini-3.5-flash-lite", thinking_level="minimal") == (
        None,
        "minimal",
    )
    assert validate_model_generation_params("gemini-3.1-flash-lite", thinking_level="minimal") == (
        None,
        "minimal",
    )
    for no_minimal in (
        "gemini-3.8-flash",
        "gemini-4-hydrogen",
        "gemini-4-neon",
        "gemini-4-carbon",
    ):
        with pytest.raises(ValueError, match="minimal"):
            validate_model_generation_params(no_minimal, thinking_level="minimal")
        assert validate_model_generation_params(no_minimal, thinking_level="low") == (None, "low")


def test_flash_lite_fallback_chain_uses_model_valid_thinking_params(tmp_path: Path) -> None:
    pricing = load_pricing_config()
    models = load_models_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(tmp_path / "ledger.sqlite3")
    guard = BudgetGuard(pricing, budgets, ledger)

    # Case 1: 2.5 restricted -> falls back to 3.1 (uses thinking_level="low", no thinking_budget)
    t1 = _FallbackFakeTransport(fail_models={"gemini-2.5-flash-lite"})
    client1 = GeminiClient(
        pricing_cfg=pricing,
        models_cfg=models,
        budgets_cfg=budgets,
        ledger=ledger,
        guard=guard,
        transport=t1,
    )
    chosen, errs = client1.resolve_flash_lite_model()
    assert chosen == "gemini-3.1-flash-lite"
    assert len(errs) == 1
    assert t1.calls == [
        ("gemini-2.5-flash-lite", 0, None),
        ("gemini-3.1-flash-lite", None, "low"),
    ]

    # Case 2: 2.5 & 3.1 restricted -> falls back to 3.5 (uses thinking_level="minimal")
    t2 = _FallbackFakeTransport(fail_models={"gemini-2.5-flash-lite", "gemini-3.1-flash-lite"})
    client2 = GeminiClient(
        pricing_cfg=pricing,
        models_cfg=models,
        budgets_cfg=budgets,
        ledger=ledger,
        guard=guard,
        transport=t2,
    )
    chosen2, errs2 = client2.resolve_flash_lite_model()
    assert chosen2 == "gemini-3.5-flash-lite"
    assert len(errs2) == 2
    assert t2.calls[-1] == ("gemini-3.5-flash-lite", None, "minimal")

    s = ledger.summary()
    assert s.total_calls == 2
    assert s.total_thoughts_tokens == 100
    assert s.total_cached_tokens == 40


def test_batch_jsonl_sorts_by_package_and_emits_clean_gen_config(tmp_path: Path) -> None:
    pricing = load_pricing_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(tmp_path / "ledger.sqlite3")
    guard = BudgetGuard(pricing, budgets, ledger)

    prompts = [
        build_prompt(
            PromptSpec("pkg_b", "t2", "pkg_b.m", "f2", "README B", ["def f2():"], "def f2(): pass")
        ),
        build_prompt(
            PromptSpec(
                "pkg_a",
                "t2",
                "pkg_a.m",
                "f2",
                "README A",
                ["def f2():", "def f1():"],
                "def f2(): pass",
            )
        ),
        build_prompt(
            PromptSpec(
                "pkg_a",
                "t1",
                "pkg_a.m",
                "f1",
                "README A",
                ["def f1():", "def f2():"],
                "def f1(): pass",
            )
        ),
    ]
    assert prompts[1].system_block == prompts[2].system_block
    assert prompts[1].package_block == prompts[2].package_block

    batch = prepare_guarded_batch_jsonl(
        prompts=prompts,
        model="gemini-3.8-flash",
        split="P",
        output_path=tmp_path / "batch_38.jsonl",
        guard=guard,
        pilot_p95_output_tokens=1500,
        max_output_tokens=4096,
        thinking_level="low",
        at_utc=datetime(2026, 12, 26, 0, 0, tzinfo=UTC),
    )
    assert batch.ordered_task_ids == ["t1", "t2", "t2"]
    lines = batch.jsonl_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    first = json.loads(lines[0])
    assert first["key"] == "pkg_a::t1"
    gen_cfg = first["request"]["generationConfig"]
    assert gen_cfg == {"maxOutputTokens": 4096, "thinkingConfig": {"thinkingLevel": "LOW"}}
    assert "thinkingBudget" not in str(gen_cfg)
    assert "temperature" not in gen_cfg

    # Verify R3 inflight batch cancel check for 3.8-flash
    assert (
        should_abort_inflight_batch(
            guard, "gemini-3.8-flash", datetime(2026, 12, 31, 17, 59, tzinfo=UTC)
        )
        is False
    )
    assert (
        should_abort_inflight_batch(
            guard, "gemini-3.8-flash", datetime(2026, 12, 31, 18, 0, tzinfo=UTC)
        )
        is True
    )

    # Gemini 4 record must never emit thinkingBudget
    rec_g4 = build_batch_record(
        prompts[0], model="gemini-4-hydrogen", max_output_tokens=4096, thinking_level="low"
    )
    assert rec_g4["request"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}
