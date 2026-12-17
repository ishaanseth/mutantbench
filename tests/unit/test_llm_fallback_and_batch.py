"""Unit tests for Flash-Lite smoke fallback, thinking-token ledger logging, and Batch sorting."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mutantbench.config import load_budgets_config, load_models_config, load_pricing_config
from mutantbench.llm.batch import prepare_guarded_batch_jsonl
from mutantbench.llm.client import GeminiClient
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
        self.calls: list[str] = []

    def generate(
        self,
        *,
        model: str,
        contents: str,
        max_output_tokens: int,
        thinking_budget: int | None,
    ) -> _FakeResponse:
        self.calls.append(model)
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


def test_flash_lite_fallback_chain_25_to_31_to_35(tmp_path: Path) -> None:
    pricing = load_pricing_config()
    models = load_models_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(tmp_path / "ledger.sqlite3")
    guard = BudgetGuard(pricing, budgets, ledger)

    # Case 1: 2.5 restricted -> falls back to 3.1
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
    assert t1.calls == ["gemini-2.5-flash-lite", "gemini-3.1-flash-lite"]

    # Case 2: both 2.5 and 3.1 restricted -> falls back to 3.5 (with explicit fallback flag)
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

    # Ledger recorded thinking tokens and cache hits for both succeeding calls
    s = ledger.summary()
    assert s.total_calls == 2
    assert s.total_thoughts_tokens == 100
    assert s.total_cached_tokens == 40


def test_batch_jsonl_sorts_by_package_and_task_id_for_implicit_caching(tmp_path: Path) -> None:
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
    # Verify byte-identical prefix blocks for tasks sharing the same package
    assert prompts[1].system_block == prompts[2].system_block
    assert prompts[1].package_block == prompts[2].package_block

    batch = prepare_guarded_batch_jsonl(
        prompts=prompts,
        model="gemini-2.5-flash-lite",
        split="P",
        output_path=tmp_path / "batch.jsonl",
        guard=guard,
        pilot_p95_output_tokens=1500,
        max_output_tokens=2048,
        thinking_budget=0,
        at_utc=datetime(2026, 12, 26, 0, 0, tzinfo=UTC),
    )
    assert batch.ordered_task_ids == ["t1", "t2", "t2"]
    lines = batch.jsonl_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert '"pkg_a::t1"' in lines[0]
    assert '"pkg_a::t2"' in lines[1]
    assert '"pkg_b::t2"' in lines[2]
