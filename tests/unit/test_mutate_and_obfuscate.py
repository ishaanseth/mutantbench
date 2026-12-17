"""Unit tests for AST static filter, 8-operator libcst mutation engine, and Split O obfuscator."""

from __future__ import annotations

from mutantbench.config import default_repo_root, load_selection_config
from mutantbench.mutate.engine import generate_mutants
from mutantbench.mutate.sampling import sample_mutants
from mutantbench.obfuscate.rename import obfuscate_function
from mutantbench.select.static_filters import analyze_function

TOY_MODULE = default_repo_root() / "tests" / "fixtures" / "toy_pkg" / "toy_pkg" / "intervals.py"


def test_ast_static_filter_accepts_toy_function_and_rejects_io() -> None:
    cfg = load_selection_config().function_filter
    source = TOY_MODULE.read_text(encoding="utf-8")
    metrics = analyze_function(source, "merge_weighted_intervals", cfg)
    assert metrics.eligible is True
    assert metrics.cyclomatic_complexity >= 7
    assert metrics.forbidden_calls_found == []

    io_source = """
import os
def bad_fn(x: int) -> str:
    if x > 0 and x < 10:
        if x % 2 == 0:
            return os.environ.get("SECRET", "")
    return open("x.txt").read()
"""
    bad = analyze_function(io_source, "bad_fn", cfg)
    assert bad.eligible is False
    assert "open" in bad.forbidden_calls_found
    assert "os.environ.get" in bad.forbidden_calls_found


def test_libcst_mutation_engine_covers_all_8_operators_and_is_function_scoped() -> None:
    source = (
        TOY_MODULE.read_text(encoding="utf-8")
        + "\ndef helper_untouched(a: int) -> int:\n    return a + 1\n"
    )
    mutants = generate_mutants(source, "merge_weighted_intervals")
    assert len(mutants) >= 25

    operators_seen = {m.operator for m in mutants}
    # All 8 planned operators should fire on merge_weighted_intervals
    assert {"AOR", "ROR", "LCR", "CRP", "NEG", "RVR", "SDL", "OBO"}.issubset(operators_seen)

    # Function-scoped check: helper_untouched must never be modified
    for m in mutants:
        assert "def helper_untouched(a: int) -> int:\n    return a + 1" in m.mutated_source

    # Deterministic IDs across repeated calls
    mutants_again = generate_mutants(source, "merge_weighted_intervals")
    assert [m.mutant_id for m in mutants] == [m.mutant_id for m in mutants_again]

    # Stratified sampling cap
    sampled = sample_mutants(mutants, max_mutants=16, seed=42)
    assert len(sampled) == 16
    assert len({m.operator for m in sampled}) >= 6


def test_obfuscator_strips_docstrings_renames_symbols_and_preserves_behavior() -> None:
    source = TOY_MODULE.read_text(encoding="utf-8")
    obf = obfuscate_function(source, "merge_weighted_intervals")
    assert obf.obfuscated_function == "fn_0"
    assert "merge_weighted_intervals" not in obf.obfuscated_source
    assert "Weighted interval merging" not in obf.obfuscated_source
    assert ".append(" in obf.obfuscated_source  # attribute names preserved

    # Dynamically execute obfuscated code and verify identical behavior to reference
    ns: dict[str, object] = {}
    exec(compile(obf.obfuscated_source, "<obf>", "exec"), ns)
    fn_0 = ns["fn_0"]
    assert callable(fn_0)
    assert fn_0([(1, 3, 2.0), (3, 5, 4.0), (10, 11, 1.0), (20, 22, 0.2)], 0.5, 0) == [
        (1, 5, 3.0),
        (10, 11, 1.0),
    ]


def test_obfuscator_preserves_external_keyword_args_and_renames_recursive_kwargs() -> None:
    source = """
from dataclasses import dataclass

@dataclass
class Disclosure:
    title: str
    count: int

def make_disclosure(title: str, n: int) -> Disclosure:
    if n <= 0:
        count = 0
        return Disclosure(title=title, count=count)
    prev = make_disclosure(title=title, n=n - 1)
    count = prev.count + 1
    return Disclosure(title=title, count=count)
"""
    obf = obfuscate_function(source, "make_disclosure")
    assert obf.obfuscated_function == "fn_0"
    assert "Disclosure(title=arg_0, count=" in obf.obfuscated_source
    assert "fn_0(arg_0=arg_0, arg_1=" in obf.obfuscated_source

    ns: dict[str, object] = {}
    exec(compile(obf.obfuscated_source, "<obf_kw>", "exec"), ns)
    fn_0 = ns["fn_0"]
    disclosure_cls = ns["Disclosure"]
    assert callable(fn_0)
    assert callable(disclosure_cls)
    assert fn_0("ok", 3) == disclosure_cls(title="ok", count=3)
