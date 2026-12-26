"""MutantBench CLI (`mb`)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import typer

from mutantbench.analysis.pareto import analyze_executions_jsonl
from mutantbench.config import (
    default_repo_root,
    load_budgets_config,
    load_models_config,
    load_pricing_config,
    load_selection_config,
)
from mutantbench.discover.pypi import fetch_pypi_rss_candidates
from mutantbench.discover.screening import SplitName, discover_packages
from mutantbench.discover.snapshot import load_snapshot_manifest, snapshot_packages
from mutantbench.envs.build import generate_cloudbuild_config
from mutantbench.envs.lockgen import env_dir_name, generate_lockfiles_for_snapshots
from mutantbench.export.hf_dataset import export_dataset_release, publish_dataset_to_hf_hub
from mutantbench.export.leaderboard import export_leaderboard_from_analysis
from mutantbench.grade.scoring import grade_suite
from mutantbench.infra.decommission import evaluate_decommission_status
from mutantbench.infra.orchestrator import (
    load_hf_token_in_memory,
    run_delta_models,
    run_full_benchmark,
)
from mutantbench.infra.preflight import parse_quota_payloads, run_gcloud_preflight
from mutantbench.llm.batch import (
    collect_batch_job,
    generate_batch_for_variants,
    submit_batch_jsonl,
)
from mutantbench.llm.client import GeminiClient, OfflineStubClient, StubProfile
from mutantbench.llm.guard import BudgetGuard
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.llm.pilot import run_pilot
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.operators import Mutant
from mutantbench.mutate.sampling import sample_mutants
from mutantbench.obfuscate.variants import build_task_variants, load_task_variants
from mutantbench.prompts.builder import PromptSpec, build_prompt, extract_python_code
from mutantbench.queue.local import LocalQueue
from mutantbench.queue.worker import ExecutionJob, default_poweroff_hook, run_worker_loop
from mutantbench.sandbox.runner import (
    DockerSandboxRunner,
    LocalSubprocessSandboxRunner,
    SandboxRunner,
)
from mutantbench.select.pipeline import select_tasks_from_snapshots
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
    project: str | None = typer.Option("mutantbench-ishaanseth", help="GCP project ID."),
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
                "ssd_total_gb": snap.ssd_total_gb,
                "cpus_all_regions": snap.cpus_all_regions,
                "usable_vcpu": snap.usable_vcpu,
                "tier_name": snap.pool_plan.tier_name,
                "backend": snap.pool_plan.backend,
                "instance_count": snap.pool_plan.instance_count,
                "machine_type": snap.pool_plan.machine_type,
                "recommended_disk_type": snap.recommended_disk_type,
                "recommended_disk_size_gb": snap.recommended_disk_size_gb,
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
    model: str | None = typer.Option(
        None, help="Optional model override for live slice (defaults to active Flash-Lite)."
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
        if model:
            active_model = model
        else:
            active_model, _ = client.resolve_flash_lite_model(run_id="slice-live")
        purpose = "dev" if active_model.endswith("flash-lite") else "pilot"
        gen = client.generate_live(
            model=active_model,
            prompt=prompt.full_prompt,
            run_id="slice-live",
            task_id=prompt.task_id,
            purpose=purpose,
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
    saved_suite_path = repo_root / "data" / "slices" / f"{gen.call_id}_test.py"
    saved_suite_path.parent.mkdir(parents=True, exist_ok=True)
    saved_suite_path.write_text(test_code, encoding="utf-8")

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
                "saved_test_file": str(saved_suite_path),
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


@app.command("discover")
def cmd_discover(
    candidates_file: Path | None = typer.Option(
        None, help="Newline-delimited or JSON list of candidate PyPI package names."
    ),
    from_pypi_rss: bool = typer.Option(
        False, "--from-pypi-rss", help="Fetch newest PyPI package candidates from public RSS ($0)."
    ),
    output: Path = typer.Option(
        Path("data/manifests/packages_P.json"), help="Output package manifest JSON path."
    ),
    split: str = typer.Option("P", help="Dataset split: 'P' (post-cutoff) or 'C' (pre-cutoff)."),
    target_packages: int = typer.Option(10, help="Maximum number of packages to select."),
) -> None:
    """Screen PyPI candidate packages for Split P (> 2026-12-01) or Split C (<= 2024-01-31)."""
    models = load_models_config()
    selection = load_selection_config()
    split_val: SplitName = "C" if split.upper() == "C" else "P"

    if from_pypi_rss:
        candidates = fetch_pypi_rss_candidates()
    elif candidates_file is not None:
        raw_text = candidates_file.read_text(encoding="utf-8").strip()
        if raw_text.startswith("["):
            parsed = json.loads(raw_text)
            candidates = [
                (str(item["package"]), int(item.get("downloads", 0)))
                if isinstance(item, dict)
                else (str(item), 0)
                for item in parsed
            ]
        else:
            candidates = [(ln.strip(), 0) for ln in raw_text.splitlines() if ln.strip()]
    else:
        typer.echo("ERROR: Provide either --candidates-file or --from-pypi-rss.", err=True)
        raise typer.Exit(code=1)

    found = discover_packages(
        candidates,
        split=split_val,
        cutoff_date=models.contamination.cutoff_date,
        pre_cutoff_before=models.contamination.pre_cutoff_before,
        target_packages=target_packages,
        output_path=output,
        target_pythons=tuple(selection.package_selection.supported_python_versions),
    )
    typer.echo(
        json.dumps(
            {
                "split": split_val,
                "selected_count": len(found),
                "output_manifest": str(output),
                "packages": [f"{p.name}=={p.version}" for p in found],
            },
            indent=2,
        )
    )


@app.command("snapshot")
def cmd_snapshot(
    manifest: Path = typer.Option(..., help="Package manifest JSON produced by `mb discover`."),
    output_dir: Path = typer.Option(
        Path("data/snapshots"), help="Directory for verified archives and extracted sources."
    ),
    gcs_bucket: str = typer.Option("mutantbench-artifacts", help="Target GCS bucket name."),
    local_archive_dir: Path | None = typer.Option(
        None, help="Optional local sdist cache directory for offline runs."
    ),
) -> None:
    """Download/verify sdist SHA-256, safely extract, and gate on shipped tests."""
    snaps = snapshot_packages(
        manifest,
        output_dir,
        gcs_bucket=gcs_bucket,
        local_archive_dir=local_archive_dir,
    )
    typer.echo(
        json.dumps(
            {
                "snapshotted_count": len(snaps),
                "snapshot_manifest": str(output_dir / "snapshot_manifest.json"),
                "packages": [f"{s.name}=={s.version}" for s in snaps],
            },
            indent=2,
        )
    )


@app.command("build-envs")
def cmd_build_envs(
    snapshot_manifest: Path = typer.Option(..., help="Snapshot manifest JSON from `mb snapshot`."),
    locks_dir: Path = typer.Option(
        Path("data/envs/locks"), help="Output directory for hash-pinned package lockfiles."
    ),
    project_id: str = typer.Option("mutantbench-ishaanseth", help="GCP project ID for image URIs."),
    dataset_version: str = typer.Option("v0.1-d5", help="Tag for layered mb-envs image."),
    cloudbuild_out: Path = typer.Option(
        Path("data/envs/cloudbuild.envs.yaml"), help="Generated Cloud Build config path."
    ),
    offline_sdist: bool = typer.Option(
        True, "--offline-sdist/--compile-online", help="Use verified sdist SHA-256 or uv compile."
    ),
) -> None:
    """Generate hash-pinned lockfiles and Cloud Build config for layered mb-envs image."""
    locked = generate_lockfiles_for_snapshots(
        snapshot_manifest, locks_dir, offline_sdist=offline_sdist
    )
    plan = generate_cloudbuild_config(
        project_id=project_id,
        dataset_version=dataset_version,
        output_path=cloudbuild_out,
        locks_rel_dir=locks_dir.as_posix(),
    )
    typer.echo(
        json.dumps(
            {
                "locked_envs": len(locked),
                "locks_manifest": str(locks_dir / "manifest.json"),
                "cloudbuild_config": str(plan.config_path),
                "envs_image_uri": plan.envs_image_uri,
                "worker_image_uri": plan.worker_image_uri,
                "submit_command": plan.submit_command,
            },
            indent=2,
        )
    )


@app.command("select")
def cmd_select(
    snapshot_manifest: Path = typer.Option(..., help="Snapshot manifest JSON from `mb snapshot`."),
    output_dir: Path = typer.Option(
        Path("data/selected"), help="Output directory for tasks_manifest.json and mutants.jsonl."
    ),
    sandbox: str = typer.Option("subprocess", help="Sandbox backend: 'subprocess' or 'docker'."),
    workers: int = typer.Option(1, help="Parallel worker threads (use 6 on c2d-highcpu-8 Spot)."),
) -> None:
    """Run AST filter, single-pass reference coverage, and mutant generation across snapshots."""
    selection = load_selection_config()
    runner: SandboxRunner = (
        DockerSandboxRunner(image=os.environ.get("MB_RUNNER_IMAGE", "mb-runner-base:latest"))
        if sandbox == "docker"
        else LocalSubprocessSandboxRunner()
    )
    tasks, mutant_count = select_tasks_from_snapshots(
        snapshot_manifest,
        output_dir,
        filter_cfg=selection.function_filter,
        runner=runner,
        workers=workers,
    )
    typer.echo(
        json.dumps(
            {
                "selected_tasks": len(tasks),
                "mutants_written": mutant_count,
                "tasks_manifest": str(output_dir / "tasks_manifest.json"),
                "mutants_jsonl": str(output_dir / "mutants.jsonl"),
            },
            indent=2,
        )
    )


@app.command("variants")
def cmd_variants(
    tasks_manifest: Path = typer.Option(..., help="tasks_manifest.json from `mb select`."),
    snapshot_manifest: Path = typer.Option(..., help="snapshot_manifest.json from `mb snapshot`."),
    output_dir: Path = typer.Option(
        Path("data/variants"), help="Output directory for task_variants.json and mutants."
    ),
    max_obfuscated_per_split: int = typer.Option(100, help="Split O tasks per split (P/C)."),
) -> None:
    """Build original + Split O obfuscated task variants with 1:1 mutant parity."""
    selection = load_selection_config()
    variants, mutants_written = build_task_variants(
        tasks_manifest,
        snapshot_manifest,
        output_dir,
        max_obfuscated_per_split=max_obfuscated_per_split,
        max_mutants=selection.function_filter.max_mutants,
    )
    typer.echo(
        json.dumps(
            {
                "variants_total": len(variants),
                "obfuscated_count": sum(1 for v in variants if v.obfuscated),
                "mutants_written": mutants_written,
                "variants_manifest": str(output_dir / "task_variants.json"),
            },
            indent=2,
        )
    )


@app.command("pilot")
def cmd_pilot(
    variants_manifest: Path = typer.Option(..., help="task_variants.json from `mb variants`."),
    snapshot_manifest: Path = typer.Option(..., help="snapshot_manifest.json from `mb snapshot`."),
    output_dir: Path = typer.Option(
        Path("data/pilot"), help="Output directory for pilot_calibration.json and generations."
    ),
    live: bool = typer.Option(
        False, "--live/--offline", help="Run live Gemini pilot (<=20/model) or offline stub."
    ),
    max_tasks_per_model: int = typer.Option(20, help="Pilot tasks per model (R1 cap <= 20)."),
    models: str = typer.Option(
        "gemini-3.1-flash-lite,gemini-3.8-flash,gemini-4-hydrogen,gemini-4-neon",
        help="Comma-separated model IDs.",
    ),
    ledger_path: Path | None = typer.Option(None, help="Path to SQLite ledger DB."),
) -> None:
    """Calibrate p95 thinking/output tokens, cache hit ratio, and parser across models."""
    pricing = load_pricing_config()
    models_cfg = load_models_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(ledger_path or _default_ledger_path())
    guard = BudgetGuard(pricing, budgets, ledger)
    model_list = [m.strip() for m in models.split(",") if m.strip()]

    calibs = run_pilot(
        variants_manifest,
        snapshot_manifest,
        output_dir,
        models=model_list,
        live=live,
        ledger=ledger,
        pricing_cfg=pricing,
        models_cfg=models_cfg,
        budgets_cfg=budgets,
        guard=guard,
        max_tasks_per_model=max_tasks_per_model,
    )
    typer.echo(
        json.dumps(
            {
                "mode": "live" if live else "offline",
                "calibration_path": str(output_dir / "pilot_calibration.json"),
                "models": [
                    {
                        "model": c.model,
                        "tasks_run": c.tasks_run,
                        "parse_success_rate": c.parse_success_rate,
                        "p95_output_tokens": c.p95_output_tokens,
                        "cache_hit_ratio": c.cache_hit_ratio,
                        "total_cost_usd": c.total_cost_usd,
                    }
                    for c in calibs
                ],
            },
            indent=2,
        )
    )


@app.command("execute")
def cmd_execute(
    generations_jsonl: Path = typer.Option(..., help="generations.jsonl to grade."),
    variants_manifest: Path = typer.Option(..., help="task_variants.json from `mb variants`."),
    variant_mutants_jsonl: Path = typer.Option(
        ..., help="variant_mutants.jsonl from `mb variants`."
    ),
    snapshot_manifest: Path = typer.Option(..., help="snapshot_manifest.json from `mb snapshot`."),
    output_dir: Path = typer.Option(
        Path("data/results"), help="Output directory for BigQuery-ready JSONL shards."
    ),
    sandbox: str = typer.Option("subprocess", help="Sandbox backend: 'subprocess' or 'docker'."),
    workers: int = typer.Option(1, help="Parallel worker threads (use 6 on c2d-highcpu-8 Spot)."),
    poweroff_on_idle: bool = typer.Option(
        False, "--poweroff-on-idle/--no-poweroff-on-idle", help="Run sudo poweroff on Spot VM idle."
    ),
) -> None:
    """Execute generated suites inside sandboxes and emit BigQuery-ready JSONL shards."""
    variants_by_id = {v.variant_id: v for v in load_task_variants(variants_manifest)}
    snaps = {
        (s.name, s.version): Path(s.extracted_dir)
        for s in load_snapshot_manifest(snapshot_manifest)
    }
    mutants_by_vid: dict[str, list[Mutant]] = {}
    for line in variant_mutants_jsonl.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        v = variants_by_id.get(rec["variant_id"])
        fn_name = v.function_name if v is not None else ""
        mutants_by_vid.setdefault(rec["variant_id"], []).append(
            Mutant(
                mutant_id=rec["mutant_id"],
                function_name=fn_name,
                operator=rec["operator"],
                line=int(rec["line"]),
                description=rec["description"],
                mutated_source=rec["mutated_source"],
            )
        )

    queue: LocalQueue[ExecutionJob] = LocalQueue()
    for line in generations_jsonl.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        gen = json.loads(line)
        variant = variants_by_id.get(gen["variant_id"])
        if variant is None:
            continue
        pkg_root = snaps.get((variant.package, variant.version))
        if pkg_root is None:
            continue
        queue.push(
            ExecutionJob(
                generation_id=gen["generation_id"],
                variant_id=variant.variant_id,
                task_id=variant.task_id,
                model=gen["model"],
                package_dir=pkg_root,
                module_relpath=variant.module_relpath,
                function_name=variant.function_name,
                start_line=variant.start_line,
                end_line=variant.end_line,
                test_code=gen["test_code"],
                mutants=mutants_by_vid.get(variant.variant_id, []),
                unmutated_module_source=variant.module_source,
                original_function_name=variant.original_function_name,
                env_name=env_dir_name(variant.package, variant.version),
            )
        )

    runner: SandboxRunner = (
        DockerSandboxRunner(image=os.environ.get("MB_RUNNER_IMAGE", "mb-runner-base:latest"))
        if sandbox == "docker"
        else LocalSubprocessSandboxRunner()
    )
    summary = run_worker_loop(
        queue,
        runner,
        output_dir,
        idle_threshold_seconds=0 if not poweroff_on_idle else 600,
        poll_interval_seconds=1.0,
        shutdown_hook=default_poweroff_hook if poweroff_on_idle else None,
        workers=workers,
    )
    typer.echo(
        json.dumps(
            {
                "jobs_processed": summary.jobs_processed,
                "stopped_reason": summary.stopped_reason,
                "executions_jsonl": str(summary.executions_jsonl),
                "mutant_results_jsonl": str(summary.mutant_results_jsonl),
            },
            indent=2,
        )
    )


@app.command("generate")
def cmd_generate(
    variants_manifest: Path = typer.Option(..., help="task_variants.json from `mb variants`."),
    snapshot_manifest: Path = typer.Option(..., help="snapshot_manifest.json from `mb snapshot`."),
    model: str = typer.Option("gemini-3.1-flash-lite", help="Target Gemini model ID."),
    split: str = typer.Option("P", help="Split filter: P | C | O | ALL | PANEL."),
    output_dir: Path = typer.Option(Path("data/batches"), help="Output dir for Batch JSONL."),
    pilot_calibration: Path | None = typer.Option(
        None, help="Optional pilot_calibration.json for p95 output token estimate."
    ),
    samples_k: int | None = typer.Option(
        None, help="Override samples per variant (defaults to models.yaml for PANEL, else 1)."
    ),
    max_variants: int | None = typer.Option(
        None, help="Optional deterministic package-stratified variant cap."
    ),
    allow_repriced: bool = typer.Option(
        False, "--allow-repriced", help="Override R3 repricing guard after 2027-01-01."
    ),
    ledger_path: Path | None = typer.Option(None, help="Path to SQLite ledger DB."),
) -> None:
    """Prepare a prefix-ordered, budget-guarded Batch API JSONL file for (model, split)."""
    pricing = load_pricing_config()
    models_cfg = load_models_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(ledger_path or _default_ledger_path())
    guard = BudgetGuard(pricing, budgets, ledger)

    batch = generate_batch_for_variants(
        variants_manifest,
        snapshot_manifest,
        output_dir,
        model=model,
        split=split,
        guard=guard,
        models_cfg=models_cfg,
        pilot_calibration_path=pilot_calibration,
        samples_k=samples_k,
        max_variants=max_variants,
        allow_repriced=allow_repriced,
    )
    typer.echo(
        json.dumps(
            {
                "model": batch.model,
                "split": batch.split,
                "jsonl_path": str(batch.jsonl_path),
                "requests": batch.projection.n_requests,
                "projected_usd": batch.projection.projected_usd,
                "remaining_after_usd": batch.projection.remaining_after_usd,
            },
            indent=2,
        )
    )


@app.command("batch-submit")
def cmd_batch_submit(
    jsonl_path: Path = typer.Option(..., help="Batch JSONL path from `mb generate`."),
    model: str = typer.Option(..., help="Target Gemini model ID."),
    split: str = typer.Option("PANEL", help="Split label for ledger and display name."),
    projected_usd: float = typer.Option(..., help="Projected batch USD from `mb generate`."),
    jobs_manifest: Path = typer.Option(
        Path("data/batches/submitted_jobs.json"), help="Submitted batch jobs manifest JSON."
    ),
    allow_repriced: bool = typer.Option(
        False, "--allow-repriced", help="Override R3 repricing guard after 2027-01-01."
    ),
    ledger_path: Path | None = typer.Option(None, help="Path to SQLite ledger DB."),
) -> None:
    """Upload Batch JSONL via Gemini Files API and submit a budget-guarded Batch API job."""
    pricing = load_pricing_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(ledger_path or _default_ledger_path())
    guard = BudgetGuard(pricing, budgets, ledger)

    rec = submit_batch_jsonl(
        jsonl_path=jsonl_path,
        model=model,
        split=split,
        projected_usd=projected_usd,
        guard=guard,
        ledger=ledger,
        jobs_manifest_path=jobs_manifest,
        allow_repriced=allow_repriced,
    )
    typer.echo(
        json.dumps(
            {
                "job_name": rec.job_name,
                "call_id": rec.call_id,
                "model": rec.model,
                "split": rec.split,
                "n_requests": rec.n_requests,
                "projected_usd": rec.projected_usd,
            },
            indent=2,
        )
    )


@app.command("batch-collect")
def cmd_batch_collect(
    job_name: str = typer.Option(..., help="Gemini Batch job resource name (`batches/...`)."),
    model: str = typer.Option(..., help="Model ID for exact Batch pricing calculation."),
    output_generations: Path = typer.Option(
        Path("data/batches/generations.jsonl"), help="Destination generations.jsonl path."
    ),
    reservation_call_id: str | None = typer.Option(
        None, help="Optional reservation call_id from `mb batch-submit` to release."
    ),
    wait: bool = typer.Option(
        False, "--wait/--no-wait", help="Poll until batch reaches terminal state."
    ),
    poll_interval: float = typer.Option(30.0, help="Polling interval in seconds when --wait."),
    ledger_path: Path | None = typer.Option(None, help="Path to SQLite ledger DB."),
) -> None:
    """Poll a Gemini Batch job (with R3 cancel guard) and append outputs to generations.jsonl."""
    pricing = load_pricing_config()
    budgets = load_budgets_config()
    ledger = SQLiteLedger(ledger_path or _default_ledger_path())
    guard = BudgetGuard(pricing, budgets, ledger)

    res = collect_batch_job(
        job_name=job_name,
        model=model,
        reservation_call_id=reservation_call_id,
        output_generations_jsonl=output_generations,
        pricing_cfg=pricing,
        guard=guard,
        ledger=ledger,
        wait=wait,
        poll_interval_seconds=poll_interval,
    )
    typer.echo(
        json.dumps(
            {
                "job_name": res.job_name,
                "model": res.model,
                "state": res.state,
                "responses_written": res.responses_written,
                "errors_count": res.errors_count,
                "total_cost_usd": res.total_cost_usd,
                "cache_hit_ratio": res.cache_hit_ratio,
                "generations_jsonl": str(res.generations_jsonl),
            },
            indent=2,
        )
    )


@app.command("analyze")
def cmd_analyze(
    executions_jsonl: Path = typer.Option(..., help="executions.jsonl from `mb execute`."),
    output_report: Path = typer.Option(
        Path("data/analysis/analysis_report.json"), help="Output analysis report JSON path."
    ),
    generations_jsonl: Path | None = typer.Option(
        None, help="Optional generations.jsonl for per-model costs and variant_id resolution."
    ),
    variants_manifest: Path | None = typer.Option(
        None, help="Optional task_variants.json for contamination DiD, CS, and router eval."
    ),
    mutant_results_jsonl: Path | None = typer.Option(
        None, help="Optional mutant_results.jsonl for per-operator kill rate breakdown."
    ),
) -> None:
    """Compute clustered CIs, coverage gap, contamination DiD, sequential CS, router, & Pareto."""
    report = analyze_executions_jsonl(
        executions_jsonl,
        output_report,
        generations_jsonl_path=generations_jsonl,
        variants_manifest_path=variants_manifest,
        mutant_results_jsonl_path=mutant_results_jsonl,
    )
    typer.echo(json.dumps(report, indent=2))


@app.command("export")
def cmd_export(
    analysis_report: Path = typer.Option(..., help="analysis_report.json from `mb analyze`."),
    variants_manifest: Path = typer.Option(..., help="task_variants.json from `mb variants`."),
    executions_jsonl: Path = typer.Option(..., help="executions.jsonl from `mb execute`."),
    site_dir: Path = typer.Option(Path("site"), help="Static GitHub Pages site directory."),
    release_dir: Path = typer.Option(
        Path("data/release"), help="Output directory for Hugging Face JSONL/Parquet release."
    ),
) -> None:
    """Export static site/leaderboard.json and Hugging Face dataset release files."""
    n_rows = export_leaderboard_from_analysis(analysis_report, site_dir / "leaderboard.json")
    release_files = export_dataset_release(
        variants_path=variants_manifest,
        executions_jsonl_path=executions_jsonl,
        release_dir=release_dir,
    )
    typer.echo(
        json.dumps(
            {
                "leaderboard_rows": n_rows,
                "leaderboard_path": str(site_dir / "leaderboard.json"),
                "release_files": release_files,
            },
            indent=2,
        )
    )


@app.command("run-full")
def cmd_run_full(
    stage: str = typer.Option("all", help="Stage(s) to execute: all, or comma-separated 1..6."),
    project_id: str = typer.Option("mutantbench-ishaanseth", help="Target GCP project ID."),
    region: str = typer.Option("us-central1", help="GCP region."),
    zone: str = typer.Option("us-central1-a", help="Primary Spot VM zone."),
    dataset_version: str = typer.Option("v1", help="Dataset / image version tag."),
    target_p: int = typer.Option(30, help="Target post-cutoff Split P package count."),
    target_c: int = typer.Option(12, help="Target pre-cutoff Split C package count."),
    spot_workers: int = typer.Option(6, help="Parallel sandbox workers on c2d-highcpu-8 Spot VM."),
) -> None:
    """Orchestrate MutantBench Stages 1-6 remotely on GCP from Windows, Linux, or macOS."""
    res = run_full_benchmark(
        stage=stage,
        project_id=project_id,
        region=region,
        zone=zone,
        dataset_version=dataset_version,
        target_p=target_p,
        target_c=target_c,
        spot_workers=spot_workers,
    )
    typer.echo(json.dumps(res, indent=2))


@app.command("run-delta")
def cmd_run_delta(
    models: str = typer.Option(
        "gemini-3.5-flash-lite,gemini-3.6-flash,gemini-3.7-flash",
        help="Comma-separated model IDs to batch-generate, Spot-grade, BQ-append, and re-analyze.",
    ),
    delta_tag: str = typer.Option("v11", help="Delta run tag (e.g. v11)."),
    project_id: str = typer.Option("mutantbench-ishaanseth", help="Target GCP project ID."),
    region: str = typer.Option("us-central1", help="GCP region."),
    zone: str = typer.Option("us-central1-a", help="Primary Spot VM zone."),
    base_image_version: str = typer.Option("v1", help="Artifact Registry mb-envs/mb-worker tag."),
    spot_workers: int = typer.Option(6, help="Parallel sandbox workers on Spot VM."),
    machine_type: str | None = typer.Option(
        None, help="Optional GCE Spot machine type override (e.g. c2d-highcpu-32)."
    ),
    batch_only: bool = typer.Option(
        False, "--batch-only", help="Run Batch API generation only without launching Spot grading."
    ),
) -> None:
    """Incrementally benchmark additional Gemini models, append to BQ, and refresh exports."""
    model_list = [m.strip() for m in models.split(",") if m.strip()]
    res = run_delta_models(
        models=model_list,
        delta_tag=delta_tag,
        project_id=project_id,
        region=region,
        zone=zone,
        base_image_version=base_image_version,
        spot_workers=spot_workers,
        machine_type=machine_type,
        batch_only=batch_only,
    )
    typer.echo(json.dumps(res, indent=2))


@app.command("publish-hf")
def cmd_publish_hf(
    repo_id: str = typer.Option("ishaanseth/mutantbench", help="Target Hugging Face dataset repo."),
    release_dir: Path = typer.Option(
        Path("data/release"), help="Directory containing variants.parquet and executions.parquet."
    ),
    analysis_report: Path = typer.Option(
        Path("data/analysis/analysis_report.json"), help="Analysis report JSON for Dataset Card."
    ),
    leaderboard_json: Path = typer.Option(
        Path("site/leaderboard.json"), help="Static leaderboard JSON to bundle alongside Parquet."
    ),
    project_id: str = typer.Option(
        "mutantbench-ishaanseth", help="GCP project hosting Secret Manager HF token."
    ),
    secret_name: str = typer.Option(
        "mutantbench-hf-token", help="GCP Secret Manager secret name for HF write token."
    ),
    commit_message: str = typer.Option(
        "Publish MutantBench v1.1.0 dataset (8 Gemini models)",
        help="Hugging Face Hub commit message.",
    ),
) -> None:
    """Publish Parquet dataset splits and Dataset Card to Hugging Face Hub."""
    tok = load_hf_token_in_memory(project_id=project_id, secret_name=secret_name)
    url = publish_dataset_to_hf_hub(
        repo_id=repo_id,
        release_dir=release_dir,
        analysis_report_path=analysis_report,
        site_leaderboard_path=leaderboard_json,
        hf_token=tok,
        commit_message=commit_message,
    )
    typer.echo(json.dumps({"dataset_url": url, "repo_id": repo_id}, indent=2))


def main() -> None:
    app()
