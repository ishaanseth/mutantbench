# MutantBench Cost Guardrails

> Pricing figures are as of 2026-12-17; verify current rates on [ai.google.dev/pricing](https://ai.google.dev/pricing) and [cloud.google.com/pricing](https://cloud.google.com/pricing). GCP spend numbers are estimates.

---

## 1. Gemini API Budget ($70 Total Credit Pool)

| Allocation | Hard Cap | Notes |
|---|---:|---|
| **MutantBench** | **$30.00** | Enforced in code by `llm/guard.py` |
| **PIT-Alpha** | $30.00 | Separate AI Studio API key & project |
| **Reserve** | $10.00 | Buffer & post-launch monthly refreshes |

### MutantBench Token Budget (Batch Prices = 50% Off, 0% Cache Hit Assumption)

Assumptions: ~6,000 input tokens per generation; expected output = ~1,500 visible tokens + thinking tokens (billed at output rate: 0 for `2.5-flash-lite`, ~500 for `3.1-flash-lite`, ~1,000 for `3.8-flash`/`4-hydrogen`, ~2,000 for `4-neon`/`4-carbon`).

| Line Item | Volume & Batch Rate Calculation | Est. Cost |
|---|---|---:|
| `gemini-2.5-flash-lite` | 2,100 gens: 12.6M in × $0.05 + 3.15M out × $0.20 | $1.26 |
| `gemini-3.1-flash-lite` | 2,100 gens: 12.6M in × $0.125 + 4.20M out × $0.75 | $4.73 |
| `gemini-3.8-flash` (pre-Dec-31 batch) | 700 gens: 4.2M in × $0.375 + 1.75M out × $1.875 | $4.86 |
| `gemini-4-hydrogen` | 500 gens: 3.0M in × $0.75 + 1.25M out × $3.75 | $6.94 |
| `gemini-4-neon` | 150 gens: 0.9M in × $1.50 + 0.525M out × $7.50 | $5.29 |
| **Core Subtotal** | **5,550 batch generations** | **~$23.08 (~$23.1)** |
| Dev / live pilot iteration | Flash-Lite models + <= 20/model pilot | $3.00 cap |
| Retries / repair runs | ~10% buffer | ~$2.30 |
| **Total Planned Spend** | **Under $30.00 hard cap** | **~$28.40** |
| *Optional:* `gemini-4-carbon` spot-check | 50 gens: 0.3M in × $2.00 + 0.175M out × $10.00 | ~$2.35 *(only if ledger shows >= $3.00 headroom)* |

---

## 2. Model Routing Rules (Enforced in `src/mutantbench/llm/guard.py`)

All model rates live in `config/pricing.yaml` with `effective_from` dates so scheduled repricing is evaluated automatically at call time.

| Rule | Policy |
|---|---|
| **R1 — Batch default** | All bulk generation uses the Batch API. Live API calls are permitted **only** for: (a) `mb pilot` (<= 20 tasks/model, before 2027-01-12), (b) local dev with Flash-Lite models, and (c) the GitHub Action (runs on user's own API key). |
| **R2 — Gemini 4 cutoff** | **No live Gemini 4 calls after 2027-01-12.** All Gemini 4 traffic routes through Batch API only, avoiding the Jan 12, 2027 1.25× cache-write surcharge. |
| **R3 — `3.8-flash` deadline** | `gemini-3.8-flash` batches must be **submitted by `2026-12-29 00:00 UTC`**. Any unfinished batch is **cancelled at `2026-12-31 18:00 UTC`**. From `2027-01-01 00:00 UTC`, `guard.py` rejects `gemini-3.8-flash` (repriced to $1.50/$7.50, equal to `4-hydrogen`) unless `--allow-repriced` is passed. If the full dataset is not ready in time, run `3.8-flash` on valid tasks available (>= 300) or drop it. |
| **R4 — Flash-Lite selection & fallback** | Default sweeps and dev to `gemini-2.5-flash-lite`. Run an API access smoke test first (`mb smoke-model`) and automatically fall back to `gemini-3.1-flash-lite`, then `gemini-3.5-flash-lite` ($0.30/$2.50) **only** if prior tiers return access-restricted/not-found errors. Direct bulk routing to `3.5-flash-lite` is blocked by default as dominated. |
| **R5 — Pre-submit estimator** | Before every batch submission, compute `projected = n * (input_tokens * in_rate + p95_pilot_output_tokens * 1.2 * out_rate)` at batch rates. Refuse submission if `spent + in_flight + projected > cap`. |
| **R6 — Mandatory ledger** | Every API response appends to local SQLite and BigQuery `llm_ledger`: `model`, `mode` (`batch`/`live`), `prompt_tokens`, `cached_tokens`, `candidates_tokens`, `thoughts_tokens`, and date-resolved cost from `pricing.yaml`. `mb budget status` reports live spend vs. cap. |
| **R7 — Key & console caps** | Configure an AI Studio project spend cap in the console if available. Use separate API keys for MutantBench and PIT-Alpha. |

---

## 3. GCP Budget ($300 Welcome Credit Pool, 90-Day Expiry)

- **Billing mode & $0 out-of-pocket rule:** Active Direct billing account (no Free Trial banner; Gemini API Prepay Auto-reload OFF). Strict **$0 out-of-pocket** policy beyond the $300 GCP Welcome credit and $70 Gemini credit: run `preflight_quota.sh` / `mb infra preflight` first to measure actual regional Spot vCPU quotas, and deploy the Budget -> Pub/Sub -> Cloud Run Function billing kill switch **before** launching any paid GCP compute.
- **Credit window:** Start **`2026-12-16`** | Expiry **`2027-03-18`** | Day-85 decommission hard deadline **`2027-03-11`** (7 days before expiry).
- **Pool allocation (separate GCP projects with project-scoped budgets):** MutantBench target **$100**, PIT-Alpha <= **$150**, reserve **$50**.

### Estimated MutantBench GCP Spend (Estimates — verify on cloud.google.com/pricing)

| Component | Spot VM Path (Primary) | Cloud Run Jobs Fallback |
|---|---:|---:|
| Execution compute (5,550 suites + 700 refs × ~150 CPU-s × 2 ≈ 520 vCPU-h) | ~$6–10 (`c2d`/`e2` Spot) | ~$42 (~$0.08/vCPU-h; cap at 25 mutants/fn -> ~$26) |
| Cloud Run Jobs (pipeline orchestration) | ~$3 | ~$3 |
| Cloud Build (`mb-runner-base`, `mb-envs`) | ~$0–3 (120 min/day free tier) | ~$0–3 |
| Artifact Registry + Cloud Storage | ~$2 | ~$2 |
| BigQuery (free load jobs + guarded queries) | ~$0 (1 TB/mo free tier) | ~$0 |
| Pub/Sub, Scheduler, Secret Manager, Logging | ~$0–1 | ~$0–1 |
| **Estimated Total** | **~$15–20** | **~$30–35 (with 25-mutant cap)** |

**Billing budget alerts (on $100 gross list target, `credit_types_treatment = "EXCLUDE_ALL_CREDITS"`):** `25%`, `50%`, `75%`, `90%`, `100%` actual spend plus `100%` forecasted spend -> published to Pub/Sub topic `budget-alerts`. Setting `EXCLUDE_ALL_CREDITS` in `infra/terraform/budget.tf` ensures GCP evaluates raw list spend *before* the $300 Welcome credit offsets it, so Stage 1 ($50) and Stage 2 ($75) fire well inside the $300 credit instead of after it is exhausted.

---

## 4. Automated Kill Switch

Because GCP billing reports lag by several hours (up to ~24h), automated enforcement triggers early on **gross list spend** (`EXCLUDE_ALL_CREDITS`) via a Cloud Run function subscribed to `budget-alerts`. The `mb-killswitch` service account requires **both** project-level `roles/billing.projectManager` and billing-account-level `roles/billing.admin` (`google_billing_account_iam_member` in `infra/terraform/iam.tf`) so Stage 2 can call `projects.updateBillingInfo` (`billing_account_name=""`).

| Stage | Trigger | Actions (Idempotent, Structured Logging) |
|---|---|---|
| **Stage 1 (Soft Stop)** | **50% actual ($50)** | 1. Resize worker MIG to `0`.<br>2. Delete all Compute Engine instances with label `app=mutantbench`.<br>3. Cancel all running Cloud Run Job executions.<br>4. Pause all Cloud Scheduler jobs.<br>5. Write lock sentinel `gs://<bucket>/control/LOCKED` (checked before start by every `mb` command and worker boot script). |
| **Stage 2 (Hard Stop)** | **75% actual ($75)** | Unlink the project's billing account (`projects.updateBillingInfo` -> empty billing account). **Warning:** destructive to all running services in the project. |

> **Optional native console spend/quota caps:** Alongside the Pub/Sub kill switch (which protects Compute Engine and BigQuery), optionally configure native GCP/AI Studio console caps for defense in depth: Cloud Run (`max-instances` + daily vCPU-second quota caps), Cloud Run functions (`max_instance_count = 1` + request quota caps), and Gemini API (AI Studio monthly spend cap with Prepay Auto-reload OFF).

**Dry-run / integration test command (publish synthetic alert):**
```bash
gcloud pubsub topics publish budget-alerts \
  --message='{"budgetDisplayName":"mutantbench-budget","costAmount":51.0,"budgetAmount":100.0,"currencyCode":"USD","dryRun":true}'
```

---

## 5. Quota Preflight & Fallback Ladder

Run `mb infra preflight` (or `scripts/preflight_quota.sh`) before creating any VM pool to measure actual regional Spot vCPU quotas on the Active Direct billing account (Free Trial accounts are capped at 8 concurrent vCPUs; Active Direct quotas vary by project history).

```bash
gcloud compute regions describe us-central1 --format="json(quotas)"
# Inspect: CPUS, PREEMPTIBLE_CPUS, C2D_CPUS

gcloud compute project-info describe --format="json(quotas)"
# Inspect: CPUS_ALL_REGIONS
```

`usable_vcpu = min(CPUS_ALL_REGIONS, C2D_CPUS, PREEMPTIBLE_CPUS if PREEMPTIBLE_CPUS > 0 else CPUS)`. Spot VMs draw from `PREEMPTIBLE_CPUS` when that quota is > 0, otherwise standard `CPUS`. The resolved tier is logged and written to the active run config.

| Usable vCPUs | Execution Pool | Notes |
|---:|---|---|
| >= 64 | `2 × c2d-highcpu-32` | Fastest sweep (~8h wall clock) |
| >= 32 | `1 × c2d-highcpu-32` | ~16h wall clock |
| >= 16 | `2 × c2d-highcpu-8` | ~32h wall clock |
| >= 8 | `1 × c2d-highcpu-8` | Free-trial ceiling; 520 vCPU-h ≈ 65h wall clock (acceptable) |
| < 8 or Spot stockout | Cloud Run Jobs | Parallelism within Cloud Run quota; cap at **25 mutants/function** |

---

## 6. VM Auto-Teardown (Four-Layer Defense)

1. **Instance-level hard ceiling:** Every worker VM launches directly from the Terraform Spot instance template (`--source-instance-template`, without a respawning MIG) with `--provisioning-model=SPOT --instance-termination-action=DELETE --max-run-duration=6h`, label `app=mutantbench`, `auto_delete=true` boot disk, and `--no-address` (no external IP), so termination deletes both VM and disk permanently without MIG auto-respawn.
2. **Idle self-shutdown:** Worker daemon runs `sudo poweroff` after 10 consecutive minutes with an empty Pub/Sub queue (`DELETE` termination action cleans up VM and boot disk).
3. **Hourly Cloud Scheduler reaper:** Scans every hour for instances labelled `app=mutantbench` older than 8 hours and deletes them along with any orphaned disks.
4. **Manual emergency teardown (`scripts/teardown.sh` / `scripts/teardown.ps1`):**

```bash
# 1. Scale down and delete worker MIG
gcloud compute instance-groups managed resize mb-workers-mig --zone=us-central1-a --size=0
gcloud compute instance-groups managed delete mb-workers-mig --zone=us-central1-a --quiet

# 2. Delete any remaining labelled instances
gcloud compute instances list --filter="labels.app=mutantbench" --format="value(name,zone)" \
  | while read -r name zone; do
      gcloud compute instances delete "$name" --zone="$zone" --quiet
    done

# 3. Delete any orphaned labelled disks
gcloud compute disks list --filter="labels.app=mutantbench" --format="value(name,zone)" \
  | while read -r name zone; do
      gcloud compute disks delete "$name" --zone="$zone" --quiet
    done

# 4. Cancel active Cloud Run Job executions
gcloud run jobs executions list --region=us-central1 --filter="status.runningCount>0" --format="value(name)" \
  | while read -r exec_name; do
      gcloud run jobs executions cancel "$exec_name" --region=us-central1 --quiet
    done
```

---

## 7. Secondary Cost Traps & Mitigations

| Trap | Mitigation |
|---|---|
| Cloud NAT & external IPv4 fees | Workers have no external IPs; enable Private Google Access on the subnet. |
| BigQuery streaming insert charges | Write worker output as JSONL to GCS; ingest via **free BigQuery load jobs**. |
| Unbounded PyPI public table scans | Run dry-run byte check + enforce `maximum_bytes_billed = 50 GB` on 7-day partitions. |
| Cloud Logging ingestion overrun | Workers log at `WARN` level; attach a Cloud Logging exclusion filter for verbose container stdout. |
| Artifact Registry storage sprawl | Apply AR cleanup policy retaining only the latest **3** image tags. |
| Orphaned persistent disks & snapshots | Auto-delete boot disks with VMs; hourly reaper removes unattached labelled disks. |

---

## 8. Day-85 Decommission Checklist (`mb infra decommission`)

Target date: **`2027-03-11`** (7 days before credit expiry on **`2027-03-18`**; hardcoded in `src/mutantbench/infra/decommission.py`).

- [ ] Delete all Compute Engine VMs, MIGs, instance templates, and persistent disks.
- [ ] Delete Cloud Build triggers and prune Artifact Registry to <= 0.5 GB (Always Free tier).
- [ ] Verify GCS bucket size <= 5 GB in `us-central1` (Always Free tier).
- [ ] Verify BigQuery storage <= 10 GB (Always Free tier).
- [ ] Confirm Cloud Run services/jobs are scale-to-zero and Cloud Scheduler has <= 3 jobs (Always Free tier).
- [ ] Confirm static leaderboard is served from GitHub Pages ($0).
- [ ] Switch monthly dataset refresh to GitHub Actions (free for public repos), using Flash-Lite + Batch API only (~$2/month from the remaining Gemini credit pool).
