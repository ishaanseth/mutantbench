"""Deterministic operator-stratified mutant sampling."""

from __future__ import annotations

import random
from collections import defaultdict

from mutantbench.mutate.operators import OPERATOR_CODES, Mutant


def sample_mutants(
    mutants: list[Mutant],
    *,
    max_mutants: int = 40,
    seed: int = 42,
) -> list[Mutant]:
    """Stratified round-robin sampling across mutation operators with fixed RNG seed."""
    if len(mutants) <= max_mutants:
        return list(mutants)

    rng = random.Random(seed)
    buckets: dict[str, list[Mutant]] = defaultdict(list)
    for m in mutants:
        buckets[m.operator].append(m)

    for op in buckets:
        buckets[op].sort(key=lambda item: (item.line, item.mutant_id))
        rng.shuffle(buckets[op])

    selected: list[Mutant] = []
    ordered_ops = [op for op in OPERATOR_CODES if buckets.get(op)]
    for op in sorted(buckets):
        if op not in ordered_ops:
            ordered_ops.append(op)

    while len(selected) < max_mutants:
        progressed = False
        for op in ordered_ops:
            if buckets[op] and len(selected) < max_mutants:
                selected.append(buckets[op].pop(0))
                progressed = True
        if not progressed:
            break

    return sorted(selected, key=lambda item: (item.line, item.operator, item.mutant_id))
