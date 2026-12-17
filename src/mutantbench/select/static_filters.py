"""Deterministic AST static filters: LOC, McCabe cyclomatic complexity, and forbidden I/O."""

from __future__ import annotations

import ast
from dataclasses import dataclass

from mutantbench.config import FunctionFilterConfig


@dataclass(frozen=True)
class FunctionMetrics:
    name: str
    start_line: int
    end_line: int
    loc: int
    cyclomatic_complexity: int
    forbidden_calls_found: list[str]
    signature: str
    eligible: bool
    rejection_reasons: list[str]


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return None


def compute_cyclomatic_complexity(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Compute McCabe cyclomatic complexity for a Python function AST node."""
    complexity = 1
    for node in ast.walk(func_node):
        if isinstance(
            node,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.ExceptHandler,
                ast.With,
                ast.AsyncWith,
                ast.IfExp,
            ),
        ):
            complexity += 1
        elif isinstance(node, ast.BoolOp):
            complexity += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            complexity += 1 + len(node.ifs)
    return complexity


def find_forbidden_io(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    forbidden_calls: list[str],
) -> list[str]:
    """Scan function body for calls or attribute accesses matching forbidden I/O patterns."""
    found: set[str] = set()
    for node in ast.walk(func_node):
        name: str | None = None
        if isinstance(node, ast.Call):
            name = _dotted_name(node.func)
        elif isinstance(node, ast.Attribute):
            name = _dotted_name(node)
        if name is None:
            continue
        for pat in forbidden_calls:
            if name == pat or name.startswith(f"{pat}."):
                found.add(name)
    return sorted(found)


def extract_function_node(source: str, function_name: str) -> ast.FunctionDef:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            return node
    raise ValueError(f"Top-level function '{function_name}' not found in source")


def analyze_function(
    source: str,
    function_name: str,
    cfg: FunctionFilterConfig,
) -> FunctionMetrics:
    """Inspect a top-level function and evaluate static filter eligibility."""
    node = extract_function_node(source, function_name)
    start = node.lineno
    end = node.end_lineno or start
    lines = source.splitlines()[start - 1 : end]
    loc = sum(1 for ln in lines if ln.strip() and not ln.strip().startswith("#"))
    cc = compute_cyclomatic_complexity(node)
    forbidden = find_forbidden_io(node, cfg.forbidden_calls)

    reasons: list[str] = []
    if loc < cfg.min_loc or loc > cfg.max_loc:
        reasons.append(f"LOC {loc} outside [{cfg.min_loc}, {cfg.max_loc}]")
    if cc < cfg.min_cyclomatic_complexity:
        reasons.append(f"cyclomatic complexity {cc} < {cfg.min_cyclomatic_complexity}")
    if forbidden:
        reasons.append(f"forbidden I/O detected: {', '.join(forbidden)}")

    sig = ast.unparse(node).splitlines()[0]
    return FunctionMetrics(
        name=function_name,
        start_line=start,
        end_line=end,
        loc=loc,
        cyclomatic_complexity=cc,
        forbidden_calls_found=forbidden,
        signature=sig,
        eligible=len(reasons) == 0,
        rejection_reasons=reasons,
    )


def extract_public_signatures(source: str) -> list[str]:
    """Return top-level public function and class headers for prompt package context."""
    tree = ast.parse(source)
    sigs: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith(
            "_"
        ):
            header = ast.unparse(node).splitlines()[0]
            sigs.append(header)
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            sigs.append(f"class {node.name}:")
    return sigs
