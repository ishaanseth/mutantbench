"""Prefix-sorted Batch API JSONL builder, param hygiene, and R3 cancel guard."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mutantbench.config import ModelsConfig
from mutantbench.discover.snapshot import load_snapshot_manifest
from mutantbench.llm.client import validate_model_generation_params
from mutantbench.llm.guard import BatchCostProjection, BudgetGuard
from mutantbench.obfuscate.variants import load_task_variants
from mutantbench.prompts.builder import BuiltPrompt, PromptSpec, build_prompt
from mutantbench.select.static_filters import extract_public_signatures


@dataclass(frozen=True)
class PreparedBatch:
    model: str
    split: str
    jsonl_path: Path
    ordered_task_ids: list[str]
    projection: BatchCostProjection


def sort_prompts_for_implicit_cache(prompts: list[BuiltPrompt]) -> list[BuiltPrompt]:
    """Order batch requests by (package, task_id) so shared package prefixes sit adjacent."""
    return sorted(prompts, key=lambda p: (p.package, p.task_id))


def build_batch_record(
    prompt: BuiltPrompt,
    *,
    model: str,
    max_output_tokens: int,
    thinking_budget: int | None = None,
    thinking_level: str | None = None,
) -> dict[str, Any]:
    eff_budget, eff_level = validate_model_generation_params(
        model,
        thinking_budget=thinking_budget,
        thinking_level=thinking_level,
    )
    gen_cfg: dict[str, Any] = {"maxOutputTokens": max_output_tokens}
    if eff_level is not None:
        gen_cfg["thinkingConfig"] = {"thinkingLevel": eff_level.upper()}
    elif eff_budget is not None:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": eff_budget}
    return {
        "key": f"{prompt.package}::{prompt.task_id}",
        "request": {
            "contents": [{"role": "user", "parts": [{"text": prompt.full_prompt}]}],
            "generationConfig": gen_cfg,
        },
    }


def should_abort_inflight_batch(
    guard: BudgetGuard,
    model: str,
    at_utc: datetime | None = None,
) -> bool:
    """Return True if an unfinished batch job must be cancelled under R3 (3.8-flash Dec 31)."""
    if model == "gemini-3.8-flash":
        return guard.should_cancel_38_flash_batches(at_utc=at_utc)
    return False


def prepare_guarded_batch_jsonl(
    *,
    prompts: list[BuiltPrompt],
    model: str,
    split: str,
    output_path: Path,
    guard: BudgetGuard,
    pilot_p95_output_tokens: int,
    max_output_tokens: int,
    thinking_budget: int | None = None,
    thinking_level: str | None = None,
    at_utc: datetime | None = None,
    allow_repriced: bool = False,
    allow_dominated_fallback: bool = False,
) -> PreparedBatch:
    """Sort prompts for implicit caching, enforce BudgetGuard R1-R5, and emit Batch JSONL."""
    eff_budget, eff_level = validate_model_generation_params(
        model,
        thinking_budget=thinking_budget,
        thinking_level=thinking_level,
    )
    ordered = sort_prompts_for_implicit_cache(prompts)
    mean_in = int(round(sum(p.estimated_tokens for p in ordered) / len(ordered))) if ordered else 0
    projection = guard.estimate_and_check_batch(
        model=model,
        n_requests=len(ordered),
        mean_input_tokens=mean_in,
        pilot_p95_output_tokens=pilot_p95_output_tokens,
        at_utc=at_utc,
        allow_repriced=allow_repriced,
        allow_dominated_fallback=allow_dominated_fallback,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for prompt in ordered:
            rec = build_batch_record(
                prompt,
                model=model,
                max_output_tokens=max_output_tokens,
                thinking_budget=eff_budget,
                thinking_level=eff_level,
            )
            fh.write(json.dumps(rec) + "\n")

    return PreparedBatch(
        model=model,
        split=split,
        jsonl_path=output_path,
        ordered_task_ids=[p.task_id for p in ordered],
        projection=projection,
    )


def generate_batch_for_variants(
    variants_path: Path,
    snapshot_manifest_path: Path,
    output_dir: Path,
    *,
    model: str,
    split: str,
    guard: BudgetGuard,
    models_cfg: ModelsConfig,
    pilot_calibration_path: Path | None = None,
    at_utc: datetime | None = None,
    allow_repriced: bool = False,
    allow_dominated_fallback: bool = False,
) -> PreparedBatch:
    """Build a prefix-ordered, budget-guarded Batch JSONL file for a (model, split) sweep."""
    variants = load_task_variants(variants_path)
    if split.upper() != "ALL":
        variants = [v for v in variants if v.split.upper() == split.upper()]
    snaps = {
        (s.name, s.version): Path(s.extracted_dir)
        for s in load_snapshot_manifest(snapshot_manifest_path)
    }

    spec = models_cfg.panel.get(model)
    max_out = spec.max_output_tokens if spec is not None else 4096
    thinking_budget = spec.thinking_budget if spec is not None else None
    thinking_level = spec.thinking_level if spec is not None else None

    p95_out = (spec.expected_thinking_tokens + 1500) if spec is not None else 2000
    if pilot_calibration_path is not None and pilot_calibration_path.is_file():
        calib_rows = json.loads(pilot_calibration_path.read_text(encoding="utf-8"))
        for row in calib_rows:
            if row.get("model") == model and int(row.get("p95_output_tokens", 0)) > 0:
                p95_out = int(row["p95_output_tokens"])
                break

    prompts: list[BuiltPrompt] = []
    for v in variants:
        pkg_root = snaps.get((v.package, v.version))
        readme = ""
        if pkg_root is not None:
            for fname in ("README.md", "README.rst", "README.txt"):
                p = pkg_root / fname
                if p.is_file():
                    readme = p.read_text(encoding="utf-8")[:6000]
                    break
        import_path = (
            v.module_relpath.replace("\\", "/")
            .removeprefix("src/")
            .removesuffix(".py")
            .replace("/", ".")
        )
        prompts.append(
            build_prompt(
                PromptSpec(
                    package=v.package,
                    task_id=v.variant_id,
                    module_import_path=import_path,
                    function_name=v.function_name,
                    readme_excerpt=readme,
                    public_signatures=extract_public_signatures(v.module_source),
                    module_source=v.module_source,
                )
            )
        )

    out_path = output_dir / f"{model}_{split}_batch.jsonl"
    return prepare_guarded_batch_jsonl(
        prompts=prompts,
        model=model,
        split=split,
        output_path=out_path,
        guard=guard,
        pilot_p95_output_tokens=p95_out,
        max_output_tokens=max_out,
        thinking_budget=thinking_budget,
        thinking_level=thinking_level,
        at_utc=at_utc,
        allow_repriced=allow_repriced,
        allow_dominated_fallback=allow_dominated_fallback,
    )
