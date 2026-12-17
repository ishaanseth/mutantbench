"""Day 6 pilot runner: calibrates p95 output/thinking tokens, cache hit ratio, and parser."""

from __future__ import annotations

import ast
import json
import math
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from mutantbench.config import BudgetsConfig, ModelsConfig, PricingConfig
from mutantbench.discover.snapshot import load_snapshot_manifest
from mutantbench.llm.client import GeminiClient, OfflineStubClient
from mutantbench.llm.guard import BudgetGuard, check_lock_sentinel
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.obfuscate.variants import TaskVariant, load_task_variants
from mutantbench.prompts.builder import PromptSpec, build_prompt, extract_python_code
from mutantbench.select.static_filters import extract_public_signatures


@dataclass(frozen=True)
class ModelPilotCalibration:
    model: str
    tasks_run: int
    parse_success_rate: float
    p50_output_tokens: int
    p95_output_tokens: int
    p95_thoughts_tokens: int
    cache_hit_ratio: float
    total_cost_usd: float


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(pct * len(ordered)) - 1))
    return ordered[idx]


def _can_parse_python(code: str) -> bool:
    try:
        ast.parse(code)
        return True
    except SyntaxError:
        return False


def _build_variant_prompt(variant: TaskVariant, pkg_root: Path | None) -> str:
    readme_text = ""
    if pkg_root is not None:
        for candidate in ("README.md", "README.rst", "README.txt"):
            p = pkg_root / candidate
            if p.is_file():
                readme_text = p.read_text(encoding="utf-8")[:6000]
                break
    import_path = (
        variant.module_relpath.replace("\\", "/")
        .removeprefix("src/")
        .removesuffix(".py")
        .replace("/", ".")
    )
    built = build_prompt(
        PromptSpec(
            package=variant.package,
            task_id=variant.variant_id,
            module_import_path=import_path,
            function_name=variant.function_name,
            readme_excerpt=readme_text,
            public_signatures=extract_public_signatures(variant.module_source),
            module_source=variant.module_source,
        )
    )
    return built.full_prompt


def run_pilot(
    variants_path: Path,
    snapshot_manifest_path: Path,
    output_dir: Path,
    *,
    models: list[str],
    live: bool,
    ledger: SQLiteLedger,
    pricing_cfg: PricingConfig,
    models_cfg: ModelsConfig,
    budgets_cfg: BudgetsConfig,
    guard: BudgetGuard,
    max_tasks_per_model: int = 20,
    run_id: str = "pilot_v1",
    at_utc: datetime | None = None,
) -> list[ModelPilotCalibration]:
    """Run guarded pilot (<= 20 tasks/model) ordered by (package, variant_id) for cache reuse."""
    check_lock_sentinel(guard.lock_path)
    cap = budgets_cfg.gemini.pilot_max_tasks_per_model
    if max_tasks_per_model > cap:
        raise ValueError(f"max_tasks_per_model ({max_tasks_per_model}) exceeds R1 cap ({cap})")

    all_variants = load_task_variants(variants_path)
    ordered = sorted(all_variants, key=lambda v: (v.package, v.variant_id))[:max_tasks_per_model]
    snaps = {
        (s.name, s.version): Path(s.extracted_dir)
        for s in load_snapshot_manifest(snapshot_manifest_path)
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    generations_path = output_dir / "generations.jsonl"
    calibrations: list[ModelPilotCalibration] = []

    live_client = (
        GeminiClient(
            pricing_cfg=pricing_cfg,
            models_cfg=models_cfg,
            budgets_cfg=budgets_cfg,
            ledger=ledger,
            guard=guard,
        )
        if live
        else None
    )

    with generations_path.open("w", encoding="utf-8") as gfh:
        for requested_model in models:
            active_model = requested_model
            allow_dominated = False
            if live and live_client is not None and requested_model == "gemini-2.5-flash-lite":
                active_model, _ = live_client.resolve_flash_lite_model(
                    run_id=f"{run_id}-smoke", at_utc=at_utc
                )
                allow_dominated = active_model == "gemini-3.5-flash-lite"

            stub = (
                OfflineStubClient(pricing_cfg=pricing_cfg, ledger=ledger, model=active_model)
                if not live
                else None
            )

            out_tokens_list: list[int] = []
            thoughts_list: list[int] = []
            prompt_sum = 0
            cached_sum = 0
            parsed_ok = 0
            cost_sum = 0.0

            for variant in ordered:
                pkg_root = snaps.get((variant.package, variant.version))
                prompt_text = _build_variant_prompt(variant, pkg_root)
                if live and live_client is not None:
                    resp = live_client.generate_live(
                        model=active_model,
                        prompt=prompt_text,
                        run_id=run_id,
                        task_id=variant.variant_id,
                        purpose="pilot",
                        at_utc=at_utc,
                        allow_dominated_fallback=allow_dominated,
                    )
                else:
                    assert stub is not None
                    resp = stub.generate_for_toy_pkg(
                        profile="strong",
                        run_id=run_id,
                        task_id=variant.variant_id,
                        prompt_tokens=max(len(prompt_text) // 4, 100),
                    )

                code = extract_python_code(resp.text)
                if _can_parse_python(code):
                    parsed_ok += 1

                total_out = resp.candidates_tokens + resp.thoughts_tokens
                out_tokens_list.append(total_out)
                thoughts_list.append(resp.thoughts_tokens)
                prompt_sum += resp.prompt_tokens
                cached_sum += resp.cached_tokens
                cost_sum += resp.cost_usd

                gfh.write(
                    json.dumps(
                        {
                            "run_date": (at_utc or datetime.now(UTC)).date().isoformat(),
                            "generation_id": resp.call_id,
                            "task_id": variant.task_id,
                            "variant_id": variant.variant_id,
                            "model": active_model,
                            "sample_idx": 0,
                            "mode": "live",
                            "cost_usd": resp.cost_usd,
                            "test_code": code,
                        }
                    )
                    + "\n"
                )

            n = len(ordered)
            calibrations.append(
                ModelPilotCalibration(
                    model=active_model,
                    tasks_run=n,
                    parse_success_rate=round(parsed_ok / n, 4) if n > 0 else 0.0,
                    p50_output_tokens=_percentile(out_tokens_list, 0.50),
                    p95_output_tokens=_percentile(out_tokens_list, 0.95),
                    p95_thoughts_tokens=_percentile(thoughts_list, 0.95),
                    cache_hit_ratio=round(cached_sum / prompt_sum, 4) if prompt_sum > 0 else 0.0,
                    total_cost_usd=round(cost_sum, 6),
                )
            )

    calib_path = output_dir / "pilot_calibration.json"
    calib_path.write_text(
        json.dumps([asdict(c) for c in calibrations], indent=2) + "\n", encoding="utf-8"
    )
    return calibrations
