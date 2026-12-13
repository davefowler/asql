"""SQL read from a database keeps that database's meaning when it is
written as ASQL.

A node sqlglot parses the same way from two dialects can mean two things:
`CAST(x AS INTEGER)` drops the fraction on SQLite and rounds on PostgreSQL,
`GREATEST(a, NULL)` is NULL on MySQL and `a` on PostgreSQL. ASQL gives each
one meaning, so SQL whose source means the other is rewritten here, before
it is printed, to ASQL that says what the source did, or refused where
there is none. The tables are the ones the targets are written from.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql import date_differences
from asql.stdlib.targets import scalars
from asql.stdlib.targets.date_diff import why_not_repeatable

# GREATEST and LEAST give NULL for a NULL argument there, though sqlglot
# reads them as it reads PostgreSQL's (Oracle Database SQL Language
# Reference, GREATEST).
_NULL_IF_ANY_NULL = frozenset({"oracle"})

# The week number these give is not the ISO week: BigQuery's EXTRACT(WEEK)
# and SQL Server's DATEPART(week) count weeks from Sunday, from January 1.
_OTHER_WEEKS = frozenset({"bigquery", "tsql", "fabric"})


def _replace(tree: exp.Expr, node: exp.Expr, written: exp.Expr) -> exp.Expr:
    written.comments = node.comments
    if node is tree:
        return written
    node.replace(written)
    return tree


def _null_if_any_null(node: exp.Expr) -> exp.Expr:
    """`GREATEST(a, b)` that is NULL when an argument is: ASQL's ignores
    NULL, so the test is written out."""
    from asql.dialect.generator import no_spelling

    values = [node.this, *node.expressions]
    for value in values:
        if why_not_repeatable(value) is not None:
            raise no_spelling(
                f"{type(node).__name__.upper()} that is NULL when an argument is NULL, of a "
                "value that cannot be written twice",
                "ASQL's `greatest` and `least` ignore NULL. Compute the value "
                "in an earlier query and test it: "
                "`a is null or b is null ? null : greatest(a, b)`.",
                node=node,
            )
    nullable = [
        value
        for value in values
        if not isinstance(value.unnest(), (exp.Literal, exp.Boolean))
    ]
    ignoring = type(node)(
        this=values[0].copy(),
        expressions=[value.copy() for value in values[1:]],
        ignore_nulls=True,
    )
    if not nullable:
        return ignoring
    missing = exp.or_(
        *(exp.Is(this=value.copy(), expression=exp.null()) for value in nullable)
    )
    return exp.Case().when(missing, exp.null()).else_(ignoring)


def _whole_match(node: exp.RegexpLike) -> exp.Expr:
    """A match of the whole text (Snowflake's REGEXP_LIKE and RLIKE): the
    pattern between `^(?:` and `)$`, for ASQL's match of any part."""
    pattern = node.expression
    anchored: exp.Expr
    if isinstance(pattern, exp.Literal) and pattern.is_string:
        anchored = exp.Literal.string(f"^(?:{pattern.this})$")
    else:
        anchored = exp.DPipe(
            this=exp.DPipe(
                this=exp.Literal.string("^(?:"), expression=exp.paren(pattern.copy())
            ),
            expression=exp.Literal.string(")$"),
        )
    args = {key: value for key, value in node.args.items() if key != "full_match"}
    return exp.RegexpLike(**{**args, "expression": anchored})


def keep_source_meanings(tree: exp.Expr, read: t.Any) -> exp.Expr:
    """`tree`, parsed from `read`, as nodes that mean in ASQL what they
    meant there."""
    from asql.dialect.generator import no_spelling

    name = date_differences.dialect_name(read)
    for node in list(tree.walk()):
        if isinstance(node, (exp.Greatest, exp.Least)):
            if node.expressions and (
                not node.args.get("ignore_nulls") or name in _NULL_IF_ANY_NULL
            ):
                tree = _replace(tree, node, _null_if_any_null(node))
        elif isinstance(node, exp.RegexpLike):
            if node.args.get("full_match"):
                tree = _replace(tree, node, _whole_match(node))
        elif isinstance(node, exp.Week) or (
            name in _OTHER_WEEKS
            and isinstance(node, exp.Extract)
            and node.name.upper() == "WEEK"
        ):
            if isinstance(node, exp.Week) and name not in {"mysql", *_OTHER_WEEKS}:
                continue  # DuckDB's and Snowflake's WEEK() is the ISO week
            raise no_spelling(
                f"the week number of {name}, which is not the ISO week",
                "Write `week of year d` for the ISO 8601 week, which is the "
                "one week number ASQL has.",
                node=node,
            )
    # A cast that drops the fraction where it was written: `trunc(x)::INT`.
    if name in scalars.CAST_ROUNDS and scalars.CAST_ROUNDS.of(name) is not (
        scalars.cast_rounds
    ):
        # Spark's CAST is read as TRY_CAST: NULL where it cannot convert.
        for cast in scalars.integer_casts(tree, trying=True):
            cast.set("this", exp.Trunc(this=cast.this.copy()))
    return tree
