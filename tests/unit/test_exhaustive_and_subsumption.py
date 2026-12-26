"""Unit tests for second-order mutation generation and dynamic subsumption graph analysis."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from mutantbench.analysis.subsumption import analyze_exhaustive_shards, compute_function_dominators
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.second_order import generate_second_order_mutants

_SAMPLE_MODULE = """
def classify_score(x: int, threshold: int) -> int:
    total = x + 1
    if total >= threshold and x > 0:
        return total * 2
    return 0
"""


def test_second_order_mutant_generation_produces_valid_coupled_mutants() -> None:
    foms = generate_mutants(_SAMPLE_MODULE, "classify_score")
    fom_ids = {m.mutant_id for m in foms}
    soms = generate_second_order_mutants(_SAMPLE_MODULE, "classify_score", max_second_order=15)

    assert len(soms) >= 5
    for som in soms:
        assert som.order == 2
        assert "+" in som.operator
        assert som.parent_ids[0] in fom_ids
        assert som.parent_ids[1] in fom_ids
        assert som.parent_ids[0] != som.parent_ids[1]
        assert som.mutated_source != _SAMPLE_MODULE
        ast.parse(som.mutated_source)


def test_dynamic_subsumption_dominators_and_fault_masking_analysis(tmp_path: Path) -> None:
    # m1 killed only by {s1} -> strict dominator
    # m2 killed by {s1, s2} -> subsumed by m1
    # m3 killed by {s1, s2} -> indistinguishable from m2 (subsumed by m1)
    # m4 killed by {s2} -> strict dominator
    # m5 killed by {} -> unkilled (empirical equivalent upper bound)
    total, killed, doms = compute_function_dominators(
        {
            "m1": {"s1"},
            "m2": {"s1", "s2"},
            "m3": {"s1", "s2"},
            "m4": {"s2"},
            "m5": set(),
        }
    )
    assert (total, killed, doms) == (5, 4, 2)

    shard = tmp_path / "shard_000_exhaustive.jsonl"
    rows = [
        # Suite s1 (model A) kills m1 and m2, and coupled SOM m1+m2 survives (fault masking!)
        {
            "variant_id": "v1::orig",
            "generation_id": "g1",
            "model": "m_a",
            "mutant_id": "m1",
            "order": 1,
            "operator": "CRP",
            "parent_ids": [],
            "outcome": "killed",
        },
        {
            "variant_id": "v1::orig",
            "generation_id": "g1",
            "model": "m_a",
            "mutant_id": "m2",
            "order": 1,
            "operator": "ROR",
            "parent_ids": [],
            "outcome": "killed",
        },
        {
            "variant_id": "v1::orig",
            "generation_id": "g1",
            "model": "m_a",
            "mutant_id": "m3",
            "order": 1,
            "operator": "SDL",
            "parent_ids": [],
            "outcome": "survived",
        },
        {
            "variant_id": "v1::orig",
            "generation_id": "g1",
            "model": "m_a",
            "mutant_id": "som1",
            "order": 2,
            "operator": "CRP+ROR",
            "parent_ids": ["m1", "m2"],
            "outcome": "survived",
        },
        # Suite s2 (model B) kills m2 only, and SOM m1+m2 killed
        {
            "variant_id": "v1::orig",
            "generation_id": "g2",
            "model": "m_b",
            "mutant_id": "m1",
            "order": 1,
            "operator": "CRP",
            "parent_ids": [],
            "outcome": "survived",
        },
        {
            "variant_id": "v1::orig",
            "generation_id": "g2",
            "model": "m_b",
            "mutant_id": "m2",
            "order": 1,
            "operator": "ROR",
            "parent_ids": [],
            "outcome": "killed",
        },
        {
            "variant_id": "v1::orig",
            "generation_id": "g2",
            "model": "m_b",
            "mutant_id": "m3",
            "order": 1,
            "operator": "SDL",
            "parent_ids": [],
            "outcome": "survived",
        },
        {
            "variant_id": "v1::orig",
            "generation_id": "g2",
            "model": "m_b",
            "mutant_id": "som1",
            "order": 2,
            "operator": "CRP+ROR",
            "parent_ids": ["m1", "m2"],
            "outcome": "killed",
        },
    ]
    shard.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    rep = analyze_exhaustive_shards([shard], output_report_path=tmp_path / "ex_report.json")
    assert rep["functions_evaluated"] == 1
    assert rep["unique_foms_total"] == 3
    assert rep["unique_foms_killed"] == 2
    assert rep["minimal_dominators_total"] == 1
    assert rep["dominator_ratio"] == 0.5
    assert rep["equivalent_mutant_upper_bound"] == 0.3333
    assert rep["som_both_parents_killed_pairs"] == 1
    assert rep["som_masked_pairs"] == 1
    assert rep["som_fault_masking_rate"] == 1.0
