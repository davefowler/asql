"""Differences from the recorded compiler output, for assessment.

``tests/baseline/outputs.json`` records what ``asql.transpile`` produced for
every query in the round-trip corpus (operator cases, playground examples, docs
``asql-play`` blocks) on five target dialects, plus the DuckDB output printed
back as ASQL. It exists so a change to the parser or compiler shows every query
whose output moved, not only the ones a hand-written assertion covers.

The baseline is a record of past behavior, not a definition of correct
behavior. When this test fails, decide which side is right:

- the new output is wrong: fix the code;
- the old output was wrong, or the new one is simply better: regenerate the
  baseline, pin the behavior with a real test, and note it in CHANGELOG.md.

Regenerate with ``ASQL_UPDATE_BASELINE=1 just test tests/test_baseline.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import sqlglot

import asql
from asql import ASQL
from asql.errors import ASQLError

from .test_visual_roundtrip import (
    _SCHEMA,
    CASES,
    _needs_schema,
    _normalize,
    _settings,
)

TARGETS = ["duckdb", "postgres", "snowflake", "bigquery", "mysql"]
REVERSE = "asql<-duckdb"
_PATH = Path(__file__).parent / "baseline" / "outputs.json"
_UPDATE = bool(os.environ.get("ASQL_UPDATE_BASELINE"))
# What a query that cannot compile raises; anything else is a crash to surface.
_FAILURES = (ASQLError, sqlglot.errors.SqlglotError, ValueError)


def _error(exc: Exception) -> str:
    return f"ERROR {type(exc).__name__}"


def _compile(query: str) -> dict[str, list[str] | str]:
    """Output per target; an exception is recorded by type, not message."""
    try:
        settings = _settings(_SCHEMA if _needs_schema(query) else None)
    except _FAILURES as exc:  # the query does not parse at all
        return dict.fromkeys([*TARGETS, REVERSE], _error(exc))

    out: dict[str, list[str] | str] = {}
    for target in TARGETS:
        try:
            out[target] = asql.transpile(query, write=target, **settings)
        except _FAILURES as exc:
            out[target] = _error(exc)
    duckdb = out["duckdb"]
    try:
        out[REVERSE] = (
            duckdb
            if isinstance(duckdb, str)
            else [
                # a statement that is only a comment prints as nothing
                "\n".join(sqlglot.transpile(sql, read="duckdb", write="asql"))
                for sql in duckdb
            ]
        )
    except _FAILURES as exc:
        out[REVERSE] = _error(exc)
    return out


def _same(old: list[str] | str, new: list[str] | str, target: str) -> bool:
    if isinstance(old, str) or isinstance(new, str):
        return old == new
    if len(old) != len(new):
        return False
    if target == REVERSE:
        # ASQL text: compare what it compiles to, and its comments, in
        # order (the compiled SQL is compared as trees, which have none).
        if [_comments(s) for s in old] != [_comments(s) for s in new]:
            return False
        try:
            old = ["\n".join(asql.transpile(s, write="duckdb")) for s in old]
            new = ["\n".join(asql.transpile(s, write="duckdb")) for s in new]
        except _FAILURES:
            return old == new
        target = "duckdb"
    return all(_equivalent(a, b, target) for a, b in zip(old, new, strict=True))


def _comments(text: str) -> list[str]:
    return [
        comment.strip()
        for token in ASQL().tokenize(text + "\n;")
        for comment in token.comments or ()
    ]


def _equivalent(a: str, b: str, target: str) -> bool:
    if a == b:
        return True
    try:
        return _normalize(a, target) == _normalize(b, target)
    except sqlglot.errors.ParseError:  # e.g. a statement that is only a comment
        return False


if _UPDATE:
    _PATH.parent.mkdir(exist_ok=True)
    _PATH.write_text(
        json.dumps({name: _compile(query) for name, query in CASES}, indent=1) + "\n"
    )

_BASELINE: dict[str, dict[str, list[str] | str]] = (
    json.loads(_PATH.read_text()) if _PATH.exists() else {}
)


@pytest.mark.parametrize(("name", "query"), CASES, ids=[c[0] for c in CASES])
def test_output_matches_baseline(name: str, query: str) -> None:
    recorded = _BASELINE.get(name)
    if recorded is None:
        pytest.skip("not in the baseline yet (regenerate to record it)")
    current = _compile(query)
    moved = [
        f"\n--- {target}: recorded ---\n{recorded[target]}"
        f"\n--- {target}: now ---\n{current[target]}"
        for target in recorded
        if not _same(recorded[target], current[target], target)
    ]
    assert not moved, (
        f"\n--- ASQL ---\n{query}"
        + "".join(moved)
        + "\n\nAssess which side is right (see this module's docstring)."
    )
