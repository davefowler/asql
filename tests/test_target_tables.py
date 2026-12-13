"""Every entry of every per-target table is held by a test.

The tables are found, not listed: every `TargetTable` a module of `asql`
holds. Each target a table names is compiled for each probe and compared
with what `tests/target_shapes.py` records for it, under the table's own
name for what it writes. A table or a target added without a recorded
expectation fails; an entry removed leaves a recorded one with no entry and
fails too, and where the removed entry differed from the fallback the SQL
changes as well. The SQL is parsed by the target's own grammar.
"""

from __future__ import annotations

import functools
import sys

import pytest
import sqlglot

import asql
from asql.core.targets import TargetTable
from asql.errors import ASQLDialectError

from .target_shapes import SHAPES

# Each table once, by identity: two modules may hold the same one, and two
# tables that described themselves alike would still be two.
_FOUND: dict[int, TargetTable[object]] = {
    id(value): value
    for name, module in sorted(sys.modules.items())
    if name == "asql" or name.startswith("asql.")
    for value in vars(module).values()
    if isinstance(value, TargetTable)
}
TABLES: dict[str, TargetTable[object]] = {
    table.what: table for table in _FOUND.values()
}


def test_no_two_tables_describe_themselves_alike() -> None:
    # `what` is the key of the recorded expectations and the subject of
    # the refusal: one that two tables shared would leave one untested.
    assert len(TABLES) == len(_FOUND)


def _expression(written: str, write: str) -> str:
    sql = asql.transpile(f"from t select {written} as v", write=write)[0]
    assert sql.startswith("SELECT ")
    assert sql.endswith(" AS v FROM t")
    return sql.removeprefix("SELECT ").removesuffix(" AS v FROM t")


def test_every_table_is_recorded() -> None:
    assert set(SHAPES) == set(TABLES)


@pytest.mark.parametrize("table", sorted(TABLES))
def test_every_entry_has_a_recorded_expectation_and_no_other(table: str) -> None:
    assert set(SHAPES[table]) == set(TABLES[table])


@pytest.mark.parametrize(
    ("table", "target", "probe"),
    [
        (table, target, probe)
        for table in sorted(TABLES)
        for target in sorted(TABLES[table])
        for probe in next(iter(SHAPES[table].values()))
    ],
)
def test_the_entry_writes_what_is_recorded(table: str, target: str, probe: str) -> None:
    written = _expression(probe, target)
    assert written == SHAPES[table][target][probe]
    sqlglot.parse_one(f"SELECT {written} AS v FROM t", read=target)


# -- a target with no entry ----------------------------------------------------

# A dialect none of the tables names.
UNLISTED = "teradata"


def test_the_tables_are_found() -> None:
    assert len(TABLES) >= 6


def test_the_unlisted_dialect_is_in_no_table() -> None:
    assert not any(UNLISTED in table for table in TABLES.values())


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        # LIKE with ESCAPE is the SQL standard's, and so is its case rule.
        ("a contains 'x'", "a LIKE '%x%'"),
        ("a contains '5%'", "a LIKE '%5!%%' ESCAPE '!'"),
        ("a starts with b", "INSTR(a, b) = 1"),
        # The standard's EXTRACT has these fields, and AT TIME ZONE.
        ("month of year d", "EXTRACT(MONTH FROM d)"),
        ("day of month d", "EXTRACT(DAY FROM d)"),
        # An EXTRACT the query wrote is the database's, whatever its field.
        ("extract(doy from d)", "EXTRACT(DOY FROM d)"),
        ("extract(dow from d)", "EXTRACT(DOW FROM d)"),
        # A cast is the database's own.
        ("x::INT", "CAST(x AS INT)"),
        ("greatest(a, b)", "GREATEST(a, b)"),
        # COALESCE around each argument is right whichever GREATEST it is.
        ("max(a, b)", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        # A truncation, as sqlglot writes it for the dialect.
        ("month(d)", "TRUNC(d, 'MONTH')"),
    ],
)
def test_no_entry_gets_the_standard_form(written: str, expected: str) -> None:
    assert _expression(written, UNLISTED) == expected


@pytest.mark.parametrize(
    "written",
    [
        # No standard form: each database numbers weeks and weekdays its way.
        "week of year d",
        "day of week d",
        "day of year d",
        "quarter of year d",
        # The standard has no date difference and no regular expressions
        # any database implements.
        "datediff(e, s, day)",
        "months_since(d)",
        "a matches 'x'",
    ],
)
def test_no_entry_and_no_standard_form_is_refused(written: str) -> None:
    with pytest.raises(ASQLDialectError) as refused:
        _expression(written, UNLISTED)
    assert refused.value.code == "ERR-TARGET-NOT-COVERED"
    # The message names targets that have an entry; one of them compiles.
    assert "duckdb" in str(refused.value)
    _expression(written, "duckdb")


# -- one of ASQL's forms inside another ----------------------------------------

# Each with `{v}` where another may stand.
OUTER = [
    "max({v}, a)",
    "{v} contains 'x'",
    "s ends with {v}",
    "{v} matches 'x'",
    "{v}[:2]",
    "{v}[-2:]",
    "week of year {v}",
    "day of week {v}",
    "month({v})",
]
# In parentheses: a prefix or postfix spelling would bind to its neighbour.
INNER = [
    "max(e, f)",
    "(g contains h)",
    "(g matches 'y')",
    "(g[-3:])",
    "(g[:3])",
    "(week of year g)",
]
EVERY_LISTED_TARGET = sorted({target for table in TABLES.values() for target in table})


