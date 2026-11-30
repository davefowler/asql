"""Checking a plugin against the contracts ASQL holds itself to.

    from asql.testing import check_plugin

    def test_my_plugin():
        check_plugin(plugin, ["from orders top 5 by amount", ...])

For each example query, with the plugin loaded:

1. it compiles for every target;
2. the SQL it compiles to parses as that target's SQL;
3. compiling it twice gives the same SQL;
4. it survives ASQL → visual JSON → ASQL with its meaning intact
   (the contract `tests/test_visual_roundtrip.py` holds for ASQL itself).
"""

from __future__ import annotations

import json
import typing as t

import sqlglot
from sqlglot import exp

from asql.core import Plugin
from asql.dialect import ASQL
from asql.errors import ASQLError
from asql.json_schema import json_to_asql
from asql.plugins import load_all
from asql.transpile import transpile
from asql.visual_dialect import VisualASQL

DEFAULT_TARGETS = ("duckdb", "postgres", "snowflake", "bigquery")


class PluginCheckError(AssertionError):
    """One or more examples failed; `failures` lists (example, problem)."""

    def __init__(self, failures: list[tuple[str, str]]) -> None:
        self.failures = failures
        lines = [f"{len(failures)} plugin check(s) failed:"]
        for example, problem in failures:
            lines += ["", f"  {example.strip()}", f"    {problem}"]
        super().__init__("\n".join(lines))


def check_plugin(
    plugins: Plugin | str | t.Sequence[Plugin | str],
    examples: t.Sequence[str],
    *,
    targets: t.Sequence[str] = DEFAULT_TARGETS,
    schema: t.Any = None,
    **settings: t.Any,
) -> None:
    """Run every example through the checks in this module's docstring and
    raise `PluginCheckError` naming each one that fails.

    `plugins` is one plugin or several (objects or names); `settings` are
    passed to the dialect, as to `asql.transpile`.
    """
    if isinstance(plugins, (Plugin, str)):
        plugins = [plugins]
    loaded = load_all(plugins)
    dialect = ASQL.with_plugins(loaded)
    visual = VisualASQL.with_plugins(loaded)
    if schema is not None:
        settings["schema"] = schema
    if not examples:
        raise ValueError("check_plugin needs at least one example query")

    failures: list[tuple[str, str]] = []
    for example in examples:
        problem = _check(example, dialect, visual, loaded, targets, settings)
        if problem:
            failures.append((example, problem))
    if failures:
        raise PluginCheckError(failures)


def _check(
    example: str,
    dialect: type[ASQL],
    visual: type[VisualASQL],
    plugins: list[Plugin],
    targets: t.Sequence[str],
    settings: dict[str, t.Any],
) -> str | None:
    def compile_for(query: str, target: str) -> list[str]:
        return transpile(query, read=dialect(**settings), write=target)

    compiled: dict[str, list[str]] = {}
    for target in targets:
        try:
            compiled[target] = compile_for(example, target)
        except (ASQLError, sqlglot.errors.SqlglotError, ValueError) as error:
            return f"does not compile for {target}: {type(error).__name__}: {error}"
        for sql in compiled[target]:
            try:
                sqlglot.parse_one(sql, read=target)
            except sqlglot.errors.SqlglotError as error:
                return f"compiles to SQL {target} cannot parse: {sql!r} ({error})"
        if compile_for(example, target) != compiled[target]:
            return f"compiles to different SQL each time for {target}"

    try:
        pipelines = [
            json.loads(text)
            for text in sqlglot.transpile(
                example, read=dialect(**settings), write=visual()
            )
        ]
        regenerated = [json_to_asql(p) for p in pipelines if p]
    except (ASQLError, sqlglot.errors.SqlglotError, ValueError, KeyError) as error:
        return f"cannot be shown in the visual editor: {type(error).__name__}: {error}"

    for target in targets:
        try:
            back = [sql for text in regenerated for sql in compile_for(text, target)]
        except (ASQLError, sqlglot.errors.SqlglotError, ValueError) as error:
            return (
                "does not compile after a round trip through the visual JSON "
                f"({type(error).__name__}: {error}); regenerated ASQL: {regenerated!r}"
            )
        before = [_meaning(sql, target) for sql in compiled[target]]
        after = [_meaning(sql, target) for sql in back]
        if before != after:
            return (
                f"changes meaning after a round trip through the visual JSON ({target}): "
                f"{compiled[target]!r} became {back!r}"
            )
    return None


def _meaning(sql: str, dialect: str) -> exp.Expr:
    """The SQL as a tree, without what carries no meaning."""
    tree = sqlglot.parse_one(sql, read=dialect)
    for paren in list(tree.find_all(exp.Paren)):
        paren.replace(paren.this)
    for node in tree.walk():
        node.comments = None
    return tree
