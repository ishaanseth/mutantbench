"""Hard budget, deadline, and routing policy guardrails (Rules R1-R7)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mutantbench.config import BudgetsConfig, PricingConfig, parse_utc
from mutantbench.llm.ledger import CallPurpose, SQLiteLedger
from mutantbench.llm.pricing import (
    CallMode,
    compute_cost_usd,
    resolve_effective_rates,
    resolve_model_spec,
)


class BudgetGuardError(RuntimeError):
    """Raised whenever a Gemini call or batch violates COST_GUARDRAILS.md rules."""

    def __init__(self, rule: str, message: str) -> None:
        self.rule = rule
        super().__init__(f"[{rule}] {message}")


@dataclass(frozen=True)
class BatchCostProjection:
    model: str
    n_requests: int
    mean_input_tokens: int
    effective_output_tokens_per_req: int
    projected_usd: float
    current_spent_usd: float
    current_in_flight_usd: float
    remaining_after_usd: float


def check_lock_sentinel(lock_path: Path | None) -> None:
    """Abort execution if a kill-switch LOCKED sentinel exists locally."""
    if lock_path is not None and lock_path.exists():
        raise BudgetGuardError(
            "LOCKED",
            f"Kill-switch sentinel detected at {lock_path}; refusing to launch new workloads.",
        )


class BudgetGuard:
    """Enforces R1-R7 routing, repricing deadlines, pilot caps, and hard spend limits."""

    def __init__(
        self,
        pricing_cfg: PricingConfig,
        budgets_cfg: BudgetsConfig,
        ledger: SQLiteLedger,
        lock_path: Path | None = None,
    ) -> None:
        self.pricing_cfg = pricing_cfg
        self.budgets_cfg = budgets_cfg
        self.ledger = ledger
        self.lock_path = lock_path

    def should_cancel_38_flash_batches(self, at_utc: datetime | None = None) -> bool:
        """Return True at or after the R3 cancel deadline (2026-12-31 18:00 UTC)."""
        ts = parse_utc(at_utc) if at_utc is not None else datetime.now(UTC)
        spec = resolve_model_spec(self.pricing_cfg, "gemini-3.8-flash")
        if spec.batch_cancel_deadline_utc is None:
            return False
        return ts >= parse_utc(spec.batch_cancel_deadline_utc)

    def validate_request(
        self,
        *,
        model: str,
        mode: CallMode,
        purpose: CallPurpose,
        estimated_cost_usd: float,
        n_tasks: int = 1,
        at_utc: datetime | None = None,
        allow_repriced: bool = False,
        allow_dominated_fallback: bool = False,
    ) -> None:
        """Validate a single or batch Gemini call against Rules R1-R5 and lock sentinel."""
        check_lock_sentinel(self.lock_path)
        ts = parse_utc(at_utc) if at_utc is not None else datetime.now(UTC)
        spec = resolve_model_spec(self.pricing_cfg, model)
        rates = resolve_effective_rates(self.pricing_cfg, model, mode, at_utc=ts)
        summary = self.ledger.summary()
        g_cfg = self.budgets_cfg.gemini

        # R4: Block dominated 3.5-flash-lite unless explicitly permitted as smoke-test fallback.
        if spec.dominated_fallback_only and not allow_dominated_fallback:
            raise BudgetGuardError(
                "R4",
                f"{model} is blocked by default as dominated; use gemini-2.5-flash-lite or "
                "gemini-3.1-flash-lite unless fallback is triggered.",
            )

        # R1: Bulk generation must use Batch API. Live allowed only for pilot/dev/smoke/action.
        if mode == "live":
            if purpose == "bulk":
                raise BudgetGuardError("R1", "Bulk generation must use Batch API (mode='batch').")
            if purpose == "pilot":
                if ts >= parse_utc(g_cfg.pilot_live_cutoff_utc):
                    raise BudgetGuardError(
                        "R1",
                        f"Live pilot calls are disallowed after "
                        f"{parse_utc(g_cfg.pilot_live_cutoff_utc).isoformat()}.",
                    )
                existing_pilot = self.ledger.pilot_count(model)
                if existing_pilot + n_tasks > g_cfg.pilot_max_tasks_per_model:
                    raise BudgetGuardError(
                        "R1",
                        f"Pilot cap exceeded for {model}: {existing_pilot} + {n_tasks} > "
                        f"{g_cfg.pilot_max_tasks_per_model}.",
                    )
            if purpose in ("dev", "smoke"):
                if spec.family != "flash-lite":
                    raise BudgetGuardError(
                        "R1",
                        f"Live {purpose} calls are restricted to Flash-Lite models, got {model}.",
                    )
                if summary.dev_live_spent_usd + estimated_cost_usd > g_cfg.dev_live_cap_usd:
                    raise BudgetGuardError(
                        "R1",
                        f"Dev/smoke live spend cap (${g_cfg.dev_live_cap_usd:.2f}) would be "
                        f"exceeded: ${summary.dev_live_spent_usd:.4f} + ${estimated_cost_usd:.4f}.",
                    )

        # R2: No live Gemini 4 calls at or after 2027-01-12 UTC.
        if mode == "live" and spec.live_cutoff_utc is not None:
            if ts >= parse_utc(spec.live_cutoff_utc):
                raise BudgetGuardError(
                    "R2",
                    f"Live calls to {model} are blocked from "
                    f"{parse_utc(spec.live_cutoff_utc).isoformat()} (Batch API only).",
                )

        # R3: gemini-3.8-flash batch submit deadline & post-Jan-1 repricing rejection.
        if rates.requires_allow_repriced and not allow_repriced:
            raise BudgetGuardError(
                "R3",
                f"{model} has repriced as of {ts.isoformat()}; pass --allow-repriced to override.",
            )
        if (
            mode == "batch"
            and spec.batch_submit_deadline_utc is not None
            and ts >= parse_utc(spec.batch_submit_deadline_utc)
            and not allow_repriced
        ):
            raise BudgetGuardError(
                "R3",
                f"{model} batch submission deadline "
                f"({parse_utc(spec.batch_submit_deadline_utc).isoformat()}) has passed.",
            )

        # R5: Hard MutantBench spend cap & optional Carbon headroom check.
        # GitHub Action calls run on the end-user's own key and do not draw from our $30 cap.
        if purpose != "action":
            committed = summary.spent_usd + summary.in_flight_usd
            headroom_before = g_cfg.mutantbench_cap_usd - committed
            if spec.min_headroom_usd is not None and headroom_before < spec.min_headroom_usd:
                raise BudgetGuardError(
                    "R5",
                    f"{model} requires >= ${spec.min_headroom_usd:.2f} headroom before launch; "
                    f"current headroom is ${headroom_before:.2f}.",
                )
            if committed + estimated_cost_usd > g_cfg.mutantbench_cap_usd:
                raise BudgetGuardError(
                    "R5",
                    f"Projected spend ${committed + estimated_cost_usd:.4f} exceeds MutantBench "
                    f"hard cap ${g_cfg.mutantbench_cap_usd:.2f} "
                    f"(spent=${summary.spent_usd:.4f}, in_flight=${summary.in_flight_usd:.4f}, "
                    f"projected=${estimated_cost_usd:.4f}).",
                )

    def estimate_and_check_batch(
        self,
        *,
        model: str,
        n_requests: int,
        mean_input_tokens: int,
        pilot_p95_output_tokens: int,
        at_utc: datetime | None = None,
        allow_repriced: bool = False,
        allow_dominated_fallback: bool = False,
    ) -> BatchCostProjection:
        """Compute conservative R5 batch projection (0% cache hits, 1.2x p95 output) and check."""
        safety = self.budgets_cfg.gemini.pilot_output_safety_factor
        effective_out = int(round(pilot_p95_output_tokens * safety))
        per_req_cost = compute_cost_usd(
            self.pricing_cfg,
            model=model,
            mode="batch",
            prompt_tokens=mean_input_tokens,
            candidates_tokens=effective_out,
            thoughts_tokens=0,
            cached_tokens=0,
            at_utc=at_utc,
            assume_zero_cache=True,
        )
        projected = round(per_req_cost * n_requests, 6)
        self.validate_request(
            model=model,
            mode="batch",
            purpose="bulk",
            estimated_cost_usd=projected,
            n_tasks=n_requests,
            at_utc=at_utc,
            allow_repriced=allow_repriced,
            allow_dominated_fallback=allow_dominated_fallback,
        )
        summary = self.ledger.summary()
        remaining = round(
            self.budgets_cfg.gemini.mutantbench_cap_usd
            - (summary.spent_usd + summary.in_flight_usd + projected),
            6,
        )
        return BatchCostProjection(
            model=model,
            n_requests=n_requests,
            mean_input_tokens=mean_input_tokens,
            effective_output_tokens_per_req=effective_out,
            projected_usd=projected,
            current_spent_usd=summary.spent_usd,
            current_in_flight_usd=summary.in_flight_usd,
            remaining_after_usd=remaining,
        )
