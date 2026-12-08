"""Which package may import which: `asql.core` <- `asql.dialect` <- `asql.stdlib`.

Read from the source with `ast`, so an import inside a function or under
`TYPE_CHECKING` counts like one at the top of a module: a layer that needs a
name from the one above it, in any of those places, is the cycle this test
keeps out. (`docs/architecture.md` describes the layers.)
"""

from __future__ import annotations

import ast
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "asql"

# layer -> the packages nothing in it imports
FORBIDDEN = {
    "asql.core": ("asql.dialect", "asql.stdlib", "asql.visual_dialect"),
    "asql.dialect": ("asql.stdlib", "asql.visual_dialect"),
}


def _module(path: pathlib.Path) -> str:
    parts = path.relative_to(ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _imported(path: pathlib.Path) -> list[tuple[str, int]]:
    """Every module name `path` imports, absolute, with the line."""
    module = _module(path)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    found: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found += [(alias.name, node.lineno) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package.split(".")
                parent = parent[: len(parent) - node.level + 1]
                base = ".".join([*parent, *([base] if base else [])])
            found.append((base, node.lineno))
            # `from asql import stdlib` names a module too
            found += [(f"{base}.{alias.name}", node.lineno) for alias in node.names]
    return found


def _inside(name: str, package: str) -> bool:
    return name == package or name.startswith(package + ".")


def _breaches(layer: str) -> list[str]:
    folder = ROOT.joinpath(*layer.split("."))
    files = sorted(folder.rglob("*.py"))
    assert files, layer
    return [
        f"{path.relative_to(ROOT)}:{line} imports {name}"
        for path in files
        for name, line in _imported(path)
        if any(_inside(name, banned) for banned in FORBIDDEN[layer])
    ]


@pytest.mark.parametrize("layer", sorted(FORBIDDEN))
def test_a_layer_imports_nothing_from_the_ones_above_it(layer):
    assert _breaches(layer) == []


# What `asql.core` may import of the package it is in. The last two are
# what a `Context` hands a pass (its settings object, the schema): data the
# framework carries and does not read.
CORE_MAY_IMPORT = ("asql.core", "asql.errors", "asql.config", "asql.schema")


def test_the_framework_imports_the_framework():
    folder = PACKAGE / "core"
    others = sorted(
        f"{path.relative_to(ROOT)}:{line} imports {name}"
        for path in folder.rglob("*.py")
        for name, line in _imported(path)
        if _inside(name, "asql")
        and name != "asql"
        and not any(_inside(name, allowed) for allowed in CORE_MAY_IMPORT)
        # `from asql.core import Plugin` also reads as `asql.core.Plugin`
    )
    assert others == []


def test_a_step_is_left_out_of_a_listing_by_its_registration():
    # The registry's description does not know the names the language gives
    # its symbol steps: a registration says it is another spelling.
    from asql.core import Plugin, Registry

    plugin = Plugin("spellings")
    plugin.step("shown", writes=(), doc="A step.")(lambda parser, query: query)
    plugin.step("asql_named", writes=(), doc="Listed, whatever it is called.")(
        lambda parser, query: query
    )
    plugin.step("other", writes=(), doc="A spelling.", listed=False)(
        lambda parser, query: query
    )
    listed = {step["keyword"] for step in Registry([plugin]).describe()["steps"]}
    assert listed == {"shown", "asql_named"}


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


def test_the_walk_sees_local_relative_and_typing_imports(tmp_path, monkeypatch):
    # The check is only as good as what it reads: one of each kind, found.
    source = (
        "import typing as t\n"
        "from . import staging\n"
        "from .. import stdlib\n"
        "if t.TYPE_CHECKING:\n"
        "    from asql.stdlib.settings import plugin\n"
        "def f():\n"
        "    import asql.stdlib.passes\n"
        "    from ..stdlib import steps\n"
    )
    path = PACKAGE / "dialect" / "_layering_probe.py"
    monkeypatch.setattr(pathlib.Path, "read_text", lambda self: source)
    names = {name for name, _ in _imported(path)}
    assert {
        "asql.dialect.staging",
        "asql.stdlib",
        "asql.stdlib.settings",
        "asql.stdlib.passes",
        "asql.stdlib.steps",
    } <= names


def test_the_skeleton_is_given_its_language():
    # `asql.dialect` imports none of `asql.stdlib`; the language is installed
    # in it when `asql` is imported, which importing any submodule does.
    import asql
    from asql.dialect import language
    from asql.stdlib import REGISTRY

    assert asql.ASQL.REGISTRY is REGISTRY
    assert language.installed().registry is REGISTRY
