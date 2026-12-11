"""Fail when any module, class, function or method has no docstring.

    python scripts/check_docstrings.py [PATH ...]

Ruff's D1xx rules only cover public definitions. This check enforces rule 1.1 of
docs/CODING_STANDARD.md: every definition, private and nested ones included, has a
docstring. The one exemption is ``__init__``, whose arguments are documented in the class
docstring.

With no arguments it checks every tracked package in the repository. Exits 1 and lists each
undocumented definition as ``path:line: kind name`` when any is found, 0 otherwise.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATHS = ("agents", "dashboard", "evals", "orchestrator", "scripts", "shortener", "tests")
EXEMPT_NAMES = frozenset({"__init__"})


def iter_python_files(paths: list[Path]) -> Iterator[Path]:
    """Yield every Python file under the given files and directories, in sorted order.

    Args:
        paths: Files and directories to search. Missing paths are skipped.

    Yields:
        Each ``.py`` file found, excluding ``__pycache__`` directories.
    """
    for path in paths:
        if path.is_file() and path.suffix == ".py":
            yield path
        elif path.is_dir():
            for found in sorted(path.rglob("*.py")):
                if "__pycache__" not in found.parts:
                    yield found


def undocumented(source: str) -> Iterator[tuple[int, str, str]]:
    """Find the definitions in one module's source that have no docstring.

    Args:
        source: The module's Python source text.

    Yields:
        ``(line, kind, name)`` for the module itself (line 1) and for each class, function
        or method without a docstring. ``kind`` is ``module``, ``class`` or ``def``.
    """
    tree = ast.parse(source)
    if not ast.get_docstring(tree):
        yield 1, "module", "<module>"
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            if node.name in EXEMPT_NAMES or ast.get_docstring(node):
                continue
            kind = "class" if isinstance(node, ast.ClassDef) else "def"
            yield node.lineno, kind, node.name


def main(argv: list[str]) -> int:
    """Check the given paths (or the default packages) and report missing docstrings.

    Args:
        argv: Command-line arguments after the program name: paths to check.

    Returns:
        The process exit code: 1 if any definition lacks a docstring, otherwise 0.
    """
    paths = [Path(a) for a in argv] or [ROOT / p for p in DEFAULT_PATHS]
    missing = 0
    checked = 0
    for path in iter_python_files(paths):
        checked += 1
        for line, kind, name in undocumented(path.read_text(encoding="utf-8")):
            missing += 1
            try:
                shown = path.resolve().relative_to(ROOT).as_posix()
            except ValueError:
                shown = path.as_posix()
            print(f"{shown}:{line}: {kind} {name} has no docstring")
    print(f"{missing} undocumented definition(s) in {checked} file(s)")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
