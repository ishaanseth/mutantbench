"""MutantBench CLI (`mb`)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import typer

from mutantbench.config import (
    default_repo_root,
    load_budgets_config,
    load_models_config,
    load_pricing_config,
    load_selection_config,
)
from mutantbench.grade.scoring import grade_suite
from mutantbench.infra.decommission import evaluate_decommission_status
from mutantbench.infra.preflight import parse_quota_payloads, run_gcloud_preflight
from mutantbench.llm.client import GeminiClient, OfflineStubClient, StubProfile
from mutantbench.llm.guard import BudgetGuard
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.sampling import sample_mutants
from mutantbench.prompts.builder import PromptSpec, build_prompt, extract_python_code
from mutantbench.sandbox.runner import (
    DockerSandboxRunner,
    LocalSubprocessSandboxRunner,
    SandboxRunner,
)
from mutantbench.select.static_filters import analyze_function, extract_public_signatures

app = typer.Typer(name="mb", help="MutantBench CLI", no_args_is_help=True)
budget_app = typer.Typer(help="Inspect Gemini API spend against budget guardrails.")
infra_app = typer.Typer(help="GCP quota preflight, teardown, and Day-85 decommission.")
app.add_typer(budget_app, name="budget")
app.add_typer(infra_app, name="infra")


def _default_ledger_path() -> Path:
    return default_repo_root() / "data" / "ledger.sqlite3"


@budget_app.command("status")
def budget_status(
    ledger_path: Path | None = typer.Option(None, help="Path to SQLite ledger DB."),
) -> None:
    """Print live Gemini ledger spend vs hard caps and GCP decommission countdown."""
    budgets_cfg = load_budgets_config()
    pricing_cfg = load_pricing_config()
    ledger = SQLiteLedger(ledger_path or _default_ledger_path())
    summary = ledger.summary()
    decomm = evaluate_decommission_status()
    cap = budgets_cfg.gemini.mutantbench_cap_usd
    headroom = round(cap - (summary.spent_usd + summary.in_flight_usd), 6)

    payload = {
        "pricing_as_of": pricing_cfg.as_of,
        "gemini_cap_usd": cap,
        "spent_usd": summary.spent_usd,
        "uncached_spent_usd": summary.uncached_spent_usd,
        "in_flight_usd": summary.in_flight_usd,
        "headroom_usd": headroom,
        "dev_live_spent_usd": summary.dev_live_spent_usd,
        "dev_live_cap_usd": budgets_cfg.gemini.dev_live_cap_usd,
        "total_calls": summary.total_calls,
        "cache_hit_ratio": round(summary.cache_hit_ratio, 4),
        "gcp_decommission_deadline": decomm.decommission_deadline.isoformat(),
        "days_until_decommission": decomm.days_until_deadline,
    }
    typer.echo(json.dumps(payload, indent=2))


@infra_app.command("preflight")
def infra_preflight(
    region: str = typer.Option("us-central1", help="GCP region to inspect."),
    project: str | None = typer.Option(None, help="Optional GCP project ID."),
    region_json: Path | None = typer.Option(
        None, help="Offline JSON fixture for `gcloud compute regions describe`."
    ),
    project_json: Path | None = typer.Option(
        None, help="Offline JSON fixture for `gcloud compute project-info describe`."
    ),
) -> None:
    """Measure regional Spot vCPU quotas and select the worker pool tier."""
    if region_json is not None and project_json is not None:
        snap = parse_quota_payloads(
            json.loads(region_json.read_text(encoding="utf-8")),
            json.loads(project_json.read_text(encoding="utf-8")),
            region=region,
        )
    else:
        try:
            snap = run_gcloud_preflight(region=region, project=project)
        except FileNotFoundError as exc:
            typer.echo(f"ERROR: {exc}", err=True)
            raise typer.Exit(code=1) from exc

    typer.echo(
        json.dumps(
            {
                "region": snap.region,
                "cpus": snap.cpus,
                "preemptible_cpus": snap.preemptible_cpus,
                "c2d_cpus": snap.c2d_cpus,
                "cpus_all_regions": snap.cpus_all_regions,
                "usable_vcpu": snap.usable_vcpu,
                "tier_name": snap.pool_plan.tier_name,
                "backend": snap.pool_plan.backend,
                "instance_count": snap.pool_plan.instance_count,
                "machine_type": snap.pool_plan.machine_type,
                "max_mutants_per_function": snap.pool_plan.max_mutants_per_function,
                "notes": snap.pool_plan.notes,
            },
            indent=2,
        )
    )


@infra_app.command("decommission")
def infra_decommission(
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run", help="Show checklist only."),
) -> None:
    """Print Day-85 decommission deadline (2027-03-11) and Always-Free checklist."""
    status = evaluate_decommission_status()
    typer.echo(
        json.dumps(
            {
                "dry_run": dry_run,
                "credit_start_date": status.credit_start_date.isoformat(),
                "credit_expiry_date": status.credit_expiry_date.isoformat(),
                "decommission_deadline": status.decommission_deadline.isoformat(),
                "days_until_deadline": status.days_until_deadline,
                "days_until_expiry": status.days_until_expiry,
                "action_required_now": status.action_required_now,
                "checklist": status.checklist,
            },
            indent=2,
        )
    )


@app.command("smoke-model")
def smoke_model(
    ledger_path: Path | None = typer.Option(None, help="Path to SQLite ledger DB."),
) -> None:
    """Smoke-test Flash-Lite API access (2.5 -> 3.1 -> 3.5 fallback chain)."""
    pricing = load_pricing_config()
    models = load_models_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(ledger_path or _default_ledger_path())
    guard = BudgetGuard(pricing, budgets, ledger)
    client = GeminiClient(
        pricing_cfg=pricing,
        models_cfg=models,
        budgets_cfg=budgets,
        ledger=ledger,
        guard=guard,
    )
    selected, fallback_errors = client.resolve_flash_lite_model()
    typer.echo(
        json.dumps(
            {
                "selected_flash_lite_model": selected,
                "fallback_errors": fallback_errors,
            },
            indent=2,
        )
    )


@app.command("slice")
def run_vertical_slice(
    live: bool = typer.Option(
        False, "--live/--offline", help="Call live Gemini API (requires GEMINI_API_KEY) or offline."
    ),
    sandbox: str = typer.Option(
        "subprocess", help="Sandbox backend: 'subprocess' (local dev) or 'docker'."
    ),
    profile: str = typer.Option(
        "strong",
        help="Offline stub profile: strong | weak_high_coverage | invalid_mocking.",
    ),
    package_dir: Path | None = typer.Option(None, help="Target Python package directory."),
    module_relpath: str = typer.Option(
        "toy_pkg/intervals.py", help="Target module path relative to package_dir."
    ),
    function_name: str = typer.Option(
        "merge_weighted_intervals", help="Top-level function name to mutate and grade."
    ),
    max_mutants: int = typer.Option(20, help="Maximum sampled mutants for the slice run."),
    ledger_path: Path | None = typer.Option(None, help="Path to SQLite ledger DB."),
) -> None:
    """Run the Day 2-3 local vertical slice end-to-end."""
    repo_root = default_repo_root()
    pkg_dir = package_dir or (repo_root / "tests" / "fixtures" / "toy_pkg")
    module_path = pkg_dir / module_relpath
    source = module_path.read_text(encoding="utf-8")

    pricing = load_pricing_config()
    models = load_models_config()
    budgets = load_budgets_config()
    selection = load_selection_config()
    ledger = SQLiteLedger(ledger_path or _default_ledger_path())
    guard = BudgetGuard(pricing, budgets, ledger)

    metrics = analyze_function(source, function_name, selection.function_filter)
    all_mutants = generate_mutants(source, function_name)
    sampled = sample_mutants(all_mutants, max_mutants=max_mutants, seed=42)

    readme_path = pkg_dir / "README.md"
    readme_text = readme_path.read_text(encoding="utf-8") if readme_path.exists() else ""
    import_path = module_relpath.replace("\\", "/").removesuffix(".py").replace("/", ".")
    prompt = build_prompt(
        PromptSpec(
            package=pkg_dir.name,
            task_id=f"{pkg_dir.name}:{function_name}",
            module_import_path=import_path,
            function_name=function_name,
            readme_excerpt=readme_text,
            public_signatures=extract_public_signatures(source),
            module_source=source,
        )
    )

    if live:
        client = GeminiClient(
            pricing_cfg=pricing,
            models_cfg=models,
            budgets_cfg=budgets,
            ledger=ledger,
            guard=guard,
        )
        active_model, _ = client.resolve_flash_lite_model(run_id="slice-live")
        gen = client.generate_live(
            model=active_model,
            prompt=prompt.full_prompt,
            run_id="slice-live",
            task_id=prompt.task_id,
            purpose="dev",
            allow_dominated_fallback=(active_model == "gemini-3.5-flash-lite"),
        )
    else:
        stub = OfflineStubClient(pricing_cfg=pricing, ledger=ledger)
        stub_profile: StubProfile = (
            profile if profile in ("strong", "weak_high_coverage", "invalid_mocking") else "strong"
        )
        gen = stub.generate_for_toy_pkg(
            profile=stub_profile,
            task_id=prompt.task_id,
            prompt_tokens=prompt.estimated_tokens,
        )

    test_code = extract_python_code(gen.text)
    runner: SandboxRunner = (
        DockerSandboxRunner(image=os.environ.get("MB_RUNNER_IMAGE", "mb-runner-base:latest"))
        if sandbox == "docker"
        else LocalSubprocessSandboxRunner()
    )
    report = grade_suite(
        runner=runner,
        package_dir=pkg_dir,
        module_relpath=module_relpath,
        target_function=function_name,
        start_line=metrics.start_line,
        end_line=metrics.end_line,
        test_code=test_code,
        mutants=sampled,
    )

    typer.echo(
        json.dumps(
            {
                "mode": "live" if live else f"offline:{profile}",
                "sandbox": sandbox,
                "model": gen.model,
                "call_id": gen.call_id,
                "cost_usd": gen.cost_usd,
                "function": {
                    "name": metrics.name,
                    "loc": metrics.loc,
                    "cyclomatic_complexity": metrics.cyclomatic_complexity,
                    "eligible": metrics.eligible,
                },
                "mutants_generated_total": len(all_mutants),
                "mutants_sampled": len(sampled),
                "valid": report.valid,
                "validity_failure": report.validity.failure_reason,
                "line_coverage": report.coverage.line_coverage,
                "branch_coverage": report.coverage.branch_coverage,
                "mutants_killed": report.mutants_killed,
                "mutants_timeout": report.mutants_timeout,
                "mutants_survived": report.mutants_survived,
                "raw_kill_rate": report.raw_kill_rate,
                "coverage_mutation_gap": report.coverage_mutation_gap,
            },
            indent=2,
        )
    )


def main() -> None:
    app()
