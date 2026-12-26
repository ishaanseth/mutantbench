"""Coupled Second-Order Mutant (SOM) generator built on function-scoped libcst sites."""

from __future__ import annotations

import ast
import random
from dataclasses import dataclass

import libcst as cst
from libcst.metadata import MetadataWrapper

from mutantbench.mutate.engine import _SiteCollector
from mutantbench.mutate.operators import Mutant, make_mutant_id


@dataclass(frozen=True)
class SecondOrderMutant:
    mutant_id: str
    function_name: str
    operator: str
    line: int
    description: str
    mutated_source: str
    parent_ids: tuple[str, str]
    order: int = 2

    def as_mutant(self) -> Mutant:
        return Mutant(
            mutant_id=self.mutant_id,
            function_name=self.function_name,
            operator=self.operator,
            line=self.line,
            description=self.description,
            mutated_source=self.mutated_source,
        )


class _DualNodeReplacer(cst.CSTTransformer):
    def __init__(
        self,
        node_a: cst.CSTNode,
        repl_a: cst.CSTNode,
        node_b: cst.CSTNode,
        repl_b: cst.CSTNode,
    ) -> None:
        self._id_a = id(node_a)
        self._repl_a = repl_a
        self._id_b = id(node_b)
        self._repl_b = repl_b
        self.replaced_a = False
        self.replaced_b = False

    def on_leave(self, original_node: cst.CSTNode, updated_node: cst.CSTNode) -> cst.CSTNode:
        oid = id(original_node)
        if not self.replaced_a and oid == self._id_a:
            self.replaced_a = True
            return self._repl_a
        if not self.replaced_b and oid == self._id_b:
            self.replaced_b = True
            return self._repl_b
        return updated_node


def generate_second_order_mutants(
    source: str,
    function_name: str,
    *,
    max_second_order: int = 40,
    seed: int = 42,
) -> list[SecondOrderMutant]:
    """Generate up to ``max_second_order`` coupled second-order mutants on distinct lines.

    Prioritizes pairs across distinct operator families (e.g. CRP+ROR, AOR+SDL) and distinct
    source lines so both mutations compose cleanly in a single libcst tree pass.
    """
    wrapper = MetadataWrapper(cst.parse_module(source))
    collector = _SiteCollector(target_function=function_name)
    wrapper.visit(collector)
    sites = collector.sites
    if len(sites) < 2 or max_second_order <= 0:
        return []

    # Build deterministic parent IDs matching generate_mutants()
    parent_ids: list[str] = [
        make_mutant_id(function_name, s.operator, s.line, f"{s.description} (#{idx})")
        for idx, s in enumerate(sites)
    ]

    diff_op_pairs: list[tuple[int, int]] = []
    same_op_pairs: list[tuple[int, int]] = []
    for i in range(len(sites)):
        for j in range(i + 1, len(sites)):
            if sites[i].line == sites[j].line:
                continue
            if sites[i].operator != sites[j].operator:
                diff_op_pairs.append((i, j))
            else:
                same_op_pairs.append((i, j))

    rng = random.Random(seed)
    rng.shuffle(diff_op_pairs)
    rng.shuffle(same_op_pairs)
    candidate_pairs = diff_op_pairs + same_op_pairs

    out: list[SecondOrderMutant] = []
    seen_ids: set[str] = set()
    for i, j in candidate_pairs:
        if len(out) >= max_second_order:
            break
        sa, sb = sites[i], sites[j]
        replacer = _DualNodeReplacer(sa.node, sa.replacement, sb.node, sb.replacement)
        mutated_tree = wrapper.module.visit(replacer)
        if not (replacer.replaced_a and replacer.replaced_b):
            continue
        code = mutated_tree.code
        if code == source:
            continue
        try:
            ast.parse(code)
        except SyntaxError:
            continue

        op_pair = "+".join(sorted((sa.operator, sb.operator)))
        desc = f"{sa.description} + {sb.description}"
        som_id = make_mutant_id(
            function_name,
            f"SOM:{op_pair}",
            min(sa.line, sb.line),
            f"{parent_ids[i]}+{parent_ids[j]}",
        )
        if som_id in seen_ids:
            continue
        seen_ids.add(som_id)
        out.append(
            SecondOrderMutant(
                mutant_id=som_id,
                function_name=function_name,
                operator=op_pair,
                line=min(sa.line, sb.line),
                description=desc,
                mutated_source=code,
                parent_ids=(parent_ids[i], parent_ids[j]),
            )
        )
    return out
