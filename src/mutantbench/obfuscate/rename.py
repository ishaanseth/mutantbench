"""libcst obfuscator for Split O: renames function/params/locals and strips docstrings/comments."""

from __future__ import annotations

import ast
from dataclasses import dataclass

import libcst as cst


@dataclass(frozen=True)
class ObfuscationResult:
    original_function: str
    obfuscated_function: str
    symbol_map: dict[str, str]
    obfuscated_source: str


def _collect_local_symbols(
    source: str, function_name: str
) -> tuple[list[str], list[str], list[str]]:
    tree = ast.parse(source)
    target: ast.FunctionDef | None = None
    private_globals: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            target = node
        elif isinstance(node, ast.FunctionDef) and node.name.startswith("_"):
            private_globals.append(node.name)
    if target is None:
        raise ValueError(f"Function '{function_name}' not found")

    params = [
        arg.arg
        for arg in (
            list(target.args.posonlyargs)
            + list(target.args.args)
            + list(target.args.kwonlyargs)
            + ([target.args.vararg] if target.args.vararg else [])
            + ([target.args.kwarg] if target.args.kwarg else [])
        )
    ]
    locals_set: list[str] = []
    param_set = set(params)
    for sub in ast.walk(target):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
            if sub.id not in param_set and sub.id not in locals_set:
                locals_set.append(sub.id)
    return params, locals_set, sorted(set(private_globals))


class _ObfuscateTransformer(cst.CSTTransformer):
    def __init__(self, target_function: str, symbol_map: dict[str, str]) -> None:
        self.target_function = target_function
        self.symbol_map = symbol_map
        self._in_target = False
        self._call_stack: list[str | None] = []

    def visit_Import(self, node: cst.Import) -> bool:
        return False

    def visit_ImportFrom(self, node: cst.ImportFrom) -> bool:
        return False

    def visit_Call(self, node: cst.Call) -> bool:
        callee = node.func.value if isinstance(node.func, cst.Name) else None
        self._call_stack.append(callee)
        return True

    def leave_Call(self, original_node: cst.Call, updated_node: cst.Call) -> cst.Call:
        if self._call_stack:
            self._call_stack.pop()
        return updated_node

    def leave_Arg(self, original_node: cst.Arg, updated_node: cst.Arg) -> cst.Arg:
        if original_node.keyword is None:
            return updated_node
        if self._in_target and self._call_stack and self._call_stack[-1] == self.target_function:
            kw = original_node.keyword.value
            mapped = self.symbol_map.get(kw, kw)
            return updated_node.with_changes(keyword=cst.Name(mapped))
        # Preserve external callee keyword names (e.g. Disclosure(title=loc_2)).
        return updated_node.with_changes(keyword=original_node.keyword)

    def leave_TrailingWhitespace(
        self,
        original_node: cst.TrailingWhitespace,
        updated_node: cst.TrailingWhitespace,
    ) -> cst.TrailingWhitespace:
        return updated_node.with_changes(comment=None)

    def leave_EmptyLine(
        self, original_node: cst.EmptyLine, updated_node: cst.EmptyLine
    ) -> cst.EmptyLine:
        return updated_node.with_changes(comment=None)

    def visit_FunctionDef(self, node: cst.FunctionDef) -> bool:
        if node.name.value == self.target_function:
            self._in_target = True
        return True

    def leave_FunctionDef(
        self, original_node: cst.FunctionDef, updated_node: cst.FunctionDef
    ) -> cst.FunctionDef:
        was_target = original_node.name.value == self.target_function
        new_name = self.symbol_map.get(original_node.name.value, original_node.name.value)
        body = updated_node.body
        if isinstance(body, cst.IndentedBlock) and body.body:
            first = body.body[0]
            if (
                isinstance(first, cst.SimpleStatementLine)
                and len(first.body) == 1
                and isinstance(first.body[0], cst.Expr)
                and isinstance(first.body[0].value, cst.SimpleString)
            ):
                remaining = list(body.body[1:]) or [cst.SimpleStatementLine([cst.Pass()])]
                body = body.with_changes(body=remaining)
        if was_target:
            self._in_target = False
        return updated_node.with_changes(name=cst.Name(new_name), body=body)

    def leave_Module(self, original_node: cst.Module, updated_node: cst.Module) -> cst.Module:
        if updated_node.body:
            first = updated_node.body[0]
            if (
                isinstance(first, cst.SimpleStatementLine)
                and len(first.body) == 1
                and isinstance(first.body[0], cst.Expr)
                and isinstance(first.body[0].value, cst.SimpleString)
            ):
                return updated_node.with_changes(body=list(updated_node.body[1:]))
        return updated_node

    def leave_Param(self, original_node: cst.Param, updated_node: cst.Param) -> cst.Param:
        if self._in_target and original_node.name.value in self.symbol_map:
            return updated_node.with_changes(
                name=cst.Name(self.symbol_map[original_node.name.value])
            )
        return updated_node

    def leave_Attribute(
        self, original_node: cst.Attribute, updated_node: cst.Attribute
    ) -> cst.Attribute:
        # Preserve attribute names (e.g. `.append`, `.sort`) even if a local shares the name.
        return updated_node.with_changes(attr=original_node.attr)

    def leave_Name(self, original_node: cst.Name, updated_node: cst.Name) -> cst.Name:
        if self._in_target and original_node.value in self.symbol_map:
            return updated_node.with_changes(value=self.symbol_map[original_node.value])
        return updated_node


def obfuscate_function(source: str, function_name: str) -> ObfuscationResult:
    """Deterministically obfuscate ``function_name`` for Split O contamination testing."""
    params, local_vars, private_globals = _collect_local_symbols(source, function_name)
    symbol_map: dict[str, str] = {function_name: "fn_0"}
    for idx, p in enumerate(params):
        symbol_map[p] = f"arg_{idx}"
    for idx, lv in enumerate(local_vars):
        symbol_map[lv] = f"loc_{idx}"
    for idx, pg in enumerate(private_globals):
        symbol_map[pg] = f"_priv_{idx}"

    tree = cst.parse_module(source)
    obfuscated_tree = tree.visit(_ObfuscateTransformer(function_name, symbol_map))
    obf_code = obfuscated_tree.code
    ast.parse(obf_code)
    return ObfuscationResult(
        original_function=function_name,
        obfuscated_function="fn_0",
        symbol_map=symbol_map,
        obfuscated_source=obf_code,
    )
