"""Which module may import which.

The package is in layers, each importing only its own and the ones below
(`LAYERS`), and no two modules import each other, however far round: read
from the source with `ast`, so an import inside a function counts like one
at the top of a module. An import under `TYPE_CHECKING` runs nowhere, so it
makes no cycle, but it still may not point up a layer.
(`docs/architecture.md` describes the layers.)
"""

from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "asql"

# The lowest first. Every module and package directly under `asql/` is in
# one, by name; `asql` is the package's own `__init__`.
LAYERS = {
    "base": (
        "date_differences",
        "dialect_features",
        "expressions",
        "inflection",
    ),
    # The plugin framework and what is built on it alone.
    "framework": (
        "core",
        "_settings_fields",
        "errors",
        "plugins",
        "schema",
        "semantic",
        "column_tracking",
    ),
    # The dialect that knows no language, and the builders its parser calls.
    "skeleton": ("dialect", "functions"),
    "language": ("stdlib",),
    "visual": ("json_schema", "visual_dialect"),
    "api": ("config", "transpile", "asql"),
    "tools": (
        "__main__",
        "cli",
        "editor",
        "playground",
        "settings_fields",
        "skills",
        "testing",
        "ui_schema",
    ),
}
_LEVEL = {name: at for at, names in enumerate(LAYERS.values()) for name in names}

# Imports that point up a layer, each to be removed: the importing file and
# the module it names.
KNOWN_UPWARD: set[tuple[str, str]] = {
    # The standard library's function builders live outside `asql/stdlib/`
    # and raise its diagnostics.
    ("asql/functions.py", "asql.stdlib.diagnostics.dates"),
    ("asql/functions.py", "asql.stdlib.diagnostics.functions"),
    ("asql/functions.py", "asql.stdlib.diagnostics.windows"),
}

# Modules that import each other, each group to be broken.
KNOWN_CYCLES = [
    # `reads_back.reading_dialect` imports the `ASQL` class inside the
    # function, to build a dialect that re-reads what the generator wrote.
    ["asql.dialect.dialect", "asql.dialect.generator", "asql.dialect.reads_back"],
]


def _module(path: pathlib.Path) -> str:
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


MODULES = {_module(path): path for path in sorted(PACKAGE.rglob("*.py"))}


