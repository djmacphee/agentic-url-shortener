"""Static codebase analysis for brownfield work (deterministic, no AI model).

Builds an index of modules, HTTP routes, ORM models and the internal import graph. From that it
computes the blast radius of a proposed change: every module that imports, directly or
transitively, a module the design says it will touch. The design agent receives the index, and the
blast radius is computed by code here, not guessed by the model.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from typing import Any

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def module_name(path: str) -> str:
    mod = path[:-3].replace("/", ".")
    return mod[: -len(".__init__")] if mod.endswith(".__init__") else mod


def build_index(files: dict[str, str], package_prefixes: tuple[str, ...] = ("shortener",)) -> dict:
    modules: dict[str, dict[str, Any]] = {}
    routes: list[dict[str, str]] = []
    models: list[dict[str, Any]] = []
    imports: dict[str, set[str]] = defaultdict(set)

    for path, source in sorted(files.items()):
        if not path.endswith(".py") or not path.startswith(package_prefixes):
            continue
        mod = module_name(path)
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            modules[mod] = {"path": path, "error": f"syntax error line {exc.lineno}"}
            continue
        funcs, classes = [], []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs.append(node.name)
                routes.extend(_routes_of(node, mod))
            elif isinstance(node, ast.ClassDef):
                classes.append(node.name)
                if _is_orm_model(node):
                    models.append({"module": mod, "class": node.name, "columns": _columns(node)})
        for sub in ast.walk(tree):
            if isinstance(sub, ast.ImportFrom) and sub.module and sub.level == 0:
                if sub.module.startswith(package_prefixes):
                    imports[mod].add(sub.module)
            elif isinstance(sub, ast.Import):
                imports[mod].update(
                    a.name for a in sub.names if a.name.startswith(package_prefixes)
                )
        modules[mod] = {
            "path": path, "functions": funcs, "classes": classes,
            "lines": source.count("\n") + 1,
            "doc": (ast.get_docstring(tree) or "").split("\n")[0],
        }

    return {
        "modules": modules,
        "routes": routes,
        "models": models,
        "imports": {k: sorted(v) for k, v in sorted(imports.items())},
    }


def blast_radius(index: dict, changed_modules: list[str]) -> list[str]:
    """Modules that (transitively) depend on any changed module, including the changed ones."""
    reverse: dict[str, set[str]] = defaultdict(set)
    for mod, deps in index.get("imports", {}).items():
        for d in deps:
            reverse[d].add(mod)
    seen: set[str] = set()
    stack = [m for m in changed_modules if m in index.get("modules", {})]
    while stack:
        m = stack.pop()
        if m in seen:
            continue
        seen.add(m)
        stack.extend(reverse.get(m, ()))
    return sorted(seen)


def _routes_of(fn: ast.FunctionDef | ast.AsyncFunctionDef, mod: str) -> list[dict[str, str]]:
    out = []
    for dec in fn.decorator_list:
        if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                and dec.func.attr in HTTP_METHODS and dec.args
                and isinstance(dec.args[0], ast.Constant)):
            out.append({"method": dec.func.attr.upper(), "path": str(dec.args[0].value),
                        "handler": f"{mod}.{fn.name}"})
    return out


def _is_orm_model(node: ast.ClassDef) -> bool:
    return any(
        isinstance(stmt, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "__tablename__" for t in stmt.targets)
        for stmt in node.body
    )


def _columns(node: ast.ClassDef) -> list[str]:
    return [
        stmt.target.id for stmt in node.body
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
    ]
