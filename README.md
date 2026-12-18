# MutantBench

Contamination-controlled benchmark and cloud evaluation harness for grading LLM-written Python unit tests by function-scoped **mutation kill rate** inside hardened, network-isolated containers.

- **Live Leaderboard:** [https://ishaanseth.github.io/mutantbench/](https://ishaanseth.github.io/mutantbench/)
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

## Verified Benchmark Results (`v1`, Dec 2026)

### Dataset & Execution Footprint
- **Corpus:** **22 distinct Python packages** (**15** post-`2026-12-01` Split P + **7** pre-`2024-01-31` Split C), **281** high-signal pure functions, **426** task variants (**211 P**, **70 C**, **145 O**), and **6,255** original sampled mutants.
- **Scale Graded:** **2,330** generated pytest suites (0 Batch API errors) and **25,581** individual mutant executions graded in `7,037s` on a single ephemeral `c2d-highcpu-8` Spot VM (6 parallel single-container-per-suite tmpfs sandboxes; median suite grading `15.3s`, p95 `53.2s`).
- **Warehouse Ingestion:** All `2,330` generations, `2,330` executions, and `25,581` mutant results loaded into BigQuery (`mutantbench.*`) exclusively via **free BigQuery Load Jobs** (zero streaming inserts).

### Cost-Quality Leaderboard (Batch API, `thinking_level="low"`)

| Model | Scope (`n`) | Kill Rate | 95% Clustered CI | Matched Split P (`n=150`) | Line Cov | Valid Rate | Batch Cost / 100 Tasks | Pareto |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`gemini-4-neon`** | Split P strat (`150`) | **76.2%** | `[69.4%, 83.0%]` | **76.2%** | 79.5% | **81.3%** | $4.06 | Yes |
| **`gemini-4-carbon`**<sup>1</sup> | Split P spot (`50`) | 70.7% | `[60.6%, 82.0%]` | 70.7% *(n=50)* | 73.0% | 74.0% | $4.38 | No |
| **`gemini-4-hydrogen`** | Full P+C+O (`426`) | **67.0%** | `[59.2%, 74.2%]` | **68.7%** | 70.4% | 71.8% | $1.63 | Yes |
| **`gemini-3.8-flash`** | Full P+C+O (`426`) | 47.0% | `[37.7%, 55.4%]` | 49.6% | 49.3% | 49.8% | $0.74 | Yes |
| **`gemini-3.1-flash-lite`** | Full P+C+O (`k=3`, `1,278`) | 38.0% | `[30.2%, 46.1%]` | 40.4% | 42.4% | 45.2% | $0.25 | Yes |

> **Table Notes:**
> 1. **Panel scope & thinking config:** All Gemini 3.x and Gemini 4 evaluations ran via the Gemini Batch API with `thinking_level: "low"`. `gemini-4-carbon` was evaluated on a deterministic package-stratified **`n=50` post-cutoff (`Split P`) spot-check subset** (not the full 426-variant panel), `gemini-4-neon` on a stratified `n=150` `Split P` subset, and `gemini-4-hydrogen`, `gemini-3.8-flash`, and `gemini-3.1-flash-lite` (`k=3` samples/variant) across all `426` (`P + C + O`) variants.
> 2. **Unconditional vs. valid-suite coverage:** Main-table **Line Cov** and **Kill Rate** are unconditional means across all evaluated suites (scoring invalid/flaky suites as `0.0%`). Conditional on passing the 3x-flakiness validity gate (`1,255 / 2,330` valid suites), `gemini-3.1-flash-lite` achieves **93.8% line coverage** vs. **84.1% mutation kill rate** (**9.7 pp coverage–mutation gap**), while `gemini-3.8-flash` and Gemini 4 models achieve **97.8–99.1% line coverage** vs. **93.3–95.5% mutation kill rate** (**3.2–4.7 pp gap**).
> 3. **Confidence intervals:** All 95% CIs use package-clustered bootstrap resampling (2,000 replicates) so correlated functions within the same repository do not inflate statistical precision.

### Key Scientific Findings

1. **Large Generational Jump in Gemini 4:** On the matched 150-task post-cutoff Split P subset, `gemini-4-hydrogen` (**68.7%**) beats `gemini-3.8-flash` (**49.6%**) by **+19.0 percentage points**, and `gemini-4-neon` reaches **76.2%** kill rate with **81.3%** 3x-flakiness-verified suite validity.
2. **Line Coverage Overstates Test Quality:** Across valid suites (`1,255 / 2,330`), `gemini-3.1-flash-lite` achieves **93.8% line coverage** yet only **84.1% mutation kill rate** (**9.7 pp coverage–mutation gap**). Across all **25,581** graded mutants, the hardest mutation operators to kill are **CRP** (Constant Replacement: **76.9%**) and **ROR** (Relational Boundary `>`/`>=`: **78.9%**), compared to **NEG** (**95.4%**) and **OBO** (**100.0%**).
3. **Contamination Audit (Difference-in-Differences, Split C vs. Split P under Split O Obfuscation):**

| Model | Split C Drop (`orig - obf`, `n=70`) | Split P Drop (`orig - obf`, `n=75`) | DiD $\Delta$ (`C_drop - P_drop`) | 95% Clustered CI |
| :--- | :---: | :---: | :---: | :---: |
| `gemini-3.1-flash-lite` | 15.4 pp | 11.7 pp | +3.7 pp | `[-12.6, +17.0]` |
| `gemini-3.8-flash` | 9.3 pp | 17.0 pp | -7.7 pp | `[-32.3, +16.9]` |
| `gemini-4-hydrogen` | 7.9 pp | 20.9 pp | -13.0 pp | `[-31.6, +0.9]` |

Identifier obfuscation and docstring removal reduce kill rates by 8–21 pp across both pre- and post-cutoff packages, while none of the three full-panel models exhibits a statistically significant positive pre-cutoff memorization DiD.

4. **Anytime-Valid Sequential Early Stopping (Empirical-Bernstein Confidence Sequences):**
   - `gemini-4-hydrogen` vs `gemini-3.1-flash-lite`: statistically separated at `73 / 426` tasks (**82.9% API calls saved**).
   - `gemini-4-hydrogen` vs `gemini-3.8-flash`: statistically separated at `102 / 426` tasks (**76.1% API calls saved**).
   - `gemini-4-neon` vs `gemini-3.1-flash-lite`: statistically separated at `47 / 150` tasks (**68.7% API calls saved**).
   - `gemini-3.8-flash` vs `gemini-3.1-flash-lite`: statistically separated at `312 / 426` tasks (**26.8% API calls saved**).
5. **Cost-Aware Routing (Package-Grouped 5-Fold CV, $\epsilon = 0.02$):** A 5-feature AST ridge router (`LOC`, cyclomatic complexity, params, branches, loops) achieves **69.1%** mean kill rate vs. **70.4%** best single model (`gemini-4-hydrogen`) while trimming evaluation spend by **2.9%** (conservatively retaining `gemini-4-hydrogen` on 267/281 tasks because of its large accuracy lead over 3.x models).

---

## Verified Cloud & Budget Efficiency

| Resource Pool | Budget Cap | Actual Measured Usage | Idle Cost |
| :--- | :---: | :---: | :---: |
| **Gemini API Credits** | $30.00 hard cap (inside $70 pool) | **$23.33** total (dev + pilots + 2,330 Batch suites; **21.3%** implicit cache hit ratio, peaking at **58.2%**) | $0.00/mo |
| **BigQuery Public Discovery** | 15 GB dry-run cap (inside 1 TB/mo free tier) | **2.29 GB** scanned | $0.00/mo |
| **GCP Compute + Cloud Build** | $100 gross target (inside $300 Welcome credit) | 2 Cloud Builds (`2m04s` + `28s`) + 2 ephemeral `c2d-highcpu-8` Spot runs (`21m` + `117m`, `~$0.20` Spot) | **$0.00/hr** (`0` VMs, `0` disks, no Cloud NAT) |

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
