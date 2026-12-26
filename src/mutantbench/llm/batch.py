"""Prefix-sorted Batch API JSONL builder, submission/polling, param hygiene, and R3 cancel guard."""

from __future__ import annotations

import json
import os
import random
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mutantbench.config import ModelsConfig, PricingConfig, base_model_id
from mutantbench.discover.snapshot import load_snapshot_manifest
from mutantbench.llm.client import validate_model_generation_params
from mutantbench.llm.guard import BatchCostProjection, BudgetGuard, check_lock_sentinel
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.llm.pricing import compute_cost_usd
from mutantbench.obfuscate.variants import TaskVariant, load_task_variants
from mutantbench.prompts.builder import (
    BuiltPrompt,
    PromptSpec,
    build_prompt,
    extract_python_code,
)
from mutantbench.select.static_filters import extract_public_signatures

_TERMINAL_STATES = {
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
    "JOB_STATE_PARTIALLY_SUCCEEDED",
}


@dataclass(frozen=True)
class PreparedBatch:
    model: str
    split: str
    jsonl_path: Path
    ordered_task_ids: list[str]
    projection: BatchCostProjection


@dataclass(frozen=True)
class SubmittedBatchJob:
    job_name: str
    call_id: str
    model: str
    split: str
    input_file_name: str
    jsonl_path: str
    n_requests: int
    projected_usd: float
    submitted_at_utc: str