def _tree(written: str, target: str) -> sqlglot.exp.Expr | None:
    try:
        sql = _expression(written, target)
    except ASQLDialectError:
        return None
    return sqlglot.parse_one(sql, read=target)


def _without_parentheses(tree: sqlglot.exp.Expr) -> sqlglot.exp.Expr:
    return tree.transform(
        lambda node: node.this if isinstance(node, sqlglot.exp.Paren) else node
    )


@pytest.mark.parametrize("target", EVERY_LISTED_TARGET)
@pytest.mark.parametrize("inner", INNER)
@pytest.mark.parametrize("outer", OUTER)
def test_a_form_inside_another_is_written_as_each_is_alone(
    outer: str, inner: str, target: str
) -> None:
    """`left`-inside-`right` and every other nesting: the SQL of the whole is
    the SQL of the outer form with the SQL of the inner one where its
    operand stands, so no pass leaves an inner form unwritten (the passes
    walk innermost first, with `written.each`)."""
    whole = _tree(outer.format(v=inner), target)
    alone, operand = _tree(outer.format(v="zz"), target), _tree(inner, target)
    if alone is None or operand is None:
        assert whole is None
        return
    assert whole is not None
    composed = alone.transform(
        lambda node: (
            operand.copy()
            if isinstance(node, sqlglot.exp.Column) and node.name == "zz"
            else node
        )
    )
    assert _without_parentheses(whole) == _without_parentheses(composed)


# What an inner form may stand under before it is the outer one's operand:
# each changes its type or its place in the tree.
WRAPPERS = {
    "a cast": "(({v})::INT)",
    "and": "(({v}) and b)",
    "a ternary": "(({v}) ? 1 : 0)",
    "case": "(case when {v} then 1 else 0 end)",
    "coalesce": "coalesce({v}, x)",
    "a function": "abs({v})",
    "a subquery": "(from u select {v} limit 1)",
}


@functools.cache
def _compiled(written: str, target: str) -> str:
    """The SQL of the expression, or the code it is refused with."""
    try:
        return _expression(written, target)
    except ASQLDialectError as refused:
        return refused.code or "ERR-"


def _is_refusal(outcome: str) -> bool:
    return outcome.startswith("ERR-")


@pytest.mark.parametrize("target", EVERY_LISTED_TARGET)
@pytest.mark.parametrize("wrapper", sorted(WRAPPERS))
@pytest.mark.parametrize("inner", INNER)
@pytest.mark.parametrize("outer", OUTER)
def test_a_form_under_a_wrapper_inside_another_is_written(
    outer: str, inner: str, wrapper: str, target: str
) -> None:
    """Every outer form over every inner one under every wrapper, on every
    listed target: SQL the target's grammar parses, with every form written
    (a class of ASQL's left in the tree is a refusal, so compiling says
    there is none). It is refused only where the outer form with a column
    under the same wrapper is (a subquery it would run twice, a target
    with no entry) or the inner form alone is, and with that code."""
    wrapped = WRAPPERS[wrapper]
    whole = _compiled(outer.format(v=wrapped.format(v=inner)), target)
    expected = {
        code
        for code in (
            _compiled(outer.format(v=wrapped.format(v="zz")), target),
            _compiled(inner, target),
        )
        if _is_refusal(code)
    }
    if expected:
        assert whole in expected
        return
    assert not _is_refusal(whole), whole
    sqlglot.parse_one(whole, read=target)


def test_a_form_no_pass_wrote_is_refused_with_a_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard behind every pass: were one to leave a form of ASQL's in
    the tree, the query is refused by name, not by sqlglot's generator."""
    from asql.stdlib.targets import text_match

    monkeypatch.setattr(text_match, "write_text_matches", lambda ast, *_: ast)
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile("from t select a contains b as v", write="duckdb")
    assert refused.value.code == "ERR-TARGET-UNSUPPORTED"
    assert "`a contains b`" in str(refused.value)


# -- an operand that is not text -----------------------------------------------

# What sqlglot writes TEXT as, where that is a type the target's CAST takes.
TEXT_TYPES = {
    "athena": "VARCHAR",
    "bigquery": "STRING",
    "clickhouse": "String",
    "databricks": "STRING",
    "duckdb": "TEXT",
    "fabric": "VARCHAR(MAX)",
    "mysql": "CHAR",
    # Not CLOB, which Oracle's CAST refuses.
    "oracle": "VARCHAR2(4000)",
    "postgres": "TEXT",
    "presto": "VARCHAR",
    "redshift": "VARCHAR(MAX)",
    "snowflake": "VARCHAR",
    "spark": "STRING",
    "sqlite": "TEXT",
    "trino": "VARCHAR",
    "tsql": "VARCHAR(MAX)",
}


def test_every_listed_target_has_its_text_type_here() -> None:
    assert set(TEXT_TYPES) == set(TABLES["`contains`, `starts with` and `ends with`"])


@pytest.mark.parametrize("target", sorted(TEXT_TYPES))
@pytest.mark.parametrize("written", ["a contains 94", "94 starts with a"])
def test_an_operand_that_is_not_text_is_cast_to_the_targets_text(
    written: str, target: str
) -> None:
    sql = _expression(written, target)
    assert f"CAST(94 AS {TEXT_TYPES[target]})" in sql
    assert "CLOB" not in sql
    sqlglot.parse_one(sql, read=target)


def test_a_target_with_no_entry_gets_no_cast() -> None:
    assert "CAST" not in _expression("a contains 94", "teradata")
