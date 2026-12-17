# MutantBench Architecture

> Pricing figures in this document are as of 2026-12-17; verify current rates on [ai.google.dev/pricing](https://ai.google.dev/pricing) and [cloud.google.com/pricing](https://cloud.google.com/pricing). GCP spend numbers are estimates.

## 1. Summary

MutantBench is a contamination-controlled benchmark of LLM-written unit tests. It grades generated pytest suites by function-scoped mutation kill rate inside gVisor-sandboxed containers on Google Cloud Spot CPU VMs. Test generation runs through the Gemini Batch API with prefix-ordered prompts designed for implicit caching.

**Published outputs:**
- Contamination-controlled dataset on Hugging Face (Parquet)
- Static leaderboard on GitHub Pages (`site/`)
- Reusable composite GitHub Action (`action/action.yml`)
- Cost-aware LightGBM model router

---

## 2. Dataset Design

| Split | Scope | Target Size | Construction |
|---|---|---|---|
| **P (post-cutoff)** | 25–30 PyPI packages first released after `contamination.cutoff_date` (`2026-12-01`) | 300–500 tasks (target 400) | Conservative boundary across panel (`2026-12-01`) since Gemini 4 (GA Nov 2026) has unannounced cutoffs; set in `config/models.yaml` |
| **C (pre-cutoff control)** | 8–10 popular PyPI packages | 100 tasks | Versions released `<= 2024-01-31` (>= 12 months before earliest Jan 2025 panel cutoff) |
| **O (obfuscated)** | 100 tasks from P + 100 tasks from C | 200 tasks | `libcst` rewrite: rename function, params, locals, module-private names; strip docstrings/comments; map mutant positions 1:1 |
| **Total** | — | **700 task variants** | — |

**Contamination metric (difference-in-differences):**
For each model, compute $\Delta = (\text{score}_{\text{orig}} - \text{score}_{\text{obf}})_C - (\text{score}_{\text{orig}} - \text{score}_{\text{obf}})_P$ with a package-clustered bootstrap 95% confidence interval.

### Package Selection Criteria
- First PyPI release strictly after `cutoff_date` (for Split P).
- Recent download signal from `bigquery-public-data.pypi.file_downloads`, restricted to a 7-day partition with `maximum_bytes_billed = 50 GB` and preceded by a dry-run byte check.
- Source distribution (sdist) or GitHub release tag includes a test suite.
- Pure-Python and installable via `uv` on CPython 3.11 or 3.12.

### Function Filter (Deterministic AST)
- 5–80 LOC and cyclomatic complexity >= 3.
- No I/O or side-effect calls (`open`, `socket`, `subprocess`, `requests`/`httpx`, `os.environ`, `time.sleep`).
- Existing package tests achieve >= 60% line coverage of the target function.
- At least 10 valid mutants can be generated for the function body.
- Capped at 20 tasks per package.

---

## 3. Execution Environments

We do **not** build one container image per task. Instead, all pinned package environments live inside a single layered image:

| Image | Contents | Build & Storage |
|---|---|---|
| `mb-runner-base` | Debian slim, `uv`, CPython 3.11 + 3.12, `pytest`, `coverage`, `pytest-timeout` | Cloud Build -> Artifact Registry (`us-central1`) |
| `mb-envs:<dataset_version>` | Layered on `mb-runner-base`; `/envs/<pkg>-<ver>/` per package built from committed `uv.lock` / hash-pinned `requirements.txt` | Cloud Build -> Artifact Registry (`us-central1`) |

Workers run with **no external IPs and no internet access**; images and GCS artifacts are pulled over Private Google Access (eliminating Cloud NAT costs).

---

## 4. In-House Mutation Engine

Implemented with `libcst` and scoped strictly to the target function body.

- **Operators:** AOR (arithmetic), ROR (relational), LCR (logical connector), constant tweak, condition negation, return-value replacement, statement deletion, boundary off-by-one.
- **Sampling & determinism:** Deterministic mutant IDs derived from AST site + operator; capped at 40 mutants per function, stratified by operator using a fixed RNG seed.
- **Equivalent-mutant handling:** Report both raw kill rate and kill rate over *killable* mutants (mutants killed by the union of reference tests and all model-generated suites).

---

## 5. Sandboxed Grading Pipeline

Every generated test suite executes inside an isolated container:
- **Runtime:** `--runtime=runsc` (gVisor) on GCP VMs; `runc` locally (configured via `SANDBOX_RUNTIME`).
- **Limits:** `--network=none --read-only --tmpfs /tmp --memory=2g --cpus=1 --pids-limit=256` plus a hard per-run timeout.

| Stage | Behavior |
|---|---|
| **1. Validity gate** | AST-parse check; passes on unmutated target 3 consecutive times (flakiness gate); no mocking/patching of target symbol; no network or filesystem writes outside `/tmp`. Invalid suites score `0.0`; validity rate is reported separately. |
| **2. Coverage** | Line and branch coverage of the target function via `coverage.py`. |
| **3. Mutation** | Apply each mutant sequentially; run `pytest -x` with per-mutant timeout; record `killed`, `survived`, or `timeout`. |

---

## 6. Prompt Layout & Implicit Caching

Gemini 4 supports **implicit caching only**, and caches are never shared across different models. To keep the pipeline uniform, explicit `cachedContents` is **not** used for any model.

Prompts are assembled in strict prefix-stability order:
1. **Static system & instruction block** (~1.2k tokens) — byte-identical per model.
2. **Package context block** (~3–4k tokens) — README excerpt + public API signatures, byte-identical across all tasks in the same package.
3. **Target module excerpt & function** (~1–1.5k tokens).
4. **Short task-specific suffix.**

Batch JSONL files are emitted per `(model, split)` and sorted by `(package, task_id)` so adjacent requests share maximal prefixes. Cache hit ratio (`cached_content_token_count / prompt_token_count`) is recorded and published. All budgets assume **0% cache hits**; realized hits are pure savings. Minimum implicit-cache prefix thresholds are verified per model during `pilot`.

---

## 7. Model Panel & Sampling

Rates below are standard tier per 1M tokens as of 2026-12-17 (verify on [ai.google.dev/pricing](https://ai.google.dev/pricing)); Batch API is 50% off. Thinking tokens are billed at the output rate and logged from `thoughts_token_count`. Gemini 2.5 uses `thinking_budget`; Gemini 3.x and Gemini 4 use `thinking_level` only (never `thinking_budget`, `temperature`, `top_p`, `top_k`, or `candidate_count`; `minimal` is valid on Flash-Lite 3.1/3.5 only, not on `3.8-flash` or Gemini 4).

| Model | Standard In / Out | Published Cutoff | Samples ($k$) | Variants | Thinking Config | `max_output_tokens` |
|---|---:|---|---:|---|---|---:|
| `gemini-2.5-flash-lite` | $0.10 / $0.40 | `2025-01` | 3 | 700 (P+C+O) | `thinking_budget=0` | 2048 |
| `gemini-3.1-flash-lite` | $0.25 / $1.50 | `2025-01` | 3 | 700 (P+C+O) | `thinking_level="low"` | 3072 |
| `gemini-3.8-flash` | $0.75 / $3.75 (doubles to $1.50 / $7.50 on 2027-01-01) | `2026-03` | 1 | 700 (P+C+O) | `thinking_level="low"` | 4096 |
| `gemini-4-hydrogen` | $1.50 / $7.50 | Unannounced (GA Nov 2026) | 1 | 500 (P+C, no O) | `thinking_level="low"` | 4096 |
| `gemini-4-neon` | $3.00 / $15.00 | Unannounced (GA Nov 2026) | 1 | 150 (stratified P) | `thinking_level="medium"` | 6144 |
| `gemini-4-carbon` | $4.00 / $20.00 | Unannounced (GA Nov 2026) | 1 | 50 (spot-check, headroom only) | `thinking_level="medium"` | 6144 |

*Flash-Lite smoke-test fallback:* Smoke-test `gemini-2.5-flash-lite` API access first (`mb smoke-model`), automatically falling back to `gemini-3.1-flash-lite` -> `gemini-3.5-flash-lite` ($0.30 / $2.50, `2026-03` cutoff) only if earlier tiers are access-restricted; direct bulk routing to `3.5-flash-lite` remains blocked by default as dominated.

---

## 8. Pipeline Stages (`mb <stage>`)

Each stage is a subcommand of `mb` and runs as a Cloud Run Job unless noted:

| # | Command | Responsibility |
|---:|---|---|
| 1 | `mb discover` | Query PyPI metadata & guarded BigQuery download stats to select Split P & C packages. |
| 2 | `mb snapshot` | Freeze package sdists/tarballs and metadata into `gs://<bucket>/raw/`. |
| 3 | `mb build-envs` | Generate lockfiles and invoke Cloud Build for `mb-runner-base` and `mb-envs:<ver>`. |
| 4 | `mb select` | Run AST filters, reference test coverage, and mutant generation (<= 40/function). |
| 5 | `mb variants` | Generate Split O via `libcst` obfuscation; verify obfuscated modules pass reference tests. |
| 6 | `mb pilot` | Live run of <= 20 tasks/model (before 2027-01-12) to calibrate p95 thinking/output tokens & parser. |
| 7 | `mb generate` | Pre-flight cost estimate, budget guard check, Batch API submit, poll, parse, ledger write. |
| 8 | `mb execute` | Publish 1 Pub/Sub message per `generation_id`; Spot VM worker pool (or Cloud Run Jobs fallback) grades in gVisor, writes JSONL to GCS, then loads to BigQuery via **free load jobs** (never streaming inserts). |
| 9 | `mb analyze` | Package-clustered paired bootstrap CIs; anytime-valid betting confidence sequences (Waudby-Smith & Ramdas) for early stopping & API savings vs fixed $n$; contamination DiD; LightGBM router (one score predictor per model, package-grouped CV, picks cheapest model with predicted score >= best - $\varepsilon$); Pareto frontier. |
| 10 | `mb export` | Emit static leaderboard JSON for `site/` and Parquet release for Hugging Face. |

---

## 9. Cloud Architecture & Budget Pool Mapping

```mermaid
flowchart LR
    subgraph GCP["GCP $300 Welcome Pool (us-central1)"]
        direction TB
        SCHED["Cloud Scheduler (Reaper & Jobs)"]
        CRJ["Cloud Run Jobs (discover/select/generate/analyze)"]
        CB["Cloud Build (mb-envs image)"]
        AR["Artifact Registry"]
        GCS["Cloud Storage (raw/, results/, control/)"]
        PS["Pub/Sub (grade-jobs, budget-alerts)"]
        SPOT["Spot VM Worker Pool (gVisor, no ext IP)"]
        BQ["BigQuery (mutantbench dataset, free load jobs)"]
        SM["Secret Manager (Gemini API Key)"]
        KS["Kill Switch (Cloud Run Function)"]
    end

    subgraph GEM["Gemini $70 API Credit Pool"]
        GAPI["Gemini Batch & Pilot API (AI Studio Project)"]
    end

    subgraph PUB["Free / Zero-Cost After Day 90"]
        GHP["GitHub Pages (Leaderboard)"]
        GHA["GitHub Actions (CI, Action, Monthly Refresh)"]
        HF["Hugging Face Hub (Dataset)"]
    end

    CRJ -->|"pilot / generate only"| GAPI
    SM -->|"key read"| CRJ
    CRJ --> GCS
    CRJ --> CB --> AR
    CRJ --> PS
    PS -->|"grade-jobs"| SPOT
    AR -->|"Private Google Access"| SPOT
    SPOT -->|"JSONL"| GCS
    GCS -->|"Free Load Jobs"| BQ
    PS -->|"budget-alerts"| KS
    KS -.->|"Stop VMs / Lock / Unlink"| SPOT
    SCHED -->|"Hourly reaper"| SPOT
    BQ --> GHP
    BQ --> HF
    GHA --> GHP
```

- **BigQuery schema (`mutantbench` dataset):** Tables `packages`, `tasks`, `task_variants`, `mutants`, `generations`, `executions`, `mutant_results`, `llm_ledger` — partitioned by `run_date`, clustered by `model`.
- **Pool isolation:** Only `pilot` and `generate` Cloud Run Jobs read Secret Manager and call the credited AI Studio Gemini API. Execution workers never hold the Gemini key.
- **Region & IaC:** Single region `us-central1`. All infrastructure managed via Terraform in `infra/terraform/`. CI deploys via GitHub OIDC Workload Identity Federation (no long-lived service-account keys).

---

## 10. Security Model

| Service Account | Permissions (Least Privilege) |
|---|---|
| `mb-miner` | GCS write (`raw/`), BigQuery read (`pypi`), Cloud Build submit |
| `mb-generator` | Secret Manager accessor (Gemini key), GCS read/write (`prompts/`, `generations/`), Pub/Sub publish, BigQuery load |
| `mb-worker` | Artifact Registry reader, GCS read (`raw/`, `generations/`), GCS write (`results/`), Pub/Sub subscriber (**no** Secret Manager) |
| `mb-killswitch` | Compute Admin (project), Cloud Run Admin, Cloud Scheduler Admin, GCS write (`control/`), Billing Project Manager (Stage 2 unlink) |

Untrusted model-generated test code executes strictly inside `--runtime=runsc --network=none --read-only` containers.

---

## 11. Two-Week Execution Roadmap (Day 1 = 2026-12-18)

| Days | Dates | Milestone |
|---|---|---|
| **D1** | Dec 18 | Repo scaffold, CI, pricing & ledger modules, Terraform budget alerts + kill switch deployed **before** any compute. |
| **D2–3** | Dec 19–20 | Local vertical slice: 1 hand-picked function -> mutants -> live `2.5-flash-lite` generation -> sandbox grade -> ledger row + unit/integration tests. |
| **D4–5** | Dec 21–22 | Discovery, snapshot, and `mb-envs` image for 10 packages (~100 tasks). |
| **D6** | Dec 23 | Live pilot across full model panel; quota preflight; Spot worker pool smoke test. |
| **D7–8** | Dec 24–25 | Scale dataset to 25–30 packages (300–500 P tasks + 100 C + 200 O = 700 variants). |
| **D9–10** | Dec 26–27 | Submit & complete all Batch generation (including `gemini-3.8-flash` ahead of Dec 29 deadline); execute full grading on Spot VMs. |
| **D11–12** | Dec 28–29 | Statistical analysis: bootstrap CIs, confidence sequences, contamination DiD, LightGBM router. |
| **D13–14** | Dec 30–31 | Static leaderboard, composite GitHub Action, Hugging Face dataset export, final README. |

*PIT-Alpha begins after Day 14 in its own isolated GCP project and AI Studio API key.*

---

## 12. Target README Benchmarks & Proof Points

1. Mutation-score leaderboard with package-clustered 95% bootstrap CIs (raw and killable rates).
2. Measured gap between line/branch coverage and mutation kill rate per model.
3. Contamination difference-in-differences ($\Delta$) across pre-cutoff vs. post-cutoff and obfuscated splits.
4. LightGBM router cost-quality savings vs. single-model baselines.
5. Anytime-valid confidence-sequence API call savings vs. fixed-$n$ sampling.
6. Realized implicit-cache hit ratio (`cached_content_token_count / prompt_token_count`) per model.
7. Harness throughput: mutant executions/min per vCPU and p95 gVisor sandbox startup latency.

---

## 13. Repository Layout (Proposed)

```text
mutantbench/
  ARCHITECTURE.md  COST_GUARDRAILS.md  README.md  LICENSE(Apache-2.0)
  pyproject.toml  uv.lock  .python-version(3.11)  .gitignore
  .github/workflows/  ci.yml (ruff, pyright, unit, docker integration w/ runc)  images.yml  refresh.yml(monthly)
  action/action.yml                      # composite GitHub Action
  config/  pricing.yaml  models.yaml  budgets.yaml  selection.yaml
  src/mutantbench/
    cli.py  config.py
    discover/   pypi.py  bq_downloads.py  snapshot.py
    envs/       lockgen.py  build.py
    select/     static_filters.py  reference.py
    mutate/     operators.py  engine.py  sampling.py
    obfuscate/  rename.py
    prompts/    builder.py  templates/
    llm/        client.py  batch.py  pricing.py  ledger.py  guard.py
    sandbox/    runner.py  limits.py
    grade/      validity.py  coverage.py  mutation.py  scoring.py
    queue/      pubsub.py  local.py  worker.py
    store/      gcs.py  bq.py  schemas/
    analysis/   bootstrap.py  sequential.py  contamination.py  router.py  pareto.py
    export/     leaderboard.py  hf_dataset.py
    infra/      preflight.py  pool.py  teardown.py  decommission.py
  docker/  runner-base.Dockerfile  envs.Dockerfile  app.Dockerfile
  infra/terraform/  main.tf variables.tf storage.tf bq.tf pubsub.tf iam.tf budget.tf killswitch.tf scheduler.tf compute.tf
  infra/functions/killswitch/  main.py  requirements.txt  test_main.py
  scripts/  preflight_quota.sh  teardown.sh  teardown.ps1
  eval/configs/  pilot.yaml  full_v1.yaml       # reproducible run configs
  tests/  unit/  integration/  fixtures/toy_pkg/
  site/  index.html  app.js                     # static leaderboard
```
