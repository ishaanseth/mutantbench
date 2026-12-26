"""Unit tests for config loading, date-aware pricing, SQLite ledger, and R1-R5 guardrails."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from mutantbench.config import load_budgets_config, load_models_config, load_pricing_config
from mutantbench.llm.guard import BudgetGuard, BudgetGuardError
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.llm.pricing import compute_cost_usd


def test_b1_core_sweep_budget_arithmetic_matches_guardrails() -> None:
    """Verify exact B1 core sweep math (~$23.08 core subtotal, under $30 cap)."""
    pricing = load_pricing_config()
    pre_deadline = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)

    c_25 = compute_cost_usd(
        pricing, "gemini-2.5-flash-lite", "batch", 12_600_000, 3_150_000, at_utc=pre_deadline
    )
    c_31 = compute_cost_usd(
        pricing, "gemini-3.1-flash-lite", "batch", 12_600_000, 4_200_000, at_utc=pre_deadline
    )
    c_38 = compute_cost_usd(
        pricing, "gemini-3.8-flash", "batch", 4_200_000, 1_750_000, at_utc=pre_deadline
    )
    c_h = compute_cost_usd(
        pricing, "gemini-4-hydrogen", "batch", 3_000_000, 1_250_000, at_utc=pre_deadline
    )
    c_n = compute_cost_usd(pricing, "gemini-4-neon", "batch", 900_000, 525_000, at_utc=pre_deadline)
    c_carbon = compute_cost_usd(
        pricing, "gemini-4-carbon", "batch", 300_000, 175_000, at_utc=pre_deadline
    )

    assert c_25 == pytest.approx(1.26, abs=0.01)
    assert c_31 == pytest.approx(4.725, abs=0.01)
    assert c_38 == pytest.approx(4.85625, abs=0.01)
    assert c_h == pytest.approx(6.9375, abs=0.01)
    assert c_n == pytest.approx(5.2875, abs=0.01)
    assert c_carbon == pytest.approx(2.35, abs=0.01)

    core_total = c_25 + c_31 + c_38 + c_h + c_n
    assert core_total == pytest.approx(23.06625, abs=0.02)
    assert core_total + 3.0 + 2.3 < 30.0


def test_thinking_tokens_billed_at_output_rate_and_38_repricing() -> None:
    pricing = load_pricing_config()
    dec = datetime(2026, 12, 20, 0, 0, tzinfo=UTC)
    jan = datetime(2027, 1, 2, 0, 0, tzinfo=UTC)

    # 1M candidates + 1M thoughts on 3.8-flash live in Dec = 2M * $3.75 = $7.50
    cost_dec = compute_cost_usd(
        pricing,
        "gemini-3.8-flash",
        "live",
        prompt_tokens=0,
        candidates_tokens=1_000_000,
        thoughts_tokens=1_000_000,
        at_utc=dec,
    )
    # In Jan 2027, both input ($0.75->$1.50) and output ($3.75->$7.50) double
    cost_jan = compute_cost_usd(
        pricing,
        "gemini-3.8-flash",
        "live",
        prompt_tokens=1_000_000,
        candidates_tokens=1_000_000,
        thoughts_tokens=1_000_000,
        at_utc=jan,
    )
    cost_jan_batch = compute_cost_usd(
        pricing,
        "gemini-3.8-flash",
        "batch",
        prompt_tokens=1_000_000,
        candidates_tokens=1_000_000,
        thoughts_tokens=0,
        at_utc=jan,
    )
    assert cost_dec == pytest.approx(7.50)
    assert cost_jan == pytest.approx(16.50)  # $1.50 in + 2M * $7.50 out
    assert cost_jan_batch == pytest.approx(4.50)  # $0.75 in + $3.75 out (2x Dec batch $2.25)

    # gemini-helium: $1.50/$7.50 live ($0.075 cached = 95% discount), $0.75/$3.75 Batch ($0.0375)
    he_live = compute_cost_usd(
        pricing,
        "gemini-helium",
        "live",
        prompt_tokens=2_000_000,
        cached_tokens=1_000_000,
        candidates_tokens=500_000,
        thoughts_tokens=500_000,
        at_utc=dec,
    )
    he_batch = compute_cost_usd(
        pricing,
        "gemini-helium",
        "batch",
        prompt_tokens=2_000_000,
        cached_tokens=1_000_000,
        candidates_tokens=500_000,
        thoughts_tokens=500_000,
        at_utc=dec,
    )
    assert he_live == pytest.approx(1.50 + 0.075 + 7.50)
    assert he_batch == pytest.approx(0.75 + 0.0375 + 3.75)

    # Alias `model@thinking_level` inherits base pricing (including Helium 95% cache discount)
    he_med = compute_cost_usd(
        pricing,
        "gemini-helium@medium",
        "batch",
        prompt_tokens=2_000_000,
        cached_tokens=1_000_000,
        candidates_tokens=500_000,
        thoughts_tokens=500_000,
        at_utc=dec,
    )
    assert he_med == pytest.approx(he_batch)


def test_models_config_locks_post_cutoff_and_fallback_chain() -> None:
    models = load_models_config()
    assert models.contamination.cutoff_date.isoformat() == "2026-12-01"
    assert models.contamination.pre_cutoff_before.isoformat() == "2024-01-31"
    assert models.flash_lite_fallback_chain == [
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
    ]


def test_guard_enforces_r1_r2_r3_r4_r5_and_lock_sentinel(tmp_path: Path) -> None:
    pricing = load_pricing_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(tmp_path / "ledger.sqlite3")
    lock_file = tmp_path / "LOCKED"
    guard = BudgetGuard(pricing, budgets, ledger, lock_path=lock_file)

    dec_26 = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)
    dec_29 = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
    dec_31_cancel = datetime(2026, 12, 31, 18, 0, tzinfo=UTC)
    jan_01 = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    jan_12 = datetime(2027, 1, 12, 0, 0, tzinfo=UTC)

    # R1: Bulk live rejected
    with pytest.raises(BudgetGuardError) as exc:
        guard.validate_request(
            model="gemini-2.5-flash-lite",
            mode="live",
            purpose="bulk",
            estimated_cost_usd=0.01,
            at_utc=dec_26,
        )
    assert exc.value.rule == "R1"

    # R1: Dev live non-flash-lite rejected
    with pytest.raises(BudgetGuardError) as exc:
        guard.validate_request(
            model="gemini-4-hydrogen",
            mode="live",
            purpose="dev",
            estimated_cost_usd=0.01,
            at_utc=dec_26,
        )
    assert exc.value.rule == "R1"

    # R2: Live Gemini 4 rejected on/after 2027-01-12
    with pytest.raises(BudgetGuardError) as exc:
        guard.validate_request(
            model="gemini-4-hydrogen",
            mode="live",
            purpose="action",
            estimated_cost_usd=0.01,
            at_utc=jan_12,
        )
    assert exc.value.rule == "R2"

    # R3: 3.8-flash allowed Dec 26, blocked Dec 29 submit, cancel flag Dec 31 18:00, blocked Jan 1
    guard.validate_request(
        model="gemini-3.8-flash",
        mode="batch",
        purpose="bulk",
        estimated_cost_usd=1.0,
        at_utc=dec_26,
    )
    assert guard.should_cancel_38_flash_batches(dec_26) is False
    assert guard.should_cancel_38_flash_batches(dec_31_cancel) is True

    with pytest.raises(BudgetGuardError) as exc:
        guard.validate_request(
            model="gemini-3.8-flash",
            mode="batch",
            purpose="bulk",
            estimated_cost_usd=1.0,
            at_utc=dec_29,
        )
    assert exc.value.rule == "R3"

    with pytest.raises(BudgetGuardError) as exc:
        guard.validate_request(
            model="gemini-3.8-flash",
            mode="batch",
            purpose="bulk",
            estimated_cost_usd=1.0,
            at_utc=jan_01,
        )
    assert exc.value.rule == "R3"

    # R4: 3.5-flash-lite blocked by default, allowed with explicit fallback flag
    with pytest.raises(BudgetGuardError) as exc:
        guard.validate_request(
            model="gemini-3.5-flash-lite",
            mode="live",
            purpose="smoke",
            estimated_cost_usd=0.01,
            at_utc=dec_26,
        )
    assert exc.value.rule == "R4"
    guard.validate_request(
        model="gemini-3.5-flash-lite",
        mode="live",
        purpose="smoke",
        estimated_cost_usd=0.01,
        at_utc=dec_26,
        allow_dominated_fallback=True,
    )

    # R5: Carbon requires >= $3.00 headroom and total cap <= mutantbench_cap_usd
    near_cap_spend = budgets.gemini.mutantbench_cap_usd - 2.50
    ledger.record_completed(
        call_id="c-big",
        run_id="r1",
        task_id="t1",
        model="gemini-4-hydrogen",
        mode="batch",
        purpose="bulk",
        prompt_tokens=1_000_000,
        cached_tokens=200_000,
        candidates_tokens=1_000_000,
        thoughts_tokens=500_000,
        cost_usd=near_cap_spend,
        uncached_cost_usd=near_cap_spend + 0.50,
    )
    with pytest.raises(BudgetGuardError) as exc:
        guard.validate_request(
            model="gemini-4-carbon",
            mode="batch",
            purpose="bulk",
            estimated_cost_usd=2.35,
            at_utc=dec_26,
        )
    assert exc.value.rule == "R5"

    # LOCKED sentinel blocks everything immediately
    lock_file.write_text('{"stage": 1}', encoding="utf-8")
    with pytest.raises(BudgetGuardError) as exc:
        guard.validate_request(
            model="gemini-2.5-flash-lite",
            mode="batch",
            purpose="bulk",
            estimated_cost_usd=0.01,
            at_utc=dec_26,
        )
    assert exc.value.rule == "LOCKED"


def test_ledger_in_flight_reservation_and_jsonl_export(tmp_path: Path) -> None:
    ledger = SQLiteLedger(tmp_path / "ledger.sqlite3")
    ledger.reserve_in_flight(
        call_id="b1",
        run_id="run1",
        task_id="task1",
        model="gemini-2.5-flash-lite",
        mode="batch",
        purpose="bulk",
        estimated_cost_usd=1.50,
    )
    assert ledger.summary().in_flight_usd == pytest.approx(1.50)

    ledger.record_completed(
        call_id="b1",
        run_id="run1",
        task_id="task1",
        model="gemini-2.5-flash-lite",
        mode="batch",
        purpose="bulk",
        prompt_tokens=10_000,
        cached_tokens=6_000,
        candidates_tokens=1_000,
        thoughts_tokens=0,
        cost_usd=0.0005,
        uncached_cost_usd=0.0007,
    )
    s = ledger.summary()
    assert s.in_flight_usd == 0.0
    assert s.spent_usd == pytest.approx(0.0005)
    assert s.cache_hit_ratio == pytest.approx(0.6)

    out = tmp_path / "ledger.jsonl"
    assert ledger.export_jsonl(out) == 1
    assert '"run_date"' in out.read_text(encoding="utf-8")
