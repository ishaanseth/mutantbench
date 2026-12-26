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
    collect_batch_job,
    prepare_guarded_batch_jsonl,
    should_abort_inflight_batch,
    submit_batch_jsonl,
)
from mutantbench.llm.client import GeminiClient, validate_model_generation_params
from mutantbench.llm.guard import BudgetGuard
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.prompts.builder import PromptSpec, build_prompt, extract_python_code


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
        "gemini-helium",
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
        "gemini-helium",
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

    # Case 1: 3.1-flash-lite succeeds directly (uses thinking_level="low", no thinking_budget)
    t1 = _FallbackFakeTransport(fail_models=set())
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
    assert errs == []
    assert t1.calls == [("gemini-3.1-flash-lite", None, "low")]

    # Case 2: 3.1 restricted -> falls back to 3.5 (uses thinking_level="minimal")
    t2 = _FallbackFakeTransport(fail_models={"gemini-3.1-flash-lite"})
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
    assert len(errs2) == 1
    assert t2.calls == [
        ("gemini-3.1-flash-lite", None, "low"),
        ("gemini-3.5-flash-lite", None, "minimal"),
    ]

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

    # Gemini 4 / Helium records must never emit thinkingBudget
    rec_g4 = build_batch_record(
        prompts[0], model="gemini-4-hydrogen", max_output_tokens=4096, thinking_level="low"
    )
    assert rec_g4["request"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}
    rec_he = build_batch_record(
        prompts[0], model="gemini-helium", max_output_tokens=4096, thinking_level="low"
    )
    assert rec_he["request"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}
    rec_he_med = build_batch_record(
        prompts[0], model="gemini-helium@medium", max_output_tokens=8192, thinking_level="medium"
    )
    assert rec_he_med["request"]["generationConfig"] == {
        "maxOutputTokens": 8192,
        "thinkingConfig": {"thinkingLevel": "MEDIUM"},
    }
    rec_neon_hi = build_batch_record(
        prompts[0], model="gemini-4-neon@high", max_output_tokens=16384, thinking_level="high"
    )
    assert rec_neon_hi["request"]["generationConfig"] == {
        "maxOutputTokens": 16384,
        "thinkingConfig": {"thinkingLevel": "HIGH"},
    }


def test_extract_python_code_handles_unclosed_fence_and_truncated_tail() -> None:
    raw = (
        "Here are the comprehensive pytest tests:\n\n"
        "```python\n"
        "import pytest\n\n"
        "def test_complete():\n"
        "    assert 1 + 1 == 2\n\n"
        "def test_truncated():\n"
        "    assert (1 + 2 ==\n"
    )
    extracted = extract_python_code(raw)
    assert "Here are the comprehensive" not in extracted
    assert "def test_complete():" in extracted
    assert "def test_truncated():" not in extracted
    compile(extracted, "<salvaged>", "exec")


def test_batch_submit_collect_and_r3_cancel_guard(tmp_path: Path) -> None:
    pricing = load_pricing_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(tmp_path / "batch_ledger.sqlite3")
    guard = BudgetGuard(pricing, budgets, ledger)

    batch_jsonl = tmp_path / "batch.jsonl"
    batch_jsonl.write_text(
        json.dumps({"key": "pkg_a::pkg_a==0.1:m.py:f::orig::s0", "request": {}}) + "\n",
        encoding="utf-8",
    )

    class _FakeFiles:
        def __init__(self, payload: bytes) -> None:
            self.payload = payload

        def upload(self, *, file: str, config: dict[str, object]) -> object:
            return type("F", (), {"name": "files/in-1"})()

        def download(self, *, file: str) -> bytes:
            return self.payload

    class _FakeBatches:
        def __init__(self, state: str = "JOB_STATE_SUCCEEDED") -> None:
            self.state = state
            self.cancelled: list[str] = []

        def create(self, *, model: str, src: str, config: dict[str, object]) -> object:
            return type("J", (), {"name": "batches/job-1"})()

        def get(self, *, name: str) -> object:
            dest = type("D", (), {"file_name": "files/out-1"})()
            return type("J", (), {"name": name, "state": self.state, "dest": dest})()

        def cancel(self, *, name: str) -> None:
            self.cancelled.append(name)

    resp_line = json.dumps(
        {
            "key": "pkg_a::pkg_a==0.1:m.py:f::orig::s0",
            "response": {
                "candidates": [
                    {"content": {"parts": [{"text": "```python\ndef test_a(): assert True\n```"}]}}
                ],
                "usageMetadata": {
                    "promptTokenCount": 2000,
                    "cachedContentTokenCount": 1000,
                    "candidatesTokenCount": 400,
                    "thoughtsTokenCount": 200,
                },
            },
        }
    ).encode("utf-8")

    fake_client = type(
        "C", (), {"files": _FakeFiles(resp_line), "batches": _FakeBatches("JOB_STATE_SUCCEEDED")}
    )()

    sub = submit_batch_jsonl(
        jsonl_path=batch_jsonl,
        model="gemini-3.8-flash",
        split="PANEL",
        projected_usd=0.05,
        guard=guard,
        ledger=ledger,
        jobs_manifest_path=tmp_path / "submitted_jobs.json",
        genai_client=fake_client,
        at_utc=datetime(2026, 12, 20, 0, 0, tzinfo=UTC),
    )
    assert sub.job_name == "batches/job-1"
    assert ledger.summary().in_flight_usd == 0.05

    gen_out = tmp_path / "generations.jsonl"
    col = collect_batch_job(
        job_name=sub.job_name,
        model="gemini-3.8-flash",
        reservation_call_id=sub.call_id,
        output_generations_jsonl=gen_out,
        pricing_cfg=pricing,
        guard=guard,
        ledger=ledger,
        wait=True,
        genai_client=fake_client,
        at_utc_fn=lambda: datetime(2026, 12, 20, 1, 0, tzinfo=UTC),
    )
    assert col.responses_written == 1
    assert col.cache_hit_ratio == 0.5
    assert col.total_cost_usd > 0.0
    assert ledger.summary().in_flight_usd == 0.0
    row = json.loads(gen_out.read_text(encoding="utf-8").splitlines()[0])
    assert row["variant_id"] == "pkg_a==0.1:m.py:f::orig"
    assert row["sample_idx"] == 0
    assert "def test_a()" in row["test_code"]

    # Running 3.8-flash batch past 2026-12-31 18:00 UTC must auto-cancel under R3
    running_batches = _FakeBatches("JOB_STATE_RUNNING")
    cancel_client = type("C", (), {"files": _FakeFiles(b""), "batches": running_batches})()
    with pytest.raises(RuntimeError, match="R3 repricing deadline guard"):
        collect_batch_job(
            job_name="batches/job-late",
            model="gemini-3.8-flash",
            reservation_call_id=None,
            output_generations_jsonl=gen_out,
            pricing_cfg=pricing,
            guard=guard,
            ledger=ledger,
            wait=True,
            genai_client=cancel_client,
            at_utc_fn=lambda: datetime(2026, 12, 31, 18, 5, tzinfo=UTC),
        )
    assert running_batches.cancelled == ["batches/job-late"]
