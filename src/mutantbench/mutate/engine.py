"""Function-scoped libcst mutation generator supporting AOR/ROR/LCR/CRP/NEG/RVR/SDL/OBO."""

from __future__ import annotations

import ast
from dataclasses import dataclass

import libcst as cst
from libcst.metadata import MetadataWrapper, PositionProvider

from mutantbench.mutate.operators import (
    Mutant,
    aor_replacement,
    lcr_replacement,
    make_mutant_id,
    ror_replacement,
)


@dataclass(frozen=True)
class _MutationSite:
    operator: str
    node: cst.CSTNode
    line: int
    description: str
    replacement: cst.CSTNode


class _SiteCollector(cst.CSTVisitor):
    METADATA_DEPENDENCIES = (PositionProvider,)

    def __init__(self, target_function: str) -> None:
        self.target_function = target_function
        self._depth = 0
        self.sites: list[_MutationSite] = []

    def _line(self, node: cst.CSTNode) -> int:
        pos = self.get_metadata(PositionProvider, node, default=None)
        return int(pos.start.line) if pos is not None else 0

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if self._depth == 0 and node.name.value == self.target_function:
            self._depth = 1
            return True
        if self._depth > 0:
            self._depth += 1
            return True
        return False

    def leave_FunctionDef(self, original_node: cst.FunctionDef) -> None:
        if self._depth > 0:
            self._depth -= 1

    def _inside(self) -> bool:
        return self._depth > 0

    def visit_BinaryOperation(self, node: cst.BinaryOperation) -> bool:
        if not self._inside():
            return False
        res = aor_replacement(node.operator)
        if res is not None:
            new_op, desc = res
            self.sites.append(
                _MutationSite(
                    operator="AOR",
                    node=node,
                    line=self._line(node),
                    description=desc,
                    replacement=node.with_changes(operator=new_op),
                )
            )
        return True

    def visit_ComparisonTarget(self, node: cst.ComparisonTarget) -> bool:
        if not self._inside():
            return False
        res = ror_replacement(node.operator)
        if res is not None:
            new_op, desc = res
            self.sites.append(
                _MutationSite(
                    operator="ROR",
                    node=node,
                    line=self._line(node),
                    description=desc,
                    replacement=node.with_changes(operator=new_op),
                )
            )
        return True

    def visit_BooleanOperation(self, node: cst.BooleanOperation) -> bool:
        if not self._inside():
            return False
        res = lcr_replacement(node.operator)
        if res is not None:
            new_op, desc = res
            self.sites.append(
                _MutationSite(
                    operator="LCR",
                    node=node,
                    line=self._line(node),
                    description=desc,
                    replacement=node.with_changes(operator=new_op),
                )
            )
        return True

    def visit_Integer(self, node: cst.Integer) -> bool:
        if not self._inside():
            return False
        try:
            val = int(node.value, 0)
        except ValueError:
            return False
        new_val = val + 1
        self.sites.append(
            _MutationSite(
                operator="CRP",
                node=node,
                line=self._line(node),
                description=f"int {val} -> {new_val}",
                replacement=node.with_changes(value=str(new_val)),
            )
        )
        return False

    def visit_Float(self, node: cst.Float) -> bool:
        if not self._inside():
            return False
        try:
            val = float(node.value)
        except ValueError:
            return False
        new_val = round(val + 1.0, 6)
        self.sites.append(
            _MutationSite(
                operator="CRP",
                node=node,
                line=self._line(node),
                description=f"float {val} -> {new_val}",
                replacement=node.with_changes(value=str(new_val)),
            )
        )
        return False

    def visit_Name(self, node: cst.Name) -> bool:
        if not self._inside():
            return False
        if node.value == "True":
            self.sites.append(
                _MutationSite(
                    operator="CRP",
                    node=node,
                    line=self._line(node),
                    description="True -> False",
                    replacement=node.with_changes(value="False"),
                )
            )
        elif node.value == "False":
            self.sites.append(
                _MutationSite(
                    operator="CRP",
                    node=node,
                    line=self._line(node),
                    description="False -> True",
                    replacement=node.with_changes(value="True"),
                )
            )
        return False

    def visit_If(self, node: cst.If) -> bool:
        if not self._inside():
            return False
        negated = cst.UnaryOperation(
            operator=cst.Not(whitespace_after=cst.SimpleWhitespace(" ")),
            expression=node.test.with_changes(
                lpar=[cst.LeftParen()],
                rpar=[cst.RightParen()],
            ),
        )
        self.sites.append(
            _MutationSite(
                operator="NEG",
                node=node,
                line=self._line(node),
                description="negate if condition",
                replacement=node.with_changes(test=negated),
            )
        )
        return True

    def visit_Return(self, node: cst.Return) -> bool:
        if not self._inside():
            return False
        if node.value is not None and not (
            isinstance(node.value, cst.Name) and node.value.value == "None"
        ):
            self.sites.append(
                _MutationSite(
                    operator="RVR",
                    node=node,
                    line=self._line(node),
                    description="return value -> return None",
                    replacement=node.with_changes(value=cst.Name("None")),
                )
            )
        return True

    def visit_Call(self, node: cst.Call) -> bool:
        if not self._inside():
            return False
        # Boundary off-by-one (OBO) on range(start, stop) or range(stop)
        if isinstance(node.func, cst.Name) and node.func.value == "range" and node.args:
            args = list(node.args)
            if len(args) == 1:
                new_expr = cst.BinaryOperation(
                    left=args[0].value,
                    operator=cst.Subtract(),
                    right=cst.Integer("1"),
                )
                args[0] = args[0].with_changes(value=new_expr)
                desc = "range(stop) -> range(stop - 1)"
            else:
                new_expr = cst.BinaryOperation(
                    left=args[0].value,
                    operator=cst.Add(),
                    right=cst.Integer("1"),
                )
                args[0] = args[0].with_changes(value=new_expr)
                desc = "range(start, ...) -> range(start + 1, ...)"
            self.sites.append(
                _MutationSite(
                    operator="OBO",
                    node=node,
                    line=self._line(node),
                    description=desc,
                    replacement=node.with_changes(args=args),
                )
            )
        return True

    def visit_SimpleStatementLine(self, node: cst.SimpleStatementLine) -> bool:
        if not self._inside():
            return False
        if len(node.body) != 1:
            return True
        stmt = node.body[0]
        # Skip docstrings, pass, return, and raise (RVR handles return; avoid trivial syntax issues)
        if isinstance(stmt, (cst.Pass, cst.Return, cst.Raise)):
            return True
        if isinstance(stmt, cst.Expr) and isinstance(stmt.value, cst.SimpleString):
            return True
        self.sites.append(
            _MutationSite(
                operator="SDL",
                node=node,
                line=self._line(node),
                description="delete statement -> pass",
                replacement=node.with_changes(body=[cst.Pass()]),
            )
        )
        return True


