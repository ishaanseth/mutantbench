# MutantBench

Contamination-controlled benchmark for grading LLM-written Python unit tests by function-scoped **mutation kill rate** inside sandboxed containers.

- **Architecture:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Cost & Quota Guardrails:** [COST_GUARDRAILS.md](COST_GUARDRAILS.md)
- **Repository:** `ishaanseth/mutantbench` (`Apache-2.0`)

## Why MutantBench?

Line coverage is easy to game: a test suite can execute 95% of lines with weak assertions and catch fewer than half of real bugs. MutantBench evaluates generated test suites against deterministic, function-scoped `libcst` mutants inside `--network=none --read-only` sandboxes, and isolates memorization via:

- **Split P (Post-Cutoff):** PyPI packages first released after `2026-12-01` (conservative boundary across the Gemini 2.5 / 3.1 / 3.8 / 4 panel).
- **Split C (Pre-Cutoff Control):** Popular packages from versions `<= 2024-01-31`.
- **Split O (Obfuscated):** `libcst` identifier-renamed and docstring-stripped variants mapped 1:1 to original mutant sites for difference-in-differences contamination measurement.

## Quickstart

```bash
uv sync
uv run pytest -v
uv run mb slice --offline
uv run mb budget status
uv run mb infra decommission --dry-run
```

To run the live Flash-Lite smoke test (tries `gemini-2.5-flash-lite` -> `gemini-3.1-flash-lite` -> `gemini-3.5-flash-lite`) and live vertical slice:

```bash
export GEMINI_API_KEY="your-key"
uv run mb smoke-model
uv run mb slice --live
```

## Guardrails Before Any Cloud Spend

1. Deploy `infra/terraform/` budget alerts ($100 target, 50% Stage 1 soft-stop, 75% Stage 2 billing unlink) **before** launching any GCP compute.
2. Run `scripts/preflight_quota.sh` or `mb infra preflight` to size the Spot VM worker pool from real regional vCPU quotas.
3. Decommission all non-Always-Free resources by **`2027-03-11`** (7 days before the `2027-03-18` credit expiry).
