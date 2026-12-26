"""Cross-platform (Windows/Linux/macOS) GCP end-to-end MutantBench orchestrator."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any

from mutantbench.analysis.pareto import analyze_executions_jsonl
from mutantbench.config import (
    base_model_id,
    default_repo_root,
    load_budgets_config,
    load_models_config,
    load_pricing_config,
    load_selection_config,
)
from mutantbench.discover.bq_downloads import BigQueryGuardError
from mutantbench.discover.screening import discover_packages
from mutantbench.discover.snapshot import load_snapshot_manifest, snapshot_packages
from mutantbench.envs.build import generate_cloudbuild_config
from mutantbench.envs.lockgen import generate_lockfiles_for_snapshots
from mutantbench.export.hf_dataset import export_dataset_release
from mutantbench.export.leaderboard import export_leaderboard_from_analysis
from mutantbench.infra.preflight import (
    DEFAULT_PROJECT_ID,
    DEFAULT_REGION,
    DEFAULT_ZONE,
    resolve_gcp_binary,
)
from mutantbench.llm.batch import (
    collect_batch_job,
    generate_batch_for_variants,
    submit_batch_jsonl,
)
from mutantbench.llm.guard import BudgetGuard
from mutantbench.llm.ledger import SQLiteLedger
from mutantbench.llm.pilot import run_pilot
from mutantbench.store.bq import load_jsonl_to_bigquery

DEFAULT_BQ_METADATA_MAX_BYTES = 15_000_000_000  # 15 GB hard dry-run & billing cap ($0 free tier)
FALLBACK_ZONES = ("us-central1-a", "us-central1-b", "us-central1-c", "us-central1-f")


def _log(msg: str) -> None:
    print(f"[mb-orchestrator] {msg}", flush=True)


def load_gemini_api_key_in_memory(
    project_id: str = DEFAULT_PROJECT_ID,
    secret_name: str = "mutantbench-gemini-api-key",
) -> int:
    """Load GEMINI_API_KEY into process memory from Secret Manager; never print or write it."""
    existing = os.environ.get("GEMINI_API_KEY", "").strip()
    if existing:
        os.environ["GEMINI_API_KEY"] = existing
        _log(f"Using existing in-memory GEMINI_API_KEY ({len(existing)} chars).")
        return len(existing)

    gcloud_bin = resolve_gcp_binary("gcloud")
    proc = subprocess.run(
        [
            gcloud_bin,
            "secrets",
            "versions",
            "access",
            "latest",
            f"--secret={secret_name}",
            f"--project={project_id}",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    key = proc.stdout.strip()
    if not key:
        raise RuntimeError(
            f"Secret '{secret_name}' in project '{project_id}' returned an empty payload."
        )
    os.environ["GEMINI_API_KEY"] = key
    _log(f"Loaded GEMINI_API_KEY into memory from Secret Manager ({len(key)} chars).")
    return len(key)


def load_hf_token_in_memory(
    project_id: str = DEFAULT_PROJECT_ID,
    secret_name: str = "mutantbench-hf-token",
) -> str:
    """Load HF_TOKEN into memory from Secret Manager; never print, log, or write to disk."""
    existing = os.environ.get("HF_TOKEN", "").strip()
    if existing:
        return existing

    gcloud_bin = resolve_gcp_binary("gcloud")
    proc = subprocess.run(
        [
            gcloud_bin,
            "secrets",
            "versions",
            "access",
            "latest",
            f"--secret={secret_name}",
            f"--project={project_id}",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    tok = proc.stdout.strip()
    if not tok:
        raise RuntimeError(
            f"Secret '{secret_name}' in project '{project_id}' returned an empty payload."
        )
    _log(f"Loaded Hugging Face token into memory from Secret Manager ({len(tok)} chars).")
    return tok


def _check_gcs_lock(project_id: str, bucket_name: str) -> None:
    from google.cloud import storage  # type: ignore[import-untyped]

    client = storage.Client(project=project_id)
    if client.bucket(bucket_name).blob("control/LOCKED").exists():
        raise RuntimeError(
            f"Control lock gs://{bucket_name}/control/LOCKED is present. Aborting immediately."
        )


def verify_zero_idle_vms_and_disks(
    project_id: str = DEFAULT_PROJECT_ID,
    *,
    cleanup_stopping: bool = True,
) -> dict[str, int]:
    """Delete any lingering mutantbench Spot VMs/unattached disks and verify $0/hr idle state."""
    gcloud_bin = resolve_gcp_binary("gcloud")
    vm_proc = subprocess.run(
        [
            gcloud_bin,
            "compute",
            "instances",
            "list",
            f"--project={project_id}",
            "--filter=labels.app=mutantbench",
            "--format=json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    vms: list[dict[str, Any]] = json.loads(vm_proc.stdout or "[]")
    if vms and cleanup_stopping:
        for vm in vms:
            name = str(vm["name"])
            zone_uri = str(vm["zone"])
            zone_name = zone_uri.rsplit("/", 1)[-1]
            _log(f"Cleaning up lingering Spot VM {name} in {zone_name} (status={vm.get('status')})")
            subprocess.run(
                [
                    gcloud_bin,
                    "compute",
                    "instances",
                    "delete",
                    name,
                    f"--project={project_id}",
                    f"--zone={zone_name}",
                    "--quiet",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        vm_proc = subprocess.run(
            [
                gcloud_bin,
                "compute",
                "instances",
                "list",
                f"--project={project_id}",
                "--filter=labels.app=mutantbench",
                "--format=json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        vms = json.loads(vm_proc.stdout or "[]")

    disk_proc = subprocess.run(
        [
            gcloud_bin,
            "compute",
            "disks",
            "list",
            f"--project={project_id}",
            "--filter=name~'^mb-spot-'",
            "--format=json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    disks: list[dict[str, Any]] = json.loads(disk_proc.stdout or "[]")
    if disks and cleanup_stopping:
        for d in disks:
            if not d.get("users"):
                d_name = str(d["name"])
                d_zone = str(d["zone"]).rsplit("/", 1)[-1]
                _log(f"Deleting unattached disk {d_name} in {d_zone}...")
                subprocess.run(
                    [
                        gcloud_bin,
                        "compute",
                        "disks",
                        "delete",
                        d_name,
                        f"--project={project_id}",
                        f"--zone={d_zone}",
                        "--quiet",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
        disk_proc = subprocess.run(
            [
                gcloud_bin,
                "compute",
                "disks",
                "list",
                f"--project={project_id}",
                "--filter=name~'^mb-spot-'",
                "--format=json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        disks = json.loads(disk_proc.stdout or "[]")

    _log(f"Verified idle compute: {len(vms)} VMs, {len(disks)} mb-spot disks ($0.00/hr idle).")
    if vms or disks:
        raise RuntimeError(
            f"Expected 0 idle mutantbench resources, found {len(vms)} VMs and {len(disks)} disks."
        )
    return {"vms": len(vms), "disks": len(disks)}


def _preflight_local_gcp(project_id: str, bucket_name: str) -> None:
    gcloud_bin = resolve_gcp_binary("gcloud")
    bq_bin = resolve_gcp_binary("bq")

    proj_proc = subprocess.run(
        [gcloud_bin, "config", "get-value", "project"],
        capture_output=True,
        text=True,
        check=True,
    )
    active_proj = proj_proc.stdout.strip()
    if active_proj != project_id:
        raise RuntimeError(
            f"Active gcloud project is '{active_proj}', expected '{project_id}'. "
            f"Run: gcloud config set project {project_id}"
        )

    bq_proc = subprocess.run([bq_bin, "version"], capture_output=True, text=True, check=True)
    _log(f"Verified gcloud project={active_proj} | {bq_proc.stdout.strip().splitlines()[0]}")
    _check_gcs_lock(project_id, bucket_name)
    verify_zero_idle_vms_and_disks(project_id, cleanup_stopping=True)


def _create_posix_tar_gz(
    archive_path: Path,
    repo_root: Path,
    rel_paths: list[str],
    *,
    remap: dict[str, str] | None = None,
) -> None:
    """Build a .tar.gz archive with POSIX forward-slash member names from Windows or Linux."""
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    path_map = remap or {}
    with tarfile.open(archive_path, "w:gz") as tf:
        for rel in rel_paths:
            full = repo_root / rel
            if not full.exists():
                raise FileNotFoundError(f"Missing path for Spot bundle: {full}")
            if full.is_file():
                arc_name = path_map.get(rel, Path(rel).as_posix())
                tf.add(full, arcname=arc_name)
            else:
                for item in sorted(full.rglob("*")):
                    if "__pycache__" in item.parts or item.suffix == ".pyc":
                        continue
                    arc = item.relative_to(repo_root).as_posix()
                    tf.add(item, arcname=arc, recursive=False)


def _safe_extract_tar_gz(archive_path: Path, dest_root: Path) -> None:
    dest_resolved = dest_root.resolve()
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if member.issym() or member.islnk():
                continue
            target = (dest_resolved / member.name).resolve()
            if dest_resolved != target and dest_resolved not in target.parents:
                raise ValueError(f"Unsafe archive member path: {member.name}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    with extracted, target.open("wb") as out:
                        out.write(extracted.read())


def _write_lf_startup_script(source_path: Path, dest_path: Path) -> Path:
    """Write a verified LF-only copy of startup script so Windows CRLF never breaks COS boot."""
    text = source_path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    raw = text.encode("utf-8")
    if b"\r" in raw:
        raise ValueError("CR byte detected in LF-normalized startup script")
    dest_path.write_bytes(raw)
    return dest_path


def _run_spot_job(
    *,
    repo_root: Path,
    project_id: str,
    region: str,
    zone: str,
    bucket_name: str,
    dataset_version: str,
    job_id: str,
    job_mode: str,
    input_tar: Path,
    spot_workers: int,
    extract_root: Path | None = None,
    machine_type: str | None = None,
) -> dict[str, Any]:
    from google.cloud import storage  # type: ignore[import-untyped]

    gcloud_bin = resolve_gcp_binary("gcloud")
    gcs = storage.Client(project=project_id)
    bucket = gcs.bucket(bucket_name)

    _log(f"Uploading {input_tar.name} -> gs://{bucket_name}/jobs/{job_id}/input.tar.gz ...")
    bucket.blob(f"jobs/{job_id}/input.tar.gz").upload_from_filename(str(input_tar), timeout=600)
    done_blob = bucket.blob(f"jobs/{job_id}/DONE.json")
    if done_blob.exists():
        done_blob.delete()

    tmpl_proc = subprocess.run(
        [
            gcloud_bin,
            "compute",
            "instance-templates",
            "list",
            f"--project={project_id}",
            "--filter=name~'^mb-worker-tmpl-'",
            "--sort-by=~creationTimestamp",
            "--limit=1",
            "--format=value(name)",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    template_name = tmpl_proc.stdout.strip().splitlines()[0]
    if not template_name:
        raise RuntimeError(f"No mb-worker-tmpl-* instance template found in {project_id}.")

    zones_to_try = [zone] + [z for z in FALLBACK_ZONES if z != zone]
    done_payload: dict[str, Any] | None = None
    job_dir = repo_root / "data" / "jobs" / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mb-startup-") as tmp_dir:
        lf_script = _write_lf_startup_script(
            repo_root / "scripts" / "spot_worker_startup.sh",
            Path(tmp_dir) / "spot_worker_startup_lf.sh",
        )
        for attempt, cur_zone in enumerate(zones_to_try[:3], start=1):
            _check_gcs_lock(project_id, bucket_name)
            verify_zero_idle_vms_and_disks(project_id, cleanup_stopping=True)
            vm_name = f"mb-spot-{job_id}"
            meta_str = (
                f"mb_bucket={bucket_name},mb_job_id={job_id},mb_job_mode={job_mode},"
                f"mb_project_id={project_id},mb_region={region},"
                f"mb_dataset_version={dataset_version},mb_workers={spot_workers}"
            )
            eff_machine = machine_type or "c2d-highcpu-8"
            _log(
                f"Launching 1 x {eff_machine} Spot VM '{vm_name}' in {cur_zone} "
                f"(attempt {attempt}/3, workers={spot_workers})..."
            )
            create_cmd = [
                gcloud_bin,
                "compute",
                "instances",
                "create",
                vm_name,
                f"--project={project_id}",
                f"--zone={cur_zone}",
                f"--source-instance-template={template_name}",
                f"--metadata={meta_str}",
                f"--metadata-from-file=startup-script={lf_script}",
            ]
            if machine_type:
                create_cmd.append(f"--machine-type={machine_type}")
            create_proc = subprocess.run(
                create_cmd,
                capture_output=True,
                text=True,
                check=False,
            )
            if create_proc.returncode != 0:
                _log(f"Spot VM creation in {cur_zone} failed: {create_proc.stderr.strip()[:240]}")
                continue

            start_t = time.monotonic()
            while True:
                if done_blob.exists():
                    break
                desc = subprocess.run(
                    [
                        gcloud_bin,
                        "compute",
                        "instances",
                        "describe",
                        vm_name,
                        f"--project={project_id}",
                        f"--zone={cur_zone}",
                        "--format=value(status)",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                state = desc.stdout.strip() if desc.returncode == 0 else "DELETED"
                elapsed = int(time.monotonic() - start_t)
                _log(f"[{job_id}] {cur_zone} VM={state} elapsed={elapsed}s")
                if state in ("DELETED", "TERMINATED"):
                    time.sleep(10)
                    break
                time.sleep(20)

            time.sleep(8)
            verify_zero_idle_vms_and_disks(project_id, cleanup_stopping=True)

            log_blob = bucket.blob(f"jobs/{job_id}/worker.log")
            if log_blob.exists():
                log_blob.download_to_filename(str(job_dir / "worker.log"))

            if done_blob.exists():
                done_text = done_blob.download_as_text(encoding="utf-8")
                (job_dir / "DONE.json").write_text(done_text, encoding="utf-8")
                done_payload = json.loads(done_text)
                break
            _log(f"Spot VM in {cur_zone} exited without DONE.json (likely Spot preemption); retry.")

    if done_payload is None:
        raise RuntimeError(f"Spot job '{job_id}' failed to produce DONE.json after retries.")

    _log(f"Spot job '{job_id}' DONE.json: {json.dumps(done_payload)}")
    if done_payload.get("status") != "succeeded":
        log_path = job_dir / "worker.log"
        tail = (
            "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-50:])
            if log_path.is_file()
            else "(no worker.log)"
        )
        raise RuntimeError(
            f"Spot job '{job_id}' ended with status={done_payload.get('status')}.\n"
            f"--- worker.log tail ---\n{tail}"
        )

    out_tar = job_dir / "output.tar.gz"
    bucket.blob(f"jobs/{job_id}/output.tar.gz").download_to_filename(str(out_tar), timeout=600)
    dest_root = extract_root or repo_root
    dest_root.mkdir(parents=True, exist_ok=True)
    _safe_extract_tar_gz(out_tar, dest_root)
    return done_payload


def stage_1_discover_and_snapshot(
    *,
    repo_root: Path,
    project_id: str,
    bucket_name: str,
    target_p: int,
    target_c: int,
) -> dict[str, Any]:
    """Stage 1: Dry-run guarded BigQuery Split P + curated Split C discovery & sdist snapshots."""
    from google.cloud import bigquery, storage  # type: ignore[import-untyped]

    models_cfg = load_models_config()
    selection_cfg = load_selection_config()
    cutoff = models_cfg.contamination.cutoff_date
    pre_cutoff = models_cfg.contamination.pre_cutoff_before

    sql = f"""
