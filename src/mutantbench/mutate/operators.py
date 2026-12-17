"""Mutation operator tables and Mutant data model."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import libcst as cst

OPERATOR_CODES = ("AOR", "ROR", "LCR", "CRP", "NEG", "RVR", "SDL", "OBO")


@dataclass(frozen=True)
class Mutant:
    mutant_id: str
    function_name: str
    operator: str
    line: int
    description: str
    mutated_source: str


def make_mutant_id(function_name: str, operator: str, line: int, description: str) -> str:
    raw = f"{function_name}:{operator}:{line}:{description}".encode()
    return hashlib.sha256(raw).hexdigest()[:12]


def aor_replacement(op: cst.BaseBinaryOp) -> tuple[cst.BaseBinaryOp, str] | None:
    """Arithmetic Operator Replacement (AOR)."""
    if isinstance(op, cst.Add):
        return cst.Subtract(), "+ -> -"
    if isinstance(op, cst.Subtract):
        return cst.Add(), "- -> +"
    if isinstance(op, cst.Multiply):
        return cst.FloorDivide(), "* -> //"
    if isinstance(op, cst.Divide):
        return cst.Multiply(), "/ -> *"
    if isinstance(op, cst.FloorDivide):
        return cst.Multiply(), "// -> *"
    if isinstance(op, cst.Modulo):
        return cst.Multiply(), "% -> *"
    return None


def ror_replacement(op: cst.BaseCompOp) -> tuple[cst.BaseCompOp, str] | None:
    """Relational Operator Replacement (ROR)."""
    if isinstance(op, cst.LessThan):
        return cst.LessThanEqual(), "< -> <="
    if isinstance(op, cst.LessThanEqual):
        return cst.LessThan(), "<= -> <"
    if isinstance(op, cst.GreaterThan):
        return cst.GreaterThanEqual(), "> -> >="
    if isinstance(op, cst.GreaterThanEqual):
        return cst.GreaterThan(), ">= -> >"
    if isinstance(op, cst.Equal):
        return cst.NotEqual(), "== -> !="
    if isinstance(op, cst.NotEqual):
        return cst.Equal(), "!= -> =="
    return None


def lcr_replacement(op: cst.BaseBooleanOp) -> tuple[cst.BaseBooleanOp, str] | None:
    """Logical Connector Replacement (LCR)."""
    if isinstance(op, cst.And):
        return cst.Or(), "and -> or"
    if isinstance(op, cst.Or):
        return cst.And(), "or -> and"
    return None