def _imported(path: pathlib.Path, typing: bool = True) -> list[tuple[str, int]]:
    """Every module of the package `path` imports, with the line; without
    `typing`, less those under `if TYPE_CHECKING:`. `from asql.core import
    settings` names the module `asql.core.settings`; `from asql.core import
    Plugin` names `asql.core`, the `__init__` that holds `Plugin`."""
    module = _module(path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    found: list[tuple[str, int]] = []

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            # `if not TYPE_CHECKING:` runs its body; the plain form its `else`.
            negated = isinstance(node.test, ast.UnaryOp)
            runs, typed = (
                (node.body, node.orelse) if negated else (node.orelse, node.body)
            )
            for child in [*runs, *(typed if typing else ())]:
                walk(child)
            return
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package.split(".")
                parent = parent[: len(parent) - node.level + 1]
                base = ".".join([*parent, *([base] if base else [])])
            names = [
                name if (name := f"{base}.{alias.name}") in MODULES else base
                for alias in node.names
            ]
        found.extend((name, node.lineno) for name in names if name in MODULES)
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(ast.parse(path.read_text()))
    return found


def _top(module: str) -> str:
    return module.split(".")[1] if "." in module else module


def test_every_module_is_in_a_layer():
    placed = [name for names in LAYERS.values() for name in names]
    assert sorted(placed) == sorted({_top(module) for module in MODULES})


def test_a_layer_imports_nothing_from_the_ones_above_it():
    upward = {
        (str(path.relative_to(ROOT)), name)
        for module, path in MODULES.items()
        for name, _ in _imported(path)
        if _LEVEL[_top(name)] > _LEVEL[_top(module)]
    }
    assert upward == KNOWN_UPWARD


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """The groups of more than one module that reach each other (Tarjan)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    found: list[list[str]] = []

    def visit(module: str) -> None:
        index[module] = low[module] = len(index)
        stack.append(module)
        for other in sorted(graph[module]):
            if other not in index:
                visit(other)
                low[module] = min(low[module], low[other])
            elif other in stack:
                low[module] = min(low[module], index[other])
        if low[module] == index[module]:
            group = [stack.pop()]
            while group[-1] != module:
                group.append(stack.pop())
            if len(group) > 1:
                found.append(sorted(group))

    for module in graph:
        if module not in index:
            visit(module)
    return sorted(found)


def test_no_two_modules_import_each_other():
    graph = {
        module: {name for name, _ in _imported(path, typing=False)} - {module}
        for module, path in MODULES.items()
    }
    assert _cycles(graph) == KNOWN_CYCLES


def test_a_cycle_is_found():
    graph = {"a": {"b"}, "b": {"c"}, "c": {"a", "d"}, "d": set(), "e": {"e"}}
    assert _cycles(graph) == [["a", "b", "c"]]


# What `asql.core` may import of the package it is in. The last two are
# data the framework carries and does not read: the schema a `Context`
# hands a pass, and the names of the standard settings for a type checker.
CORE_MAY_IMPORT = ("asql.core", "asql.errors", "asql.schema", "asql._settings_fields")


def test_the_framework_imports_the_framework():
    others = sorted(
        f"{path.relative_to(ROOT)}:{line} imports {name}"
        for path in (PACKAGE / "core").rglob("*.py")
        for name, line in _imported(path)
        if not name.startswith(CORE_MAY_IMPORT)
    )
    assert others == []


def test_the_slots_of_a_stage_are_ordered_by_the_dialect():
    # `order by` before the projection is ASQL's staging rule: the
    # framework's stage walks SQL's clauses in SQL's order.
    import asql
    from asql.core.steps import SLOTS, Stage
    from asql.dialect.staging import PipelineStage

    dialect = asql.ASQL()
    tree = dialect.parse("from t order by a select b as a")[0]
    select = next(
        s for s in tree.find_all(asql.dialect.parser.exp.Select) if s.args.get("order")
    )
    assert Stage(select, dialect.REGISTRY).slot_order() == list(SLOTS)
    order = PipelineStage(select, dialect.REGISTRY).slot_order()
    assert order.index("order") < order.index("expressions")


def test_the_walk_sees_local_relative_and_typing_imports(monkeypatch):
    # The check is only as good as what it reads: one of each kind, found.
    source = (
        "import typing as t\n"
        "from . import staging\n"
        "from .. import stdlib\n"
        "from asql.core import Plugin\n"
        "if t.TYPE_CHECKING:\n"
        "    from asql.stdlib.settings import plugin\n"
        "else:\n"
        "    import asql.schema\n"
        "if not t.TYPE_CHECKING:\n"
        "    def g():\n"
        "        import asql.stdlib.syntax\n"
        "else:\n"
        "    import asql.stdlib.shapes\n"
        "def f():\n"
        "    import asql.stdlib.passes\n"
        "    from ..stdlib import steps\n"
    )
    path = PACKAGE / "dialect" / "_layering_probe.py"
    monkeypatch.setattr(pathlib.Path, "read_text", lambda self: source)
    running = {
        "asql.dialect.staging",
        "asql.stdlib",
        "asql.core",
        "asql.schema",
        "asql.stdlib.syntax",
        "asql.stdlib.passes",
        "asql.stdlib.steps",
    }
    assert {name for name, _ in _imported(path, typing=False)} == running
    assert {name for name, _ in _imported(path)} == running | {
        "asql.stdlib.settings",
        "asql.stdlib.shapes",
    }


def test_the_skeleton_is_given_its_language():
    # `asql.dialect` imports none of `asql.stdlib`; the language is installed
    # in it when `asql` is imported, which importing any submodule does.
    import asql
    from asql.dialect import language
    from asql.stdlib import REGISTRY

    assert asql.ASQL.REGISTRY is REGISTRY
    assert language.installed().registry is REGISTRY
