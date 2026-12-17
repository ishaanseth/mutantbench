"""Split O variant builder: original tasks + 1:1 obfuscated libcst variants and mutants."""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass
from pathlib import Path

from mutantbench.discover.snapshot import load_snapshot_manifest
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.sampling import sample_mutants
from mutantbench.obfuscate.rename import obfuscate_function
from mutantbench.select.pipeline import SelectedTask
from mutantbench.select.static_filters import extract_function_node


@dataclass(frozen=True)
class TaskVariant:
    variant_id: str
    task_id: str
    package: str
    version: str
    split: str
    obfuscated: bool
    module_relpath: str
    function_name: str
    original_function_name: str
    start_line: int
    end_line: int
    module_source: str
    mutants_sampled: int


def load_selected_tasks(tasks_manifest_path: Path) -> list[SelectedTask]:
    raw = json.loads(tasks_manifest_path.read_text(encoding="utf-8"))
    return [SelectedTask(**item) for item in raw]


def load_task_variants(variants_path: Path) -> list[TaskVariant]:
    raw = json.loads(variants_path.read_text(encoding="utf-8"))
    return [TaskVariant(**item) for item in raw]


def build_task_variants(
    tasks_manifest_path: Path,
    snapshot_manifest_path: Path,
    output_dir: Path,
    *,
    max_obfuscated_per_split: int = 100,
    max_mutants: int = 40,
    seed: int = 42,
) -> tuple[list[TaskVariant], int]:
    """Emit original + Split O obfuscated variants with 1:1 mutant count verification."""
    tasks = load_selected_tasks(tasks_manifest_path)
    snaps = {
        (s.name, s.version): Path(s.extracted_dir)
        for s in load_snapshot_manifest(snapshot_manifest_path)
    }
    output_dir.mkdir(parents=True, exist_ok=True)

    # Deterministically pick up to max_obfuscated_per_split tasks per split (P / C) for Split O
    rng = random.Random(seed)
    by_split: dict[str, list[SelectedTask]] = {}
    for t in tasks:
        by_split.setdefault(t.split, []).append(t)

    obf_target_ids: set[str] = set()
    for split_key in sorted(by_split):
        pool = sorted(by_split[split_key], key=lambda item: item.task_id)
        rng.shuffle(pool)
        for chosen in pool[:max_obfuscated_per_split]:
            obf_target_ids.add(chosen.task_id)

    variants: list[TaskVariant] = []
    mutants_written = 0
    mutants_jsonl = output_dir / "variant_mutants.jsonl"

    with mutants_jsonl.open("w", encoding="utf-8") as mfh:
        for task in tasks:
            pkg_root = snaps.get((task.package, task.version))
            if pkg_root is None:
                continue
            mod_path = pkg_root / task.module_relpath
            if not mod_path.is_file():
                continue
            orig_source = mod_path.read_text(encoding="utf-8")
            orig_mutants = sample_mutants(
                generate_mutants(orig_source, task.function_name),
                max_mutants=max_mutants,
                seed=seed,
            )

            orig_vid = f"{task.task_id}::orig"
            variants.append(
                TaskVariant(
                    variant_id=orig_vid,
                    task_id=task.task_id,
                    package=task.package,
                    version=task.version,
                    split=task.split,
                    obfuscated=False,
                    module_relpath=task.module_relpath,
                    function_name=task.function_name,
                    original_function_name=task.function_name,
                    start_line=task.start_line,
                    end_line=task.end_line,
                    module_source=orig_source,
                    mutants_sampled=len(orig_mutants),
                )
            )
            for m in orig_mutants:
                mfh.write(
                    json.dumps(
                        {
                            "variant_id": orig_vid,
                            "task_id": task.task_id,
                            "mutant_id": m.mutant_id,
                            "operator": m.operator,
                            "line": m.line,
                            "description": m.description,
                            "mutated_source": m.mutated_source,
                        }
                    )
                    + "\n"
                )
                mutants_written += 1

            if task.task_id not in obf_target_ids:
                continue

            obf = obfuscate_function(orig_source, task.function_name)
            fn_node = extract_function_node(obf.obfuscated_source, obf.obfuscated_function)
            obf_all = generate_mutants(obf.obfuscated_source, obf.obfuscated_function)
            obf_mutants = sample_mutants(obf_all, max_mutants=len(orig_mutants), seed=seed)
            if len(obf_mutants) != len(orig_mutants):
                raise ValueError(
                    f"1:1 mutant parity mismatch on {task.task_id}: "
                    f"orig={len(orig_mutants)}, obf={len(obf_mutants)}"
                )

            obf_vid = f"{task.task_id}::obf"
            variants.append(
                TaskVariant(
                    variant_id=obf_vid,
                    task_id=task.task_id,
                    package=task.package,
                    version=task.version,
                    split="O",
                    obfuscated=True,
                    module_relpath=task.module_relpath,
                    function_name=obf.obfuscated_function,
                    original_function_name=task.function_name,
                    start_line=fn_node.lineno,
                    end_line=fn_node.end_lineno or fn_node.lineno,
                    module_source=obf.obfuscated_source,
                    mutants_sampled=len(obf_mutants),
                )
            )
            for m in obf_mutants:
                mfh.write(
                    json.dumps(
                        {
                            "variant_id": obf_vid,
                            "task_id": task.task_id,
                            "mutant_id": m.mutant_id,
                            "operator": m.operator,
                            "line": m.line,
                            "description": m.description,
                            "mutated_source": m.mutated_source,
                        }
                    )
                    + "\n"
                )
                mutants_written += 1

    out_variants = output_dir / "task_variants.json"
    out_variants.write_text(
        json.dumps([asdict(v) for v in variants], indent=2) + "\n", encoding="utf-8"
    )
    return variants, mutants_written
