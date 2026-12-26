"""Sharded exhaustive First-Order + Second-Order mutation grading worker for Cloud Run Jobs."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from mutantbench.discover.snapshot import load_snapshot_manifest
from mutantbench.envs.lockgen import env_dir_name
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.second_order import generate_second_order_mutants
from mutantbench.obfuscate.variants import TaskVariant, load_task_variants


def _grade_single_suite_exhaustive(
    *,
    variant: TaskVariant,
    pkg_root: Path,
    env_name: str,
    generation_id: str,
    model: str,
    test_code: str,
    foms: list[tuple[str, str, str]],
    soms: list[tuple[str, str, str, tuple[str, str]]],
    per_mutant_timeout_s: int = 12,
) -> list[dict[str, Any]]:
    """Grade one valid suite against exhaustive FOMs and coupled SOMs in an isolated tmp dir."""
    py_bin = sys.executable
    cand = Path("/envs") / env_name / "bin" / "python"
    if cand.is_file() and os.access(cand, os.X_OK):
        py_bin = str(cand)

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="mb-ex-") as tmp:
        tmp_root = Path(tmp)
        pkg_run = tmp_root / "pkg_run"
        shutil.copytree(
            pkg_root,
            pkg_run,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", ".git"),
        )
        test_file = tmp_root / "test_generated.py"
        test_file.write_text(test_code, encoding="utf-8")

        py_paths = [str(pkg_run)]
        if (pkg_run / "src").is_dir():
            py_paths.insert(0, str(pkg_run / "src"))
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = os.pathsep.join(py_paths)

        target_file = pkg_run / variant.module_relpath
        orig_src = variant.module_source
        target_file.write_text(orig_src, encoding="utf-8")

        base_cmd = [
            py_bin,
            "-m",
            "pytest",
            "-q",
            "-x",
            "--tb=no",
            f"--basetemp={tmp_root / 'pt'}",
            "-o",
            f"cache_dir={tmp_root / 'pt_cache'}",
            str(test_file),
        ]

        def _exec_mutant(mutated_src: str) -> str:
            target_file.write_text(mutated_src, encoding="utf-8")
            try:
                proc = subprocess.run(
                    base_cmd,
                    cwd=str(tmp_root),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=per_mutant_timeout_s,
                )
                return "survived" if proc.returncode == 0 else "killed"
            except subprocess.TimeoutExpired:
                return "timeout"
            finally:
                target_file.write_text(orig_src, encoding="utf-8")

        for mid, op, msrc in foms:
            outcome = _exec_mutant(msrc)
            results.append(
                {
                    "variant_id": variant.variant_id,
                    "task_id": variant.task_id,
                    "generation_id": generation_id,
                    "model": model,
                    "mutant_id": mid,
                    "order": 1,
                    "operator": op,
                    "parent_ids": [],
                    "outcome": outcome,
                }
            )

        for mid, op, msrc, parents in soms:
            outcome = _exec_mutant(msrc)
            results.append(
                {
                    "variant_id": variant.variant_id,
                    "task_id": variant.task_id,
                    "generation_id": generation_id,
                    "model": model,
                    "mutant_id": mid,
                    "order": 2,
                    "operator": op,
                    "parent_ids": [parents[0], parents[1]],
                    "outcome": outcome,
                }
            )

    return results


def partition_variants_for_shard(
    variants: list[TaskVariant],
    suite_counts: dict[str, int],
    *,
    shard_index: int,
    shard_count: int,
) -> list[TaskVariant]:
    """Greedy load-balanced assignment of variants across shards by valid suite count."""
    if shard_count <= 1:
        return list(variants)
    ordered = sorted(
        variants,
        key=lambda v: (-suite_counts.get(v.variant_id, 0), v.variant_id),
    )
    loads = [0] * shard_count
    buckets: list[list[TaskVariant]] = [[] for _ in range(shard_count)]
    for v in ordered:
        best_s = min(range(shard_count), key=lambda i: (loads[i], i))
        buckets[best_s].append(v)
        loads[best_s] += max(suite_counts.get(v.variant_id, 0), 1)
    return buckets[shard_index]


def run_exhaustive_shard(
    *,
    data_root: Path,
    output_jsonl: Path,
    shard_index: int = 0,
    shard_count: int = 1,
    workers: int = 4,
    max_foms: int = 250,
    max_soms: int = 40,
    per_mutant_timeout_s: int = 12,
) -> dict[str, Any]:
    """Execute one deterministic shard of exhaustive FOM + SOM grading over all valid suites."""
    t0 = time.perf_counter()
    variants = [
        v
        for v in load_task_variants(data_root / "data" / "variants" / "task_variants.json")
        if not v.obfuscated
    ]
    snaps = {
        (s.name, s.version): data_root / s.extracted_dir
        if not Path(s.extracted_dir).is_absolute()
        else Path(s.extracted_dir)
        for s in load_snapshot_manifest(data_root / "data" / "snapshots" / "snapshot_manifest.json")
    }
    # Normalize Windows-style snapshot paths inside Linux containers
    snaps_by_pkg: dict[tuple[str, str], Path] = {}
    for (name, ver), p in snaps.items():
        if p.is_dir():
            snaps_by_pkg[(name, ver)] = p
        else:
            norm = str(p).replace("\\", "/")
            idx = norm.find("data/snapshots/")
            if idx >= 0:
                cand = data_root / norm[idx:]
                if cand.is_dir():
                    snaps_by_pkg[(name, ver)] = cand

    valid_gids: set[str] = set()
    for ln in (
        (data_root / "data" / "results" / "executions.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ):
        if not ln.strip():
            continue
        er = json.loads(ln)
        if er.get("valid"):
            valid_gids.add(str(er["generation_id"]))

    suites_by_vid: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    seen_gids: set[str] = set()
    for ln in (
        (data_root / "data" / "batches" / "all_generations.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ):
        if not ln.strip():
            continue
        gr = json.loads(ln)
        gid = str(gr["generation_id"])
        if gid not in valid_gids or gid in seen_gids:
            continue
        seen_gids.add(gid)
        vid = str(gr["variant_id"])
        suites_by_vid[vid].append((gid, str(gr["model"]), str(gr["test_code"])))

    suite_counts = {v.variant_id: len(suites_by_vid.get(v.variant_id, [])) for v in variants}
    my_variants = partition_variants_for_shard(
        variants, suite_counts, shard_index=shard_index, shard_count=shard_count
    )

    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    total_rows = 0
    total_suites = 0
    total_foms_gen = 0
    total_soms_gen = 0

    with output_jsonl.open("w", encoding="utf-8") as out_fh:
        for v in my_variants:
            suites = suites_by_vid.get(v.variant_id, [])
            if not suites:
                continue
            pkg_root = snaps_by_pkg.get((v.package, v.version))
            if pkg_root is None or not pkg_root.is_dir():
                continue

            raw_foms = generate_mutants(v.module_source, v.function_name)[:max_foms]
            raw_soms = generate_second_order_mutants(
                v.module_source, v.function_name, max_second_order=max_soms, seed=42
            )
            fom_tuples = [(m.mutant_id, m.operator, m.mutated_source) for m in raw_foms]
            som_tuples = [
                (m.mutant_id, m.operator, m.mutated_source, m.parent_ids) for m in raw_soms
            ]
            total_foms_gen += len(fom_tuples)
            total_soms_gen += len(som_tuples)
            env_name = env_dir_name(v.package, v.version)

            with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                futs = [
                    pool.submit(
                        _grade_single_suite_exhaustive,
                        variant=v,
                        pkg_root=pkg_root,
                        env_name=env_name,
                        generation_id=gid,
                        model=model,
                        test_code=tcode,
                        foms=fom_tuples,
                        soms=som_tuples,
                        per_mutant_timeout_s=per_mutant_timeout_s,
                    )
                    for gid, model, tcode in suites
                ]
                for fut in futs:
                    rows = fut.result()
                    total_suites += 1
                    for rec in rows:
                        out_fh.write(json.dumps(rec) + "\n")
                        total_rows += 1

    elapsed_s = round(time.perf_counter() - t0, 2)
    return {
        "shard_index": shard_index,
        "shard_count": shard_count,
        "variants_assigned": len(my_variants),
        "suites_graded": total_suites,
        "foms_generated": total_foms_gen,
        "soms_generated": total_soms_gen,
        "mutant_executions_written": total_rows,
        "elapsed_seconds": elapsed_s,
    }


def _run_cloud_run_entrypoint() -> None:
    """Cloud Run Jobs entrypoint: download GCS input bundle, run shard, upload shard JSONL."""
    from google.cloud import storage  # type: ignore[import-untyped]

    bucket_name = os.environ["MB_BUCKET"]
    job_id = os.environ.get("MB_JOB_ID", "exhaustive-v14")
    shard_index = int(os.environ.get("CLOUD_RUN_TASK_INDEX", "0"))
    shard_count = int(os.environ.get("CLOUD_RUN_TASK_COUNT", "1"))
    workers = int(os.environ.get("MB_WORKERS", "4"))
    max_foms = int(os.environ.get("MB_MAX_FOMS", "250"))
    max_soms = int(os.environ.get("MB_MAX_SOMS", "40"))

    client = storage.Client()
    bucket = client.bucket(bucket_name)

    with tempfile.TemporaryDirectory(prefix="mb-cr-job-") as tmp:
        root = Path(tmp)
        tar_path = root / "input.tar.gz"
        print(
            f"[mb-exhaustive shard {shard_index}/{shard_count}] Downloading input.tar.gz...",
            flush=True,
        )
        bucket.blob(f"jobs/{job_id}/input.tar.gz").download_to_filename(str(tar_path))
        with tarfile.open(tar_path, "r:gz") as tf:
            tf.extractall(root)
        tar_path.unlink()

        out_jsonl = root / f"shard_{shard_index:03d}_exhaustive.jsonl"
        summary = run_exhaustive_shard(
            data_root=root,
            output_jsonl=out_jsonl,
            shard_index=shard_index,
            shard_count=shard_count,
            workers=workers,
            max_foms=max_foms,
            max_soms=max_soms,
        )
        summary_path = root / f"shard_{shard_index:03d}_summary.json"
        summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

        bucket.blob(f"jobs/{job_id}/shards/{out_jsonl.name}").upload_from_filename(
            str(out_jsonl), timeout=600
        )
        bucket.blob(f"jobs/{job_id}/shards/{summary_path.name}").upload_from_filename(
            str(summary_path), timeout=120
        )
        print(
            f"[mb-exhaustive shard {shard_index}/{shard_count}] DONE: {json.dumps(summary)}",
            flush=True,
        )


if __name__ == "__main__":
    _run_cloud_run_entrypoint()
