# MutantBench

Contamination-controlled benchmark and cloud evaluation harness for grading LLM-written Python unit tests by function-scoped **mutation kill rate** inside hardened, network-isolated containers.

- **Live Leaderboard:** [https://ishaanseth.github.io/mutantbench/](https://ishaanseth.github.io/mutantbench/)
- **Hugging Face Dataset:** [https://huggingface.co/datasets/ishaanseth/mutantbench](https://huggingface.co/datasets/ishaanseth/mutantbench)
- **Architecture:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Cost & Quota Guardrails:** [COST_GUARDRAILS.md](COST_GUARDRAILS.md)
- **Static Leaderboard Data:** [site/leaderboard.json](site/leaderboard.json)
- **Repository:** `ishaanseth/mutantbench` (`Apache-2.0`)

---

## Why MutantBench?

Line coverage is easy to game: a test suite can execute 95% of lines with weak assertions while missing real edge-case and boundary bugs. MutantBench evaluates generated pytest suites against deterministic, function-scoped `libcst` mutants across 8 mutation operators (`AOR`, `ROR`, `LCR`, `CRP`, `NEG`, `RVR`, `SDL`, `OBO`) inside `--network=none --read-only` sandboxes, and separates semantic reasoning from training-data memorization via three controlled splits:

- **Split P (Post-Cutoff):** Pure-Python PyPI packages first released **after `2026-12-01`** (discovered via dry-run guarded BigQuery public PyPI metadata, verified SHA-256 sdists, pinned Linux `x86_64` `uv` environments).
- **Split C (Pre-Cutoff Control):** Established pure-Python packages pinned to releases **`<= 2024-01-31`**.
- **Split O (Obfuscated):** `libcst` identifier-renamed (`fn_0`, `arg_k`, `loc_k`) and docstring/comment-stripped variants with strict 1:1 mutant parity against original tasks for package-clustered **difference-in-differences (DiD)** contamination measurement.

---

## Verified Benchmark Results (`v1.2.0`, Dec 2026)

### Dataset & Execution Footprint
- **Corpus:** **22 distinct Python packages** (**15** post-`2026-12-01` Split P + **7** pre-`2024-01-31` Split C), **281** high-signal pure functions, **426** task variants (**211 P**, **70 C**, **145 O**), and **6,255** original sampled mutants.
- **Scale Graded:** **9 Gemini models**, **3,206** generated pytest suites (0 Batch API errors), and **36,973** individual mutant executions graded on ephemeral `c2d-highcpu-8` Spot VMs (6 parallel single-container-per-suite tmpfs sandboxes; median suite grading `16.6s`, p95 `54.1s`).
- **Warehouse & Public Release:** All `3,206` generations, `3,206` executions, and `36,973` mutant results loaded into BigQuery (`mutantbench.*`) exclusively via **free BigQuery Load Jobs** (zero streaming inserts), and published as multi-config Apache Parquet on Hugging Face Hub (`ishaanseth/mutantbench`).

### Cost-Quality Leaderboard (9 Gemini Models, Batch API)

| Model | Scope (`n`) | Kill Rate | 95% Clustered CI | Matched Split P (`n=150`) | Line Cov | Valid Rate | Batch Cost / 100 Tasks | Pareto |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`gemini-4-neon`** | Split P strat (`150`) | **76.2%** | `[69.4%, 83.0%]` | **76.2%** | 79.5% | **81.3%** | $4.06 | Yes |
| **`gemini-helium`** | Full P+C+O (`426`) | **73.3%** | `[68.0%, 78.7%]` | **74.7%** | 76.7% | **77.9%** | $1.53 | Yes |
| **`gemini-4-carbon`**<sup>1</sup> | Split P spot (`50`) | 70.7% | `[60.6%, 82.0%]` | 70.7% *(n=50)* | 73.0% | 74.0% | $4.38 | No |
| **`gemini-4-hydrogen`** | Full P+C+O (`426`) | 67.0% | `[59.2%, 74.2%]` | 68.7% | 70.4% | 71.8% | $1.63 | No |
| **`gemini-3.7-flash`** | Split P strat (`150`) | 49.4% | `[38.3%, 61.4%]` | 49.4% | 51.6% | 52.7% | $0.70 | Yes |
| **`gemini-3.6-flash`** | Split P strat (`150`) | 47.4% | `[40.1%, 54.6%]` | 47.4% | 52.0% | 53.3% | $0.55 | Yes |
| **`gemini-3.8-flash`** | Full P+C+O (`426`) | 47.0% | `[37.7%, 55.4%]` | 49.6% | 49.3% | 49.8% | $0.74 | No |
| **`gemini-3.5-flash-lite`**<sup>1</sup> | Split P strat (`150`) | 40.7% | `[30.7%, 52.1%]` | 40.7% | 45.7% | 47.3% | $0.27 | Yes |
| **`gemini-3.1-flash-lite`** | Full P+C+O (`k=3`, `1,278`) | 38.0% | `[30.2%, 46.1%]` | 40.4% | 42.4% | 45.2% | $0.25 | Yes |

> **Table Notes:**
> 1. **Panel scope, thinking config & model availability:** All evaluations ran via the Gemini Batch API with `thinking_level: "low"` (overriding `gemini-helium`'s `high` default for apples-to-apples comparison), except `gemini-3.5-flash-lite` which used `thinking_level: "minimal"` (supported on 3.5 Flash-Lite to cap thinking-token spend). `gemini-4-carbon` was evaluated on a deterministic package-stratified **`n=50` post-cutoff (`Split P`) spot-check subset**; `gemini-4-neon`, `gemini-3.7-flash`, `gemini-3.6-flash`, and `gemini-3.5-flash-lite` on the matched stratified `n=150` `Split P` subset; and `gemini-helium`, `gemini-4-hydrogen`, `gemini-3.8-flash`, and `gemini-3.1-flash-lite` (`k=3` samples/variant) across all `426` (`P + C + O`) variants. Older/preview IDs (`gemini-2.5-pro`, `gemini-2.5-flash`, `gemini-2.5-flash-lite`, `gemini-4-argon`) returned `404 NOT_FOUND` on newly provisioned AI Studio accounts at benchmark time and are excluded.
> 2. **Unconditional vs. valid-suite coverage:** Main-table **Line Cov** and **Kill Rate** are unconditional means across all evaluated suites (scoring invalid/flaky suites as `0.0%`). Conditional on passing the 3x-flakiness validity gate (`1,817 / 3,206` valid suites), Flash-Lite and early 3.x models show wide coverage–mutation gaps (`gemini-3.5-flash-lite`: **96.6% line coverage** vs. **86.0% kill rate**, **10.6 pp gap**; `gemini-3.1-flash-lite`: **93.8% vs. 84.1%**, **9.7 pp gap**; `gemini-3.6-flash`: **97.6% vs. 88.9%**, **8.7 pp gap**), whereas `gemini-3.7-flash`, `gemini-3.8-flash`, Gemini 4, and `gemini-helium` (`98.5%` line cov vs. `94.0%` kill rate, **4.5 pp gap**) tighten the gap to **3.2–4.7 pp**.
> 3. **Confidence intervals:** All 95% CIs use package-clustered bootstrap resampling (2,000 replicates) so correlated functions within the same repository do not inflate statistical precision.

### Key Scientific Findings

1. **Gemini Helium Strictly Dominates Gemini 4 Hydrogen:** At identical list pricing (`$1.50/$7.50` live, `$0.75/$3.75` Batch, `thinking_level: "low"`), `gemini-helium` (**73.3%** full-panel / **74.7%** matched Split P, **77.9%** validity, `$1.53/100`) beats `gemini-4-hydrogen` (**67.0%** full / **68.7%** Split P, **71.8%** validity, `$1.63/100`) by **+6.2 pp** overall (**+6.0 pp** on matched Split P) while costing **5.6% less**—replacing `gemini-4-hydrogen` on the Pareto frontier and landing within **1.5 pp** of `gemini-4-neon` (**76.2%**) at **2.65x lower cost**.
2. **Line Coverage Overstates Test Quality:** Across valid suites (`1,817 / 3,206`), budget models routinely cover 94–98% of lines while leaving 9–11% of mutants alive (`gemini-3.5-flash-lite`: **10.6 pp** gap; `gemini-3.1-flash-lite`: **9.7 pp** gap; `gemini-3.6-flash`: **8.7 pp** gap). Across all **36,973** graded mutants, the hardest mutation operators to kill are **CRP** (Constant Replacement: **78.3%**) and **ROR** (Relational Boundary `>`/`>=`: **81.5%**), compared to **NEG** (**96.3%**) and **OBO** (**100.0%**).
3. **Contamination Audit (Difference-in-Differences, Split C vs. Split P under Split O Obfuscation):**

| Model | Split C Drop (`orig - obf`, `n=70`) | Split P Drop (`orig - obf`, `n=75`) | DiD $\Delta$ (`C_drop - P_drop`) | 95% Clustered CI |
| :--- | :---: | :---: | :---: | :---: |
| `gemini-3.1-flash-lite` | 15.4 pp | 11.7 pp | +3.7 pp | `[-12.6, +17.0]` |
| `gemini-3.8-flash` | 9.3 pp | 17.0 pp | -7.7 pp | `[-32.3, +16.9]` |
| `gemini-helium` | 6.7 pp | 19.0 pp | -12.3 pp | `[-25.0, -1.0]` |
| `gemini-4-hydrogen` | 7.9 pp | 20.9 pp | -13.0 pp | `[-31.6, +0.9]` |

Identifier obfuscation and docstring removal reduce kill rates by 7–21 pp across both pre- and post-cutoff packages, while none of the four full-panel models exhibits a statistically significant positive pre-cutoff memorization DiD.

4. **Anytime-Valid Sequential Early Stopping (Empirical-Bernstein Confidence Sequences, $\alpha = 0.05$):**
   - `gemini-helium` vs `gemini-3.1-flash-lite`: statistically separated at `68 / 426` tasks (**84.0% API calls saved**).
   - `gemini-helium` vs `gemini-3.8-flash`: statistically separated at `87 / 426` tasks (**79.6% API calls saved**).
   - `gemini-helium` vs `gemini-4-hydrogen`: statistically separated at `380 / 426` tasks (**10.8% API calls saved**).
   - `gemini-4-neon` vs `gemini-3.1-flash-lite`: statistically separated at `47 / 150` tasks (**68.7% API calls saved**).
   - `gemini-3.8-flash` vs `gemini-3.1-flash-lite`: statistically separated at `312 / 426` tasks (**26.8% API calls saved**).
5. **Cost-Aware Routing (Package-Grouped 5-Fold CV, $\epsilon = 0.02$):** A 5-feature AST ridge router (`LOC`, cyclomatic complexity, params, branches, loops) achieves **76.9%** mean kill rate matching the new best single full-panel model (`gemini-helium`, **76.9%** on the 281 unobfuscated tasks; routing 267/281 tasks to `gemini-helium` and 14/281 to `gemini-4-hydrogen`).

---

## Load Dataset from Hugging Face Hub

The complete `v1.2.0` dataset (`3,206` graded execution rows across 9 models + `426` task variants) is hosted in Apache Parquet format at [https://huggingface.co/datasets/ishaanseth/mutantbench](https://huggingface.co/datasets/ishaanseth/mutantbench):

```python
from datasets import load_dataset

# Per-suite mutation grading results (3,206 rows across 9 Gemini models)
executions = load_dataset("ishaanseth/mutantbench", "executions", split="train")

# Task variant definitions across Split P, Split C, and Split O (426 rows)
variants = load_dataset("ishaanseth/mutantbench", "variants", split="train")

print(len(executions), len(variants))
print(executions[0])
```

---

## Verified Cloud & Budget Efficiency

| Resource Pool | Budget Cap | Actual Measured Usage | Idle Cost |
| :--- | :---: | :---: | :---: |
| **Gemini API Credits** | $36.00 hard cap (inside $70 pool) | **$32.16** total (dev + pilots + 3,206 Batch suites across 9 models; **16.2%** overall implicit cache hit ratio, peaking at **58.2%**) | $0.00/mo |
| **BigQuery Public Discovery** | 15 GB dry-run cap (inside 1 TB/mo free tier) | **2.29 GB** scanned | $0.00/mo |
| **GCP Compute + Cloud Build** | $100 gross target (inside $300 Welcome credit) | 2 Cloud Builds (`2m04s` + `28s`) + 4 ephemeral `c2d-highcpu-8` Spot runs (`21m` + `117m` + `23m` + `31m`, `~$0.28` Spot) | **$0.00/hr** (`0` VMs, `0` disks, no Cloud NAT) |

---

## Quickstart

### Local Offline Verification (Zero API / Cloud Spend)

```bash
uv sync
uv run pytest -q
uv run mb slice --offline
uv run mb budget status
uv run mb infra decommission --dry-run
```

### Live Single-Function Slice (Gemini API)

```bash
export GEMINI_API_KEY="your-key"
uv run mb smoke-model
uv run mb slice --live --model gemini-3.8-flash
```

### Full End-to-End GCP Pipeline (Windows / Linux / macOS)

With `gcloud`, `bq`, Application Default Credentials, Terraform guardrails (`infra/terraform/`), and `mutantbench-gemini-api-key` in GCP Secret Manager configured:

```bash
uv sync --extra gcp --extra analysis
uv run mb run-full --stage all --project-id mutantbench-ishaanseth
```

Individual stages (`--stage 1` BigQuery discovery & snapshots, `2` Cloud Build layered `/envs`, `3` Spot VM selection & Split O, `4` token-chunked Gemini Batch API sweep, `5` Spot VM mutation grading & free BigQuery load jobs, `6` statistical analysis & JSONL/Parquet export) are idempotent and independently resumable.

---

## Cost & Decommission Guardrails

1. Deploy `infra/terraform/` budget alerts (`EXCLUDE_ALL_CREDITS`, 50% Stage 1 soft-stop lock sentinel, 75% Stage 2 automatic billing unlink) **before** launching any GCP compute.
2. Run `mb infra preflight` or `scripts/preflight_quota.sh` to size the Spot worker pool from actual regional/global vCPU quotas (`CPUS_ALL_REGIONS`).
3. Every Spot VM runs with `instance_termination_action = "DELETE"`, `max_run_duration = 6h`, Private Google Access (no external IP, no Cloud NAT), and an `EXIT` poweroff trap verified back to `0` VMs and `0` lingering disks after each stage.
4. Decommission all non-Always-Free GCP resources by **`2027-03-11`** (7 days before the `2027-03-18` credit expiry).
