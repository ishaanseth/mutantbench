"""Hugging Face dataset JSONL/Parquet release exporter, Dataset Card builder, and Hub publisher."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any


def write_jsonl_snapshot(records: list[dict[str, Any]], output_path: Path) -> int:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")
    return len(records)


def export_dataset_release(
    *,
    variants_path: Path,
    executions_jsonl_path: Path,
    release_dir: Path,
) -> dict[str, str]:
    """Export JSONL (and Parquet if pyarrow is installed) artifacts for Hugging Face Hub."""
    release_dir.mkdir(parents=True, exist_ok=True)
    variants = json.loads(variants_path.read_text(encoding="utf-8"))
    executions = [
        json.loads(ln)
        for ln in executions_jsonl_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]

    v_jsonl = release_dir / "variants.jsonl"
    e_jsonl = release_dir / "executions.jsonl"
    write_jsonl_snapshot(variants, v_jsonl)
    write_jsonl_snapshot(executions, e_jsonl)
    out = {"variants_jsonl": str(v_jsonl), "executions_jsonl": str(e_jsonl)}

    try:
        import pyarrow as pa  # type: ignore[import-untyped]
        import pyarrow.parquet as pq  # type: ignore[import-untyped]

        if variants:
            v_pq = release_dir / "variants.parquet"
            pq.write_table(pa.Table.from_pylist(variants), v_pq)
            out["variants_parquet"] = str(v_pq)
        if executions:
            e_pq = release_dir / "executions.parquet"
            pq.write_table(pa.Table.from_pylist(executions), e_pq)
            out["executions_parquet"] = str(e_pq)
    except ImportError:
        pass

    return out


def build_hf_dataset_card(
    *,
    repo_id: str,
    analysis_report: dict[str, Any],
    n_variants: int = 426,
    n_packages: int = 22,
) -> str:
    """Build a Hugging Face Dataset Card (README.md with YAML metadata & multi-config schema)."""
    lb: list[dict[str, Any]] = list(analysis_report.get("leaderboard", []))
    rstats: dict[str, Any] = dict(analysis_report.get("runtime_stats", {}))
    n_exec = int(rstats.get("total_executions", sum(int(r.get("n_executions", 0)) for r in lb)))
    n_muts = int(rstats.get("total_mutants_graded", 0))

    table_lines = [
        "| Model | `n` | Kill Rate | 95% Clustered CI | Line Cov* | Valid | Batch $/100 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for row in lb:
        m = str(row["model"])
        n = int(row.get("n_executions", 0))
        kr = float(row["kill_rate"]) * 100.0
        lo = float(row["ci_low"]) * 100.0
        hi = float(row["ci_high"]) * 100.0
        lc = float(row["line_coverage"]) * 100.0
        vr = float(row["validity_rate"]) * 100.0
        c100 = float(row["cost_per_100_tasks_usd"])
        table_lines.append(
            f"| `{m}` | {n} | **{kr:.1f}%** | `[{lo:.1f}%, {hi:.1f}%]` | "
            f"{lc:.1f}% | {vr:.1f}% | ${c100:.2f} |"
        )
    table_md = "\n".join(table_lines)

    return f"""---
license: apache-2.0
task_categories:
  - text-generation
language:
  - en
pretty_name: MutantBench
size_categories:
  - 1K<n<10K
tags:
  - code
  - python
  - pytest
  - unit-testing
  - mutation-testing
  - benchmark
  - llm-evaluation
  - contamination
configs:
  - config_name: executions
    default: true
    data_files:
      - split: train
        path: data/executions/train-00000-of-00001.parquet
  - config_name: variants
    data_files:
      - split: train
        path: data/variants/train-00000-of-00001.parquet
---

# MutantBench Dataset (`v1.4.0`)

**MutantBench** is a contamination-controlled benchmark for grading LLM-written Python
unit tests by function-scoped **`libcst` mutation kill rate** inside hardened
`--network=none --read-only` containers.

