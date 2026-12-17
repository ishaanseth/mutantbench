"""4-block prefix-ordered prompt builder optimized for same-model Gemini implicit caching."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
_CODE_FENCE_RE = re.compile(r"```(?:python)?\s*\n(.*?)```", re.DOTALL)
_UNCLOSED_FENCE_RE = re.compile(r"```(?:python)?\s*\n(.*)", re.DOTALL)


@dataclass(frozen=True)
class PromptSpec:
    package: str
    task_id: str
    module_import_path: str
    function_name: str
    readme_excerpt: str
    public_signatures: list[str]
    module_source: str


@dataclass(frozen=True)
class BuiltPrompt:
    package: str
    task_id: str
    system_block: str
    package_block: str
    target_block: str
    suffix_block: str

    @property
    def full_prompt(self) -> str:
        return (
            f"{self.system_block}\n\n"
            f"{self.package_block}\n\n"
            f"{self.target_block}\n\n"
            f"{self.suffix_block}"
        )

    @property
    def estimated_tokens(self) -> int:
        return max(len(self.full_prompt) // 4, 1)


def load_system_instructions(template_name: str = "system_v1.txt") -> str:
    return (TEMPLATES_DIR / template_name).read_text(encoding="utf-8").strip()


def build_prompt(spec: PromptSpec, template_name: str = "system_v1.txt") -> BuiltPrompt:
    """Assemble byte-stable prefix blocks:
    1. Static system & instructions block (byte-identical per model)
    2. Package context block (byte-identical for every task in the package)
    3. Target module excerpt + function
    4. Short task-specific suffix
    """
    system_block = load_system_instructions(template_name)

    sigs_text = "\n".join(f"- `{s}`" for s in sorted(spec.public_signatures))
    package_block = (
        f"## Package Context: {spec.package}\n\n"
        f"### README Excerpt\n{spec.readme_excerpt.strip()}\n\n"
        f"### Public API Signatures\n{sigs_text}"
    )

    target_block = (
        f"## Target Module: `{spec.module_import_path}`\n\n"
        f"```python\n{spec.module_source.strip()}\n```"
    )

    suffix_block = (
        f"## Task `{spec.task_id}`\n"
        f"Write comprehensive pytest unit tests importing `{spec.function_name}` from "
        f"`{spec.module_import_path}`."
    )

    return BuiltPrompt(
        package=spec.package,
        task_id=spec.task_id,
        system_block=system_block,
        package_block=package_block,
        target_block=target_block,
        suffix_block=suffix_block,
    )


def _salvage_truncated_python(code: str) -> str:
    """Return ``code`` if valid Python, else trim a truncated tail back to the last valid test."""
    stripped = code.strip()
    if not stripped:
        return "\n"
    try:
        ast.parse(stripped)
        return stripped + "\n"
    except SyntaxError:
        pass

    lines = stripped.splitlines()
    max_trim = min(25, max(0, len(lines) - 1))
    for trim in range(1, max_trim + 1):
        prefix = "\n".join(lines[:-trim]).rstrip()
        if not prefix or "def test_" not in prefix:
            break
        try:
            ast.parse(prefix)
            return prefix + "\n"
        except SyntaxError:
            continue
    return stripped + "\n"


def extract_python_code(response_text: str) -> str:
    """Extract Python source code from a closed/unclosed markdown block or raw model response."""
    match = _CODE_FENCE_RE.search(response_text)
    if match:
        return _salvage_truncated_python(match.group(1))
    unclosed = _UNCLOSED_FENCE_RE.search(response_text)
    if unclosed:
        return _salvage_truncated_python(unclosed.group(1))
    return _salvage_truncated_python(response_text)
