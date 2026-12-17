"""MutantBench CLI (`mb`)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from mutantbench.config import (
    default_repo_root,
    load_budgets_config,
    load_pricing_config,
)
from mutantbench.infra.decommission import evaluate_decommission_status
from mutantbench.infra.preflight import parse_quota_payloads, run_gcloud_preflight
from mutantbench.llm.ledger import SQLiteLedger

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


def main() -> None:
    app()