class _SingleNodeReplacer(cst.CSTTransformer):
    def __init__(self, target_node: cst.CSTNode, replacement: cst.CSTNode) -> None:
        self._target_id = id(target_node)
        self._replacement = replacement
        self.replaced = False

    def on_leave(self, original_node: cst.CSTNode, updated_node: cst.CSTNode) -> cst.CSTNode:
        if not self.replaced and id(original_node) == self._target_id:
            self.replaced = True
            return self._replacement
        return updated_node


def generate_mutants(source: str, function_name: str) -> list[Mutant]:
    """Generate all syntactically valid, function-scoped libcst mutants for ``function_name``."""
    wrapper = MetadataWrapper(cst.parse_module(source))
    collector = _SiteCollector(target_function=function_name)
    wrapper.visit(collector)

    mutants: list[Mutant] = []
    seen_ids: set[str] = set()
    for idx, site in enumerate(collector.sites):
        replacer = _SingleNodeReplacer(site.node, site.replacement)
        mutated_tree = wrapper.module.visit(replacer)
        if not replacer.replaced:
            continue
        mutated_code = mutated_tree.code
        if mutated_code == source:
            continue
        try:
            ast.parse(mutated_code)
        except SyntaxError:
            continue
        desc = f"{site.description} (#{idx})"
        mid = make_mutant_id(function_name, site.operator, site.line, desc)
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        mutants.append(
            Mutant(
                mutant_id=mid,
                function_name=function_name,
                operator=site.operator,
                line=site.line,
                description=site.description,
                mutated_source=mutated_code,
            )
        )
    return mutants