@dataclass(frozen=True)
class CollectedBatchResult:
    job_name: str
    model: str
    state: str
    responses_written: int
    errors_count: int
    total_cost_usd: float
    cache_hit_ratio: float
    generations_jsonl: Path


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
    sample_idx: int | None = None,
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
    key = (
        f"{prompt.package}::{prompt.task_id}::s{sample_idx}"
        if sample_idx is not None
        else f"{prompt.package}::{prompt.task_id}"
    )
    return {
        "key": key,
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


def _stratified_package_sample(
    variants: list[TaskVariant],
    limit: int,
    *,
    seed: int = 42,
) -> list[TaskVariant]:
    """Deterministically sample up to ``limit`` variants round-robin across packages."""
    if len(variants) <= limit:
        return sorted(variants, key=lambda v: (v.package, v.variant_id))
    rng = random.Random(seed)
    by_pkg: dict[str, list[TaskVariant]] = defaultdict(list)
    for v in variants:
        by_pkg[v.package].append(v)
    pkgs = sorted(by_pkg)
    for p in pkgs:
        by_pkg[p].sort(key=lambda item: item.variant_id)
        rng.shuffle(by_pkg[p])

    picked: list[TaskVariant] = []
    while len(picked) < limit:
        progressed = False
        for p in pkgs:
            if by_pkg[p] and len(picked) < limit:
                picked.append(by_pkg[p].pop(0))
                progressed = True
        if not progressed:
            break
    return sorted(picked, key=lambda v: (v.package, v.variant_id))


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
    samples_k: int = 1,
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
    k = max(1, samples_k)
    n_requests = len(ordered) * k
    mean_in = int(round(sum(p.estimated_tokens for p in ordered) / len(ordered))) if ordered else 0
    projection = guard.estimate_and_check_batch(
        model=model,
        n_requests=n_requests,
        mean_input_tokens=mean_in,
        pilot_p95_output_tokens=pilot_p95_output_tokens,
        at_utc=at_utc,
        allow_repriced=allow_repriced,
        allow_dominated_fallback=allow_dominated_fallback,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for prompt in ordered:
            for s_idx in range(k):
                rec = build_batch_record(
                    prompt,
                    model=model,
                    max_output_tokens=max_output_tokens,
                    thinking_budget=eff_budget,
                    thinking_level=eff_level,
                    sample_idx=s_idx if k > 1 else None,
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
    samples_k: int | None = None,
    max_variants: int | None = None,
    at_utc: datetime | None = None,
    allow_repriced: bool = False,
    allow_dominated_fallback: bool = False,
) -> PreparedBatch:
    """Build a prefix-ordered, budget-guarded Batch JSONL file for a (model, split) sweep."""
    variants = load_task_variants(variants_path)
    spec = models_cfg.panel.get(model)
    split_upper = split.upper()

    if split_upper == "PANEL" and spec is not None:
        cfg_splits = set(spec.splits)
        if "P_stratified" in cfg_splits or "P_spotcheck" in cfg_splits:
            pool = [v for v in variants if v.split.upper() == "P" and not v.obfuscated]
            limit = max_variants if max_variants is not None else spec.variants
            variants = _stratified_package_sample(pool, limit)
        else:
            allowed = {s.upper() for s in cfg_splits}
            variants = [v for v in variants if v.split.upper() in allowed]
            if max_variants is not None:
                variants = _stratified_package_sample(variants, max_variants)
    elif split_upper != "ALL":
        variants = [v for v in variants if v.split.upper() == split_upper]
        if max_variants is not None:
            variants = _stratified_package_sample(variants, max_variants)
    elif max_variants is not None:
        variants = _stratified_package_sample(variants, max_variants)

    snaps = {
        (s.name, s.version): Path(s.extracted_dir)
        for s in load_snapshot_manifest(snapshot_manifest_path)
    }

    max_out = spec.max_output_tokens if spec is not None else 4096
    thinking_budget = spec.thinking_budget if spec is not None else None
    thinking_level = spec.thinking_level if spec is not None else None
    eff_samples_k = (
        samples_k
        if samples_k is not None
        else (spec.samples_k if (spec is not None and split_upper == "PANEL") else 1)
    )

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
        samples_k=eff_samples_k,
        at_utc=at_utc,
        allow_repriced=allow_repriced,
        allow_dominated_fallback=allow_dominated_fallback,
    )


def _make_genai_client(api_key: str | None = None) -> Any:
    from google import genai

    key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise RuntimeError(
            "GEMINI_API_KEY (or GOOGLE_API_KEY) is not set. Export your credited AI Studio key."
        )
    return genai.Client(api_key=key)


def _state_name(state_obj: Any) -> str:
    val = getattr(state_obj, "value", state_obj)
    return str(val or "JOB_STATE_UNSPECIFIED")


def submit_batch_jsonl(
    *,
    jsonl_path: Path,
    model: str,
    split: str,
    projected_usd: float,
    guard: BudgetGuard,
    ledger: SQLiteLedger,
    jobs_manifest_path: Path,
    run_id: str = "batch_v1",
    genai_client: Any | None = None,
    at_utc: datetime | None = None,
    allow_repriced: bool = False,
    allow_dominated_fallback: bool = False,
) -> SubmittedBatchJob:
    """Upload a prefix-sorted JSONL file to Gemini Files API and submit a guarded Batch job."""
    ts = at_utc or datetime.now(UTC)
    check_lock_sentinel(guard.lock_path)
    lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    n_requests = len(lines)
    if n_requests == 0:
        raise ValueError(f"Batch JSONL is empty: {jsonl_path}")

    guard.validate_request(
        model=model,
        mode="batch",
        purpose="bulk",
        estimated_cost_usd=projected_usd,
        n_tasks=n_requests,
        at_utc=ts,
        allow_repriced=allow_repriced,
        allow_dominated_fallback=allow_dominated_fallback,
    )

    call_id = f"batch-{uuid.uuid4().hex[:12]}"
    ledger.reserve_in_flight(
        call_id=call_id,
        run_id=run_id,
        task_id=f"batch:{model}:{split}",
        model=model,
        mode="batch",
        purpose="bulk",
        estimated_cost_usd=projected_usd,
        created_at_utc=ts,
    )

    client = genai_client or _make_genai_client()
    try:
        uploaded = client.files.upload(
            file=str(jsonl_path),
            config={"mime_type": "jsonl", "display_name": jsonl_path.name},
        )
        uploaded_name = str(uploaded.name)
        display_name = f"mb-{model}-{split}-{ts.strftime('%Y%m%d%H%M')}"
        job = client.batches.create(
            model=base_model_id(model),
            src=uploaded_name,
            config={"display_name": display_name},
        )
    except Exception:
        ledger.mark_cancelled(call_id)
        raise

    record = SubmittedBatchJob(
        job_name=str(job.name),
        call_id=call_id,
        model=model,
        split=split,
        input_file_name=uploaded_name,
        jsonl_path=str(jsonl_path),
        n_requests=n_requests,
        projected_usd=round(projected_usd, 6),
        submitted_at_utc=ts.isoformat(),
    )

    jobs_manifest_path.parent.mkdir(parents=True, exist_ok=True)
    existing: list[dict[str, Any]] = []
    if jobs_manifest_path.is_file():
        existing = json.loads(jobs_manifest_path.read_text(encoding="utf-8"))
    existing.append(asdict(record))
    jobs_manifest_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return record


def _parse_batch_key(key: str) -> tuple[str, str, int]:
    """Parse ``pkg::task_id::orig[::sN]`` -> (task_id, variant_id, sample_idx)."""
    parts = key.split("::")
    sample_idx = 0
    if len(parts) >= 2 and parts[-1].startswith("s") and parts[-1][1:].isdigit():
        sample_idx = int(parts[-1][1:])
        parts = parts[:-1]
    variant_id = "::".join(parts[1:]) if len(parts) >= 2 else key
    task_id = (
        variant_id.rsplit("::", 1)[0] if variant_id.endswith(("::orig", "::obf")) else variant_id
    )
    return task_id, variant_id, sample_idx


def _extract_response_text(resp_obj: dict[str, Any]) -> str:
    candidates = resp_obj.get("candidates") or []
    if not candidates:
        return ""
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    texts = [str(p.get("text", "")) for p in parts if isinstance(p, dict) and not p.get("thought")]
    if not texts:
        texts = [str(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("text")]
    return "\n".join(t for t in texts if t)


def collect_batch_job(
    *,
    job_name: str,
    model: str,
    reservation_call_id: str | None,
    output_generations_jsonl: Path,
    pricing_cfg: PricingConfig,
    guard: BudgetGuard,
    ledger: SQLiteLedger,
    run_id: str = "batch_v1",
    wait: bool = False,
    poll_interval_seconds: float = 30.0,
    genai_client: Any | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    at_utc_fn: Callable[[], datetime] | None = None,
) -> CollectedBatchResult:
    """Poll a Gemini Batch job (enforcing R3 Dec 31 cancel guard) and ingest generations.jsonl."""
    client = genai_client or _make_genai_client()
    now_fn = at_utc_fn or (lambda: datetime.now(UTC))

    while True:
        ts = now_fn()
        job = client.batches.get(name=job_name)
        state = _state_name(getattr(job, "state", None))
        if state in _TERMINAL_STATES:
            break
        if should_abort_inflight_batch(guard, model, at_utc=ts):
            client.batches.cancel(name=job_name)
            if reservation_call_id:
                ledger.mark_cancelled(reservation_call_id)
            raise RuntimeError(
                f"Cancelled in-flight {model} batch {job_name} under R3 repricing deadline guard."
            )
        if not wait:
            return CollectedBatchResult(
                job_name=job_name,
                model=model,
                state=state,
                responses_written=0,
                errors_count=0,
                total_cost_usd=0.0,
                cache_hit_ratio=0.0,
                generations_jsonl=output_generations_jsonl,
            )
        sleep_fn(poll_interval_seconds)

    if reservation_call_id:
        ledger.mark_cancelled(reservation_call_id)

    if state not in ("JOB_STATE_SUCCEEDED", "JOB_STATE_PARTIALLY_SUCCEEDED"):
        raise RuntimeError(f"Batch job {job_name} finished with non-success state: {state}")

    dest = getattr(job, "dest", None)
    result_file = getattr(dest, "file_name", None)
    if not result_file:
        raise RuntimeError(f"Batch job {job_name} succeeded but dest.file_name is missing.")

    raw_bytes = client.files.download(file=str(result_file))
    raw_text = (
        raw_bytes.decode("utf-8") if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes)
    )

    output_generations_jsonl.parent.mkdir(parents=True, exist_ok=True)
    ts_done = now_fn()
    run_date = ts_done.date().isoformat()
    written = 0
    errors = 0
    total_cost = 0.0
    prompt_sum = 0
    cached_sum = 0

    with output_generations_jsonl.open("a", encoding="utf-8") as gfh:
        for idx, ln in enumerate(raw_text.splitlines()):
            if not ln.strip():
                continue
            item = json.loads(ln)
            key = str(item.get("key", f"item-{idx}"))
            resp_obj = item.get("response")
            if not isinstance(resp_obj, dict) or item.get("error"):
                errors += 1
                continue

            task_id, variant_id, sample_idx = _parse_batch_key(key)
            usage = resp_obj.get("usageMetadata") or {}
            prompt_tokens = int(usage.get("promptTokenCount") or 0)
            cached_tokens = int(usage.get("cachedContentTokenCount") or 0)
            candidates_tokens = int(usage.get("candidatesTokenCount") or 0)
            thoughts_tokens = int(usage.get("thoughtsTokenCount") or 0)

            cost_usd = compute_cost_usd(
                pricing_cfg,
                model=model,
                mode="batch",
                prompt_tokens=prompt_tokens,
                candidates_tokens=candidates_tokens,
                thoughts_tokens=thoughts_tokens,
                cached_tokens=cached_tokens,
                at_utc=ts_done,
                assume_zero_cache=False,
            )
            uncached_cost = compute_cost_usd(
                pricing_cfg,
                model=model,
                mode="batch",
                prompt_tokens=prompt_tokens,
                candidates_tokens=candidates_tokens,
                thoughts_tokens=thoughts_tokens,
                cached_tokens=0,
                at_utc=ts_done,
                assume_zero_cache=True,
            )
            gen_id = f"batch-{uuid.uuid4().hex[:12]}"
            ledger.record_completed(
                call_id=gen_id,
                run_id=run_id,
                task_id=variant_id,
                model=model,
                mode="batch",
                purpose="bulk",
                prompt_tokens=prompt_tokens,
                cached_tokens=cached_tokens,
                candidates_tokens=candidates_tokens,
                thoughts_tokens=thoughts_tokens,
                cost_usd=cost_usd,
                uncached_cost_usd=uncached_cost,
                created_at_utc=ts_done,
            )

            code = extract_python_code(_extract_response_text(resp_obj))
            gfh.write(
                json.dumps(
                    {
                        "run_date": run_date,
                        "generation_id": gen_id,
                        "task_id": task_id,
                        "variant_id": variant_id,
                        "model": model,
                        "sample_idx": sample_idx,
                        "mode": "batch",
                        "cost_usd": cost_usd,
                        "test_code": code,
                    }
                )
                + "\n"
            )
            written += 1
            total_cost += cost_usd
            prompt_sum += prompt_tokens
            cached_sum += cached_tokens

    return CollectedBatchResult(
        job_name=job_name,
        model=model,
        state=state,
        responses_written=written,
        errors_count=errors,
        total_cost_usd=round(total_cost, 6),
        cache_hit_ratio=round(cached_sum / prompt_sum, 4) if prompt_sum > 0 else 0.0,
        generations_jsonl=output_generations_jsonl,
    )