- **GitHub Repository:** [https://github.com/ishaanseth/mutantbench](https://github.com/ishaanseth/mutantbench)
- **Live Leaderboard:** [https://ishaanseth.github.io/mutantbench/](https://ishaanseth.github.io/mutantbench/)
- **License:** Apache-2.0

## Dataset Summary

- **Packages:** {n_packages} pure-Python PyPI repos (**15** post-`2026-12-01` Split P +
  **7** pre-`2024-01-31` Split C)
- **Task Variants (`variants` config):** {n_variants} variants across Splits `P` (post-cutoff),
  `C` (pre-cutoff control), and `O` (`libcst` obfuscated + docstring-stripped, 1:1 mutant parity)
- **Graded Model Executions (`executions` config):** {n_exec:,} generated pytest suites
  ({n_muts:,} mutant executions graded across 8 operators:
  `AOR`, `ROR`, `LCR`, `CRP`, `NEG`, `RVR`, `SDL`, `OBO`)

## Quickstart (`datasets.load_dataset`)

```python
from datasets import load_dataset

# Default config: per-model suite grading results (kill rate, coverage, validity)
executions = load_dataset("{repo_id}", "executions", split="train")
print(executions[0])

# Task variants config: source code, Split P/C/O labels, target function metadata
variants = load_dataset("{repo_id}", "variants", split="train")
print(variants[0]["variant_id"], variants[0]["split"])
```

## Leaderboard Summary (`v1.4.0`, Batch API — 9 Models / 15 Thinking Configs)

{table_md}

*Notes: Main-table Line Coverage and Kill Rate are unconditional means across all
evaluated suites (scoring invalid/flaky suites as `0.0%`). `gemini-4-carbon` was
evaluated on a package-stratified `n=50` Split P spot-check subset; `gemini-4-neon`,
`gemini-3.7-flash`, `gemini-3.6-flash`, and `gemini-3.5-flash-lite` on a
package-stratified `n=150` Split P subset; `gemini-helium`, `gemini-4-hydrogen`,
`gemini-3.8-flash`, and `gemini-3.1-flash-lite` (`k=3`) across all `426` (`P + C + O`)
variants; and the six `@medium` / `@high` thinking-effort configurations across the
uniform `n=90` matched Split P cohort. All 95% CIs use package-clustered bootstrap
resampling (2,000 replicates).*

## Schema

### `executions` Config
- `run_date` (`string`): UTC grading date (`YYYY-MM-DD`)
- `execution_id`, `generation_id`, `variant_id`, `task_id` (`string`): Join keys to `variants`
- `model` (`string`): Gemini model ID
- `valid` (`bool`) & `validity_failure` (`string | null`): 3x-flakiness + static safety gate result
- `line_coverage`, `branch_coverage` (`float64`): Function-scoped coverage (`0.0` if invalid)
- `raw_kill_rate`, `killable_kill_rate` (`float64`): Mutation kill rate (`0.0` if invalid)
- `sandbox_startup_ms` (`int64`): Total container grading latency in milliseconds

### `variants` Config
- `variant_id`, `task_id`, `package`, `version` (`string`): Pinned PyPI package & function IDs
- `split` (`string`): `"P"` (post-`2026-12-01`), `"C"` (pre-`2024-01-31`), or `"O"` (obfuscated)
- `obfuscated` (`bool`): Whether `libcst` identifier renaming & docstring stripping were applied
- `module_relpath`, `function_name`, `original_function_name` (`string`),
  `start_line`, `end_line` (`int64`)
- `module_source` (`string`): Full Python module source shown to the model
- `mutants_sampled` (`int64`): Number of stratified `libcst` mutants evaluated for this variant

## Citation

```bibtex
@misc{{seth2026mutantbench,
  title={{MutantBench: Contamination-Controlled Mutation Testing Benchmark for LLM Unit Tests}},
  author={{Ishaan Seth}},
  year={{2026}},
  url={{https://github.com/ishaanseth/mutantbench}}
}}
```
"""


def publish_dataset_to_hf_hub(
    *,
    repo_id: str,
    release_dir: Path,
    analysis_report_path: Path,
    site_leaderboard_path: Path,
    hf_token: str,
    commit_message: str = "Publish MutantBench dataset release",
) -> str:
    """Create/update a public Hugging Face dataset repo with Parquet splits and Dataset Card."""
    from huggingface_hub import HfApi  # type: ignore[import-untyped]

    exec_pq = release_dir / "executions.parquet"
    var_pq = release_dir / "variants.parquet"
    if not exec_pq.is_file() or not var_pq.is_file():
        raise FileNotFoundError(
            f"Missing Parquet files in {release_dir}. Run `mb export` with pyarrow installed first."
        )

    analysis_report: dict[str, Any] = json.loads(analysis_report_path.read_text(encoding="utf-8"))
    variants_jsonl = release_dir / "variants.jsonl"
    n_variants = (
        sum(1 for ln in variants_jsonl.read_text(encoding="utf-8").splitlines() if ln.strip())
        if variants_jsonl.is_file()
        else 426
    )

    card_md = build_hf_dataset_card(
        repo_id=repo_id,
        analysis_report=analysis_report,
        n_variants=n_variants,
    )

    api = HfApi(token=hf_token)
    api.create_repo(repo_id=repo_id, repo_type="dataset", private=False, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mb-hf-upload-") as tmp:
        stage = Path(tmp)
        (stage / "data" / "executions").mkdir(parents=True)
        (stage / "data" / "variants").mkdir(parents=True)
        shutil.copy2(exec_pq, stage / "data" / "executions" / "train-00000-of-00001.parquet")
        shutil.copy2(var_pq, stage / "data" / "variants" / "train-00000-of-00001.parquet")
        shutil.copy2(analysis_report_path, stage / "analysis_report.json")
        exhaustive_report_path = analysis_report_path.parent / "exhaustive_report.json"
        if exhaustive_report_path.is_file():
            shutil.copy2(exhaustive_report_path, stage / "exhaustive_report.json")
        if site_leaderboard_path.is_file():
            shutil.copy2(site_leaderboard_path, stage / "leaderboard.json")
        (stage / "README.md").write_text(card_md, encoding="utf-8")

        api.upload_folder(
            repo_id=repo_id,
            repo_type="dataset",
            folder_path=str(stage),
            commit_message=commit_message,
        )

    return f"https://huggingface.co/datasets/{repo_id}"