WITH first_uploads AS (
  SELECT
    LOWER(name) AS package,
    MIN(DATE(upload_time)) AS first_release_date,
    LOGICAL_OR(
      packagetype = 'bdist_wheel' AND ENDS_WITH(filename, 'py3-none-any.whl')
    ) AS has_pure_wheel,
    LOGICAL_OR(packagetype = 'sdist') AS has_sdist,
    MAX(IF(packagetype = 'sdist', size, 0)) AS max_sdist_bytes
  FROM `bigquery-public-data.pypi.distribution_metadata`
  GROUP BY package
)
SELECT
  package,
  0 AS downloads
FROM first_uploads
WHERE first_release_date > DATE('{cutoff}')
  AND has_pure_wheel
  AND has_sdist
  AND max_sdist_bytes BETWEEN 8000 AND 2000000
ORDER BY first_release_date DESC, max_sdist_bytes DESC, package ASC
LIMIT 500
""".strip()

    bq_client = bigquery.Client(project=project_id)
    dry_job = bq_client.query(
        sql, job_config=bigquery.QueryJobConfig(dry_run=True, use_query_cache=False)
    )
    est_bytes = int(getattr(dry_job, "total_bytes_processed", 0) or 0)
    _log(
        f"Stage 1 BigQuery dry-run estimated bytes: {est_bytes:,} "
        f"(cap {DEFAULT_BQ_METADATA_MAX_BYTES:,})"
    )
    if est_bytes > DEFAULT_BQ_METADATA_MAX_BYTES:
        raise BigQueryGuardError(
            f"BigQuery dry-run {est_bytes:,} bytes > cap {DEFAULT_BQ_METADATA_MAX_BYTES:,} bytes."
        )

    rows = list(
        bq_client.query(
            sql,
            job_config=bigquery.QueryJobConfig(
                dry_run=False, maximum_bytes_billed=DEFAULT_BQ_METADATA_MAX_BYTES
            ),
        ).result()
    )
    bq_candidates = [{"package": str(r["package"]), "downloads": int(r["downloads"])} for r in rows]
    manifests_dir = repo_root / "data" / "manifests"
    manifests_dir.mkdir(parents=True, exist_ok=True)
    bq_out = manifests_dir / "bq_post_cutoff_candidates.json"
    bq_out.write_text(json.dumps(bq_candidates, indent=2) + "\n", encoding="utf-8")
    _log(f"BigQuery returned {len(bq_candidates)} post-{cutoff} pure-Python candidates.")

    p_manifest = manifests_dir / "packages_P.json"
    found_p = discover_packages(
        [(c["package"], int(c["downloads"])) for c in bq_candidates],
        split="P",
        cutoff_date=cutoff,
        pre_cutoff_before=pre_cutoff,
        target_packages=target_p,
        output_path=p_manifest,
        target_pythons=tuple(selection_cfg.package_selection.supported_python_versions),
    )

    c_cand_file = repo_root / "eval" / "configs" / "split_c_candidates.txt"
    c_candidates = [
        (ln.strip(), 0) for ln in c_cand_file.read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    c_manifest = manifests_dir / "packages_C.json"
    found_c = discover_packages(
        c_candidates,
        split="C",
        cutoff_date=cutoff,
        pre_cutoff_before=pre_cutoff,
        target_packages=target_c,
        output_path=c_manifest,
        target_pythons=tuple(selection_cfg.package_selection.supported_python_versions),
    )

    all_manifest = manifests_dir / "packages_all.json"
    merged = json.loads(p_manifest.read_text(encoding="utf-8")) + json.loads(
        c_manifest.read_text(encoding="utf-8")
    )
    all_manifest.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")

    snaps_dir = repo_root / "data" / "snapshots"
    snaps = snapshot_packages(all_manifest, snaps_dir, gcs_bucket=bucket_name)

    gcs = storage.Client(project=project_id)
    bucket = gcs.bucket(bucket_name)
    for snap in snaps:
        blob_name = f"raw/{snap.name}/{snap.version}/{snap.sdist_filename}"
        blob = bucket.blob(blob_name)
        if not blob.exists():
            blob.upload_from_filename(snap.archive_path, timeout=300)

    n_p_snap = sum(1 for s in snaps if s.split == "P")
    n_c_snap = sum(1 for s in snaps if s.split == "C")
    summary = {
        "bq_dry_run_bytes": est_bytes,
        "bq_candidates": len(bq_candidates),
        "discovered_P": len(found_p),
        "discovered_C": len(found_c),
        "snapshotted_total": len(snaps),
        "snapshotted_P": n_p_snap,
        "snapshotted_C": n_c_snap,
    }
    _log(f"Stage 1 complete: {json.dumps(summary)}")
    return summary


def stage_2_cloud_build(
    *,
    repo_root: Path,
    project_id: str,
    region: str,
    dataset_version: str,
) -> dict[str, Any]:
    """Stage 2: Compile Linux hash-pinned locks, filter snapshots, and submit Cloud Build."""
    snap_manifest_path = repo_root / "data" / "snapshots" / "snapshot_manifest.json"
    locks_dir = repo_root / "data" / "envs" / "locks"
    if locks_dir.exists():
        import shutil

        shutil.rmtree(locks_dir)

    locked = generate_lockfiles_for_snapshots(
        snap_manifest_path,
        locks_dir,
        python_version="3.11",
        offline_sdist=False,
        skip_unresolvable=True,
    )
    locked_keys = {(item.package, item.version) for item in locked}
    snaps = load_snapshot_manifest(snap_manifest_path)
    filtered_snaps = [s for s in snaps if (s.name, s.version) in locked_keys]
    snap_manifest_path.write_text(
        json.dumps([asdict(s) for s in filtered_snaps], indent=2) + "\n", encoding="utf-8"
    )
    _log(f"Compiled {len(locked)} Linux x86_64 hash-pinned lockfiles (filtered from {len(snaps)}).")

    cb_out = repo_root / "data" / "envs" / "cloudbuild.envs.yaml"
    plan = generate_cloudbuild_config(
        project_id=project_id,
        dataset_version=dataset_version,
        output_path=cb_out,
        locks_rel_dir="data/envs/locks",
        region=region,
    )

    gcloud_bin = resolve_gcp_binary("gcloud")
    _log(f"Submitting Cloud Build ({plan.envs_image_uri} & {plan.worker_image_uri})...")
    subprocess.run(
        [
            gcloud_bin,
            "builds",
            "submit",
            f"--project={project_id}",
            f"--region={region}",
            f"--config={cb_out.relative_to(repo_root).as_posix()}",
            ".",
        ],
        cwd=str(repo_root),
        check=True,
    )
    return {
        "locked_envs": len(locked),
        "base_image_uri": plan.base_image_uri,
        "envs_image_uri": plan.envs_image_uri,
        "worker_image_uri": plan.worker_image_uri,
    }


def stage_3_spot_select(
    *,
    repo_root: Path,
    project_id: str,
    region: str,
    zone: str,
    bucket_name: str,
    dataset_version: str,
    spot_workers: int,
) -> dict[str, Any]:
    """Stage 3: Run mb select + mb variants on ephemeral 1 x c2d-highcpu-8 Spot VM."""
    input_tar = repo_root / "data" / "jobs" / f"select_{dataset_version}_input.tar.gz"
    _create_posix_tar_gz(input_tar, repo_root, ["data/snapshots"])
    done = _run_spot_job(
        repo_root=repo_root,
        project_id=project_id,
        region=region,
        zone=zone,
        bucket_name=bucket_name,
        dataset_version=dataset_version,
        job_id=f"select-{dataset_version}",
        job_mode="select",
        input_tar=input_tar,
        spot_workers=spot_workers,
    )

    tasks = json.loads((repo_root / "data" / "selected" / "tasks_manifest.json").read_text("utf-8"))
    variants = json.loads(
        (repo_root / "data" / "variants" / "task_variants.json").read_text("utf-8")
    )
    summary = {
        "spot_done": done,
        "tasks_total": len(tasks),
        "tasks_P": sum(1 for t in tasks if t["split"] == "P"),
        "tasks_C": sum(1 for t in tasks if t["split"] == "C"),
        "variants_total": len(variants),
        "variants_P": sum(1 for v in variants if v["split"] == "P"),
        "variants_C": sum(1 for v in variants if v["split"] == "C"),
        "variants_O": sum(1 for v in variants if v["split"] == "O"),
    }
    _log(f"Stage 3 complete: {json.dumps(summary)}")
    return summary


def _split_batch_jsonl_into_chunks(
    jsonl_path: Path,
    *,
    max_chunk_tokens: int = 1_500_000,
) -> list[tuple[Path, int]]:
    """Split a prefix-sorted Batch JSONL into <= max_chunk_tokens chunks for Tier-1 quotas."""
    lines = [ln for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return []
    # Conservative 3 chars/token estimate to stay well under Tier-1's 3M concurrent token cap.
    chunks_lines: list[list[str]] = []
    cur: list[str] = []
    cur_tokens = 0
    for ln in lines:
        est = max(len(ln) // 3, 1)
        if cur and cur_tokens + est > max_chunk_tokens:
            chunks_lines.append(cur)
            cur = []
            cur_tokens = 0
        cur.append(ln)
        cur_tokens += est
    if cur:
        chunks_lines.append(cur)

    if len(chunks_lines) == 1:
        return [(jsonl_path, len(chunks_lines[0]))]

    out: list[tuple[Path, int]] = []
    stem = jsonl_path.stem
    for idx, chunk in enumerate(chunks_lines, start=1):
        cpath = jsonl_path.parent / f"{stem}_chunk{idx:02d}.jsonl"
        cpath.write_text("\n".join(chunk) + "\n", encoding="utf-8")
        out.append((cpath, len(chunk)))
    return out


def stage_4_batch_sweep(
    *,
    repo_root: Path,
    project_id: str,
    dataset_version: str,
) -> dict[str, Any]:
    """Stage 4: Live pilot calibration + token-chunked prefix-sorted Gemini Batch API sweep."""
    load_gemini_api_key_in_memory(project_id=project_id)

    pricing_cfg = load_pricing_config()
    models_cfg = load_models_config()
    budgets_cfg = load_budgets_config()
    ledger = SQLiteLedger(repo_root / "data" / "ledger.sqlite3")
    guard = BudgetGuard(pricing_cfg, budgets_cfg, ledger)

    variants_path = repo_root / "data" / "variants" / "task_variants.json"
    snaps_path = repo_root / "data" / "snapshots" / "snapshot_manifest.json"
    pilot_dir = repo_root / "data" / f"pilot_{dataset_version}"
    pilot_calib_path = pilot_dir / "pilot_calibration.json"

    if not pilot_calib_path.is_file():
        _log("Running 6-task live pilot calibration with updated thinking_level=low panel...")
        run_pilot(
            variants_path,
            snaps_path,
            pilot_dir,
            models=[
                "gemini-3.1-flash-lite",
                "gemini-3.8-flash",
                "gemini-4-hydrogen",
                "gemini-4-neon",
            ],
            live=True,
            ledger=ledger,
            pricing_cfg=pricing_cfg,
            models_cfg=models_cfg,
            budgets_cfg=budgets_cfg,
            guard=guard,
            max_tasks_per_model=6,
            run_id=f"pilot_{dataset_version}",
        )

    batches_dir = repo_root / "data" / "batches"
    batches_dir.mkdir(parents=True, exist_ok=True)
    submitted_manifest = batches_dir / "submitted_jobs.json"
    collected_manifest = batches_dir / "collected_jobs.json"
    all_gens_path = batches_dir / "all_generations.jsonl"
    io_lock = threading.Lock()

    def _load_submitted() -> dict[str, dict[str, Any]]:
        if not submitted_manifest.is_file():
            return {}
        rows = json.loads(submitted_manifest.read_text(encoding="utf-8"))
        return {f"{r['model']}::{r['split']}": r for r in rows}

    def _load_collected() -> set[str]:
        if not collected_manifest.is_file():
            return set()
        return set(json.loads(collected_manifest.read_text(encoding="utf-8")))

    def _run_model_chunks(model: str) -> list[dict[str, Any]]:
        with io_lock:
            prep = generate_batch_for_variants(
                variants_path,
                snaps_path,
                batches_dir,
                model=model,
                split="PANEL",
                guard=guard,
                models_cfg=models_cfg,
                pilot_calibration_path=pilot_calib_path,
            )
            chunks = _split_batch_jsonl_into_chunks(prep.jsonl_path, max_chunk_tokens=1_500_000)
            total_reqs = max(prep.projection.n_requests, 1)
            total_proj = prep.projection.projected_usd
        _log(
            f"[{model}] Prepared {prep.projection.n_requests} requests in {len(chunks)} chunk(s) "
            f"(projected=${total_proj:.4f} total)."
        )

        results: list[dict[str, Any]] = []
        for idx, (chunk_path, chunk_reqs) in enumerate(chunks, start=1):
            split_tag = f"PANEL_c{idx:02d}" if len(chunks) > 1 else "PANEL"
            chunk_proj = round(total_proj * (chunk_reqs / total_reqs), 6)

            with io_lock:
                sub_map = _load_submitted()
                col_set = _load_collected()
                key = f"{model}::{split_tag}"
                if key in sub_map:
                    job_rec = sub_map[key]
                    _log(f"[{model} {split_tag}] Reusing submitted job {job_rec['job_name']}")
                else:
                    _log(
                        f"[{model} {split_tag}] Submitting {chunk_reqs} reqs "
                        f"(projected=${chunk_proj:.4f})..."
                    )
                    sub = submit_batch_jsonl(
                        jsonl_path=chunk_path,
                        model=model,
                        split=split_tag,
                        projected_usd=chunk_proj,
                        guard=guard,
                        ledger=ledger,
                        jobs_manifest_path=submitted_manifest,
                        run_id=f"batch_{dataset_version}",
                    )
                    job_rec = asdict(sub)

                jname = str(job_rec["job_name"])
                if jname in col_set:
                    _log(f"[{model} {split_tag}] Already collected {jname}; skipping.")
                    continue

            # Poll outside lock so other models progress concurrently
            _log(f"[{model} {split_tag}] Waiting on Batch job {jname}...")
            tmp_gen_path = batches_dir / f"{model}_{split_tag}_generations.jsonl"
            if tmp_gen_path.exists():
                tmp_gen_path.unlink()
            col = collect_batch_job(
                job_name=jname,
                model=model,
                reservation_call_id=str(job_rec.get("call_id") or "") or None,
                output_generations_jsonl=tmp_gen_path,
                pricing_cfg=pricing_cfg,
                guard=guard,
                ledger=ledger,
                run_id=f"batch_{dataset_version}",
                wait=True,
                poll_interval_seconds=25.0,
            )
            with io_lock:
                if tmp_gen_path.is_file():
                    with all_gens_path.open("a", encoding="utf-8") as afh:
                        afh.write(tmp_gen_path.read_text(encoding="utf-8"))
                col_set = _load_collected()
                col_set.add(jname)
                collected_manifest.write_text(
                    json.dumps(sorted(col_set), indent=2) + "\n", encoding="utf-8"
                )
            col_dict = asdict(col)
            col_dict["generations_jsonl"] = str(all_gens_path)
            results.append(col_dict)
            _log(
                f"[{model} {split_tag}] Collected {col.responses_written} ok, "
                f"{col.errors_count} err, cost=${col.total_cost_usd:.4f}, "
                f"cache_hit={col.cache_hit_ratio:.2%}"
            )
        return results

    core_models = [
        "gemini-3.8-flash",
        "gemini-3.1-flash-lite",
        "gemini-4-hydrogen",
        "gemini-4-neon",
    ]
    collected_results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=len(core_models)) as pool:
        futs = [pool.submit(_run_model_chunks, m) for m in core_models]
        for fut in futs:
            collected_results.extend(fut.result())

    # Optional gemini-4-carbon 50-task spot-check if comfortable headroom (>= $4.00) remains
    led_sum = ledger.summary()
    headroom = budgets_cfg.gemini.mutantbench_cap_usd - (led_sum.spent_usd + led_sum.in_flight_usd)
    if headroom >= 4.0:
        try:
            collected_results.extend(_run_model_chunks("gemini-4-carbon"))
        except Exception as exc:
            _log(f"Skipping optional gemini-4-carbon spot-check: {exc}")

    final_sum = ledger.summary()
    summary = {
        "collected_jobs": collected_results,
        "spent_usd": final_sum.spent_usd,
        "in_flight_usd": final_sum.in_flight_usd,
        "headroom_usd": round(
            budgets_cfg.gemini.mutantbench_cap_usd - final_sum.spent_usd - final_sum.in_flight_usd,
            6,
        ),
        "cache_hit_ratio": round(final_sum.cache_hit_ratio, 4),
        "all_generations_jsonl": str(all_gens_path),
    }
    _log(f"Stage 4 complete: {json.dumps(summary)}")
    return summary


def stage_5_spot_grade_and_bq_load(
    *,
    repo_root: Path,
    project_id: str,
    region: str,
    zone: str,
    bucket_name: str,
    dataset_version: str,
    spot_workers: int,
) -> dict[str, Any]:
    """Stage 5: Offload full mutation grading to 1 x c2d-highcpu-8 Spot VM + free BQ loads."""
    from google.cloud import bigquery, storage  # type: ignore[import-untyped]

    input_tar = repo_root / "data" / "jobs" / f"execute_{dataset_version}_input.tar.gz"
    _create_posix_tar_gz(
        input_tar,
        repo_root,
        ["data/snapshots", "data/variants", "data/batches/all_generations.jsonl"],
    )
    job_id = f"execute-{dataset_version}"
    done = _run_spot_job(
        repo_root=repo_root,
        project_id=project_id,
        region=region,
        zone=zone,
        bucket_name=bucket_name,
        dataset_version=dataset_version,
        job_id=job_id,
        job_mode="execute",
        input_tar=input_tar,
        spot_workers=spot_workers,
    )

    gcs = storage.Client(project=project_id)
    bucket = gcs.bucket(bucket_name)
    gen_gcs_obj = f"jobs/{job_id}/generations.jsonl"
    bucket.blob(gen_gcs_obj).upload_from_filename(
        str(repo_root / "data" / "batches" / "all_generations.jsonl"), timeout=600
    )

    bq_client = bigquery.Client(project=project_id)
    load_jobs = {
        "generations": load_jsonl_to_bigquery(
            table_name="generations",
            gcs_uri=f"gs://{bucket_name}/{gen_gcs_obj}",
            project_id=project_id,
            bq_client=bq_client,
        ),
        "executions": load_jsonl_to_bigquery(
            table_name="executions",
            gcs_uri=f"gs://{bucket_name}/jobs/{job_id}/executions.jsonl",
            project_id=project_id,
            bq_client=bq_client,
        ),
        "mutant_results": load_jsonl_to_bigquery(
            table_name="mutant_results",
            gcs_uri=f"gs://{bucket_name}/jobs/{job_id}/mutant_results.jsonl",
            project_id=project_id,
            bq_client=bq_client,
        ),
    }

    row_counts = {}
    for tbl in ("generations", "executions", "mutant_results"):
        t_obj = bq_client.get_table(f"{project_id}.mutantbench.{tbl}")
        row_counts[tbl] = int(t_obj.num_rows or 0)

    summary = {"spot_done": done, "bq_load_jobs": load_jobs, "bq_table_rows": row_counts}
    _log(f"Stage 5 complete: {json.dumps(summary)}")
    return summary


def stage_6_analyze_and_export(
    *,
    repo_root: Path,
    project_id: str,
    bucket_name: str,
    dataset_version: str,
) -> dict[str, Any]:
    """Stage 6: Statistical analysis, Parquet/JSONL HF export, leaderboard JSON, & GCS backup."""
    from google.cloud import storage  # type: ignore[import-untyped]

    exec_path = repo_root / "data" / "results" / "executions.jsonl"
    mut_path = repo_root / "data" / "results" / "mutant_results.jsonl"
    gen_path = repo_root / "data" / "batches" / "all_generations.jsonl"
    var_path = repo_root / "data" / "variants" / "task_variants.json"
    report_path = repo_root / "data" / "analysis" / "analysis_report.json"
    site_lb_path = repo_root / "site" / "leaderboard.json"
    release_dir = repo_root / "data" / "release"

    report = analyze_executions_jsonl(
        exec_path,
        report_path,
        generations_jsonl_path=gen_path,
        variants_manifest_path=var_path,
        mutant_results_jsonl_path=mut_path,
    )
    n_rows = export_leaderboard_from_analysis(report_path, site_lb_path)
    release_files = export_dataset_release(
        variants_path=var_path,
        executions_jsonl_path=exec_path,
        release_dir=release_dir,
    )

    gcs = storage.Client(project=project_id)
    bucket = gcs.bucket(bucket_name)
    prefix = f"final-{dataset_version}"
    for local_file, remote_name in [
        (report_path, f"{prefix}/analysis_report.json"),
        (site_lb_path, f"{prefix}/leaderboard.json"),
        (repo_root / "data" / "ledger.sqlite3", f"{prefix}/ledger.sqlite3"),
    ]:
        if local_file.is_file():
            bucket.blob(remote_name).upload_from_filename(str(local_file), timeout=300)
    for rel_file in release_files.values():
        p = Path(rel_file)
        if p.is_file():
            bucket.blob(f"{prefix}/release/{p.name}").upload_from_filename(str(p), timeout=300)

    verify_zero_idle_vms_and_disks(project_id, cleanup_stopping=True)
    summary = {
        "leaderboard_rows": n_rows,
        "analysis_report": str(report_path),
        "leaderboard_json": str(site_lb_path),
        "release_files": release_files,
        "leaderboard": report["leaderboard"],
        "pareto_frontier": report["pareto_frontier"],
        "router": report.get("router"),
        "runtime_stats": report.get("runtime_stats"),
    }
    _log(f"Stage 6 complete: {n_rows} leaderboard rows exported.")
    return summary


def run_full_benchmark(
    *,
    stage: str = "all",
    project_id: str = DEFAULT_PROJECT_ID,
    region: str = DEFAULT_REGION,
    zone: str = DEFAULT_ZONE,
    bucket_name: str | None = None,
    dataset_version: str = "v1",
    target_p: int = 30,
    target_c: int = 12,
    spot_workers: int = 6,
) -> dict[str, Any]:
    """Run MutantBench GCP stages (`1`..`6` or `all`) from Windows, Linux, or macOS."""
    repo_root = default_repo_root()
    bucket = bucket_name or f"{project_id}-mb-artifacts"
    _preflight_local_gcp(project_id, bucket)

    wanted = (
        {"1", "2", "3", "4", "5", "6"} if stage == "all" else {s.strip() for s in stage.split(",")}
    )
    out: dict[str, Any] = {
        "project_id": project_id,
        "dataset_version": dataset_version,
        "stages": {},
    }

    if "1" in wanted:
        out["stages"]["1"] = stage_1_discover_and_snapshot(
            repo_root=repo_root,
            project_id=project_id,
            bucket_name=bucket,
            target_p=target_p,
            target_c=target_c,
        )
    if "2" in wanted:
        out["stages"]["2"] = stage_2_cloud_build(
            repo_root=repo_root,
            project_id=project_id,
            region=region,
            dataset_version=dataset_version,
        )
    if "3" in wanted:
        out["stages"]["3"] = stage_3_spot_select(
            repo_root=repo_root,
            project_id=project_id,
            region=region,
            zone=zone,
            bucket_name=bucket,
            dataset_version=dataset_version,
            spot_workers=spot_workers,
        )
    if "4" in wanted:
        out["stages"]["4"] = stage_4_batch_sweep(
            repo_root=repo_root,
            project_id=project_id,
            dataset_version=dataset_version,
        )
    if "5" in wanted:
        out["stages"]["5"] = stage_5_spot_grade_and_bq_load(
            repo_root=repo_root,
            project_id=project_id,
            region=region,
            zone=zone,
            bucket_name=bucket,
            dataset_version=dataset_version,
            spot_workers=spot_workers,
        )
    if "6" in wanted:
        out["stages"]["6"] = stage_6_analyze_and_export(
            repo_root=repo_root,
            project_id=project_id,
            bucket_name=bucket,
            dataset_version=dataset_version,
        )
    return out


def run_delta_models(
    *,
    models: list[str],
    delta_tag: str = "v11",
    project_id: str = DEFAULT_PROJECT_ID,
    region: str = DEFAULT_REGION,
    zone: str = DEFAULT_ZONE,
    bucket_name: str | None = None,
    base_image_version: str = "v1",
    spot_workers: int = 6,
    machine_type: str | None = None,
    batch_only: bool = False,
) -> dict[str, Any]:
    """Batch-generate, Spot-grade, free-BQ-append, and re-analyze an incremental set of models."""
    from google.cloud import bigquery, storage  # type: ignore[import-untyped]

    repo_root = default_repo_root()
    bucket = bucket_name or f"{project_id}-mb-artifacts"
    _preflight_local_gcp(project_id, bucket)
    load_gemini_api_key_in_memory(project_id=project_id)

    pricing_cfg = load_pricing_config()
    models_cfg = load_models_config()
    budgets_cfg = load_budgets_config()
    ledger = SQLiteLedger(repo_root / "data" / "ledger.sqlite3")
    guard = BudgetGuard(pricing_cfg, budgets_cfg, ledger)

    variants_path = repo_root / "data" / "variants" / "task_variants.json"
    snaps_path = repo_root / "data" / "snapshots" / "snapshot_manifest.json"
    pilot_calib_path = repo_root / "data" / f"pilot_{base_image_version}" / "pilot_calibration.json"
    batches_dir = repo_root / "data" / "batches"
    batches_dir.mkdir(parents=True, exist_ok=True)
    submitted_manifest = batches_dir / f"submitted_jobs_{delta_tag}.json"
    collected_manifest = batches_dir / f"collected_jobs_{delta_tag}.json"
    delta_gens_path = batches_dir / f"delta_{delta_tag}_generations.jsonl"
    all_gens_path = batches_dir / "all_generations.jsonl"
    io_lock = threading.Lock()

    def _load_submitted() -> dict[str, dict[str, Any]]:
        if not submitted_manifest.is_file():
            return {}
        rows = json.loads(submitted_manifest.read_text(encoding="utf-8"))
        return {f"{r['model']}::{r['split']}": r for r in rows}

    def _load_collected() -> set[str]:
        if not collected_manifest.is_file():
            return set()
        return set(json.loads(collected_manifest.read_text(encoding="utf-8")))

    def _run_one_model(model: str) -> list[dict[str, Any]]:
        allow_dom = model == "gemini-3.5-flash-lite"
        with io_lock:
            prep = generate_batch_for_variants(
                variants_path,
                snaps_path,
                batches_dir,
                model=model,
                split="PANEL",
                guard=guard,
                models_cfg=models_cfg,
                pilot_calibration_path=pilot_calib_path if pilot_calib_path.is_file() else None,
                allow_dominated_fallback=allow_dom,
            )
            chunks = _split_batch_jsonl_into_chunks(prep.jsonl_path, max_chunk_tokens=1_500_000)
            total_reqs = max(prep.projection.n_requests, 1)
            total_proj = prep.projection.projected_usd
        _log(
            f"[delta {delta_tag} | {model}] Prepared {prep.projection.n_requests} reqs in "
            f"{len(chunks)} chunk(s) (projected=${total_proj:.4f})."
        )

        out_rows: list[dict[str, Any]] = []
        for idx, (chunk_path, chunk_reqs) in enumerate(chunks, start=1):
            split_tag = f"PANEL_{delta_tag}_c{idx:02d}" if len(chunks) > 1 else f"PANEL_{delta_tag}"
            chunk_proj = round(total_proj * (chunk_reqs / total_reqs), 6)
            with io_lock:
                sub_map = _load_submitted()
                col_set = _load_collected()
                key = f"{model}::{split_tag}"
                if key in sub_map:
                    job_rec = sub_map[key]
                else:
                    sub = submit_batch_jsonl(
                        jsonl_path=chunk_path,
                        model=model,
                        split=split_tag,
                        projected_usd=chunk_proj,
                        guard=guard,
                        ledger=ledger,
                        jobs_manifest_path=submitted_manifest,
                        run_id=f"batch_{delta_tag}",
                        allow_dominated_fallback=allow_dom,
                    )
                    job_rec = asdict(sub)
                jname = str(job_rec["job_name"])
                if jname in col_set:
                    _log(f"[{model} {split_tag}] Already collected {jname}; skipping.")
                    continue

            _log(f"[{model} {split_tag}] Polling Batch job {jname}...")
            tmp_gen = batches_dir / f"{model}_{split_tag}_generations.jsonl"
            if tmp_gen.exists():
                tmp_gen.unlink()
            col = collect_batch_job(
                job_name=jname,
                model=model,
                reservation_call_id=str(job_rec.get("call_id") or "") or None,
                output_generations_jsonl=tmp_gen,
                pricing_cfg=pricing_cfg,
                guard=guard,
                ledger=ledger,
                run_id=f"batch_{delta_tag}",
                wait=True,
                poll_interval_seconds=25.0,
            )
            with io_lock:
                if tmp_gen.is_file():
                    with delta_gens_path.open("a", encoding="utf-8") as dfh:
                        dfh.write(tmp_gen.read_text(encoding="utf-8"))
                col_set = _load_collected()
                col_set.add(jname)
                collected_manifest.write_text(
                    json.dumps(sorted(col_set), indent=2) + "\n", encoding="utf-8"
                )
            col_d = asdict(col)
            col_d["generations_jsonl"] = str(delta_gens_path)
            out_rows.append(col_d)
            _log(
                f"[{model} {split_tag}] Collected {col.responses_written} ok, "
                f"{col.errors_count} err"
                f", cost=${col.total_cost_usd:.4f}, cache_hit={col.cache_hit_ratio:.2%}"
            )
        return out_rows

    grouped: dict[str, list[str]] = {}
    for m in models:
        grouped.setdefault(base_model_id(m), []).append(m)

    def _run_base_group(group_models: list[str]) -> list[dict[str, Any]]:
        group_out: list[dict[str, Any]] = []
        for gm in group_models:
            group_out.extend(_run_one_model(gm))
        return group_out

    collected_batch: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, len(grouped))) as pool:
        for fut in [pool.submit(_run_base_group, grp) for grp in grouped.values()]:
            collected_batch.extend(fut.result())

    # Deduplicate-append delta generations into all_generations.jsonl
    existing_gen_ids: set[str] = set()
    if all_gens_path.is_file():
        for ln in all_gens_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                existing_gen_ids.add(str(json.loads(ln)["generation_id"]))
    new_gen_lines = [
        ln
        for ln in delta_gens_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and str(json.loads(ln)["generation_id"]) not in existing_gen_ids
    ]
    if new_gen_lines:
        with all_gens_path.open("a", encoding="utf-8") as afh:
            afh.write("\n".join(new_gen_lines) + "\n")
    _log(f"Appended {len(new_gen_lines)} new delta generations into all_generations.jsonl.")

    if batch_only:
        final_sum = ledger.summary()
        return {
            "delta_tag": delta_tag,
            "models_added": models,
            "batch_only": True,
            "batch_collected": collected_batch,
            "delta_generations_jsonl": str(delta_gens_path),
            "gemini_spent_usd": final_sum.spent_usd,
            "gemini_headroom_usd": round(
                budgets_cfg.gemini.mutantbench_cap_usd
                - final_sum.spent_usd
                - final_sum.in_flight_usd,
                6,
            ),
        }

    # Grade ONLY delta_gens_path on ephemeral Spot VM (reuses mb-envs:v1)
    delta_rel = delta_gens_path.relative_to(repo_root).as_posix()
    input_tar = repo_root / "data" / "jobs" / f"execute_{delta_tag}_input.tar.gz"
    _create_posix_tar_gz(
        input_tar,
        repo_root,
        ["data/snapshots", "data/variants", delta_rel],
        remap={delta_rel: "data/batches/all_generations.jsonl"},
    )
    job_id = f"execute-{delta_tag}"
    delta_extract_root = repo_root / "data" / "jobs" / job_id / "extracted"
    done = _run_spot_job(
        repo_root=repo_root,
        project_id=project_id,
        region=region,
        zone=zone,
        bucket_name=bucket,
        dataset_version=base_image_version,
        job_id=job_id,
        job_mode="execute",
        input_tar=input_tar,
        spot_workers=spot_workers,
        extract_root=delta_extract_root,
        machine_type=machine_type,
    )

    # Deduplicate-append delta execution & mutant rows into master data/results/ JSONLs
    master_exec = repo_root / "data" / "results" / "executions.jsonl"
    master_mut = repo_root / "data" / "results" / "mutant_results.jsonl"
    delta_exec = delta_extract_root / "data" / "results" / "executions.jsonl"
    delta_mut = delta_extract_root / "data" / "results" / "mutant_results.jsonl"

    seen_exec_gids: set[str] = set()
    if master_exec.is_file():
        for ln in master_exec.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                seen_exec_gids.add(str(json.loads(ln)["generation_id"]))
    add_exec = [
        ln
        for ln in delta_exec.read_text(encoding="utf-8").splitlines()
        if ln.strip() and str(json.loads(ln)["generation_id"]) not in seen_exec_gids
    ]
    if add_exec:
        with master_exec.open("a", encoding="utf-8") as efh:
            efh.write("\n".join(add_exec) + "\n")

    add_mut = [
        ln
        for ln in delta_mut.read_text(encoding="utf-8").splitlines()
        if ln.strip() and str(json.loads(ln)["generation_id"]) not in seen_exec_gids
    ]
    if add_mut:
        with master_mut.open("a", encoding="utf-8") as mfh:
            mfh.write("\n".join(add_mut) + "\n")

    # Free BigQuery Load Jobs ONLY for delta shards
    gcs = storage.Client(project=project_id)
    gcs_bucket = gcs.bucket(bucket)
    gen_gcs_obj = f"jobs/{job_id}/generations.jsonl"
    gcs_bucket.blob(gen_gcs_obj).upload_from_filename(str(delta_gens_path), timeout=600)

    bq_client = bigquery.Client(project=project_id)
    load_jobs = {
        "generations": load_jsonl_to_bigquery(
            table_name="generations",
            gcs_uri=f"gs://{bucket}/{gen_gcs_obj}",
            project_id=project_id,
            bq_client=bq_client,
        ),
        "executions": load_jsonl_to_bigquery(
            table_name="executions",
            gcs_uri=f"gs://{bucket}/jobs/{job_id}/executions.jsonl",
            project_id=project_id,
            bq_client=bq_client,
        ),
        "mutant_results": load_jsonl_to_bigquery(
            table_name="mutant_results",
            gcs_uri=f"gs://{bucket}/jobs/{job_id}/mutant_results.jsonl",
            project_id=project_id,
            bq_client=bq_client,
        ),
    }
    bq_rows = {
        tbl: int(bq_client.get_table(f"{project_id}.mutantbench.{tbl}").num_rows or 0)
        for tbl in ("generations", "executions", "mutant_results")
    }

    stage6 = stage_6_analyze_and_export(
        repo_root=repo_root,
        project_id=project_id,
        bucket_name=bucket,
        dataset_version=delta_tag,
    )
    final_sum = ledger.summary()
    return {
        "delta_tag": delta_tag,
        "models_added": models,
        "batch_collected": collected_batch,
        "spot_done": done,
        "appended_executions": len(add_exec),
        "appended_mutants": len(add_mut),
        "bq_load_jobs": load_jobs,
        "bq_table_rows": bq_rows,
        "gemini_spent_usd": final_sum.spent_usd,
        "gemini_headroom_usd": round(
            budgets_cfg.gemini.mutantbench_cap_usd - final_sum.spent_usd - final_sum.in_flight_usd,
            6,
        ),
        "stage6": stage6,
    }


if __name__ == "__main__":
    stage_arg = sys.argv[1] if len(sys.argv) > 1 else "all"
    print(json.dumps(run_full_benchmark(stage=stage_arg), indent=2))
