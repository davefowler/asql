"""An operator under an operator prints as text that reads back to the same tree.

sqlglot's generators print a tree as it is, and rely on the parser having
left a `Paren` wherever the text needed one. A tree built another way (SQL
whose function ASQL prints as an operator: `COALESCE(a, 0) + 1` is `a ?? 0 +
1` without parentheses, which is `a ?? (0 + 1)`) has none. Generated: every
operator ASQL spells, with every other as each of its operands, built with
no parentheses, printed, read back and compared with the parentheses taken
out of both.
"""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

from asql.dialect import ASQL

# Each operator as ASQL writes it, over the columns x, y and z.
WRITTEN = [
    "x ?? y",
    "x || y",
    "x + y",
    "x - y",
    "x * y",
    "x / y",
    "x div y",
    "x % y",
    "x = y",
    "x != y",
    "x < y",
    "x >= y",
    "x and y",
    "x or y",
    "not x",
    "-x",
    "x::INT",
    "x ? y : z",
    "x is null",
    "x in (y, z)",
    "x between y and z",
    "x like y",
    "x[0]",
    "x[:3]",
    "x[-3:]",
    "x + 7 days",
    "when x then y otherwise z",
    "#",
    "7 days ago",
    "x is not null",
    "x not in (y, z)",
    *(f"x {operator.spelling} y" for operator in ASQL.Parser.INFIX_OPERATORS),
    *(f"{operator.spelling} x" for operator in ASQL.Parser.PREFIX_OPERATORS),
]


def _read(text: str) -> exp.Expr:
    tree = sqlglot.parse_one(f"from t select {text} as c", read="asql")
    return tree.expressions[0].this


def _bare(tree: exp.Expr) -> exp.Expr:
    """`tree` without its parentheses and without what only says how it
    was written."""
    tree = tree.copy()
    for node in list(tree.find_all(exp.Paren)):
        node.replace(node.this)
    while isinstance(tree, exp.Paren):
        tree = tree.this
    for node in tree.walk():
        node.meta.clear()
        node.comments = None
        node.args.pop("big_int", None)  # sqlglot's note on a COUNT it read
    return tree


def _operands(tree: exp.Expr) -> list[exp.Column]:
    return [
        column
        for column in tree.find_all(exp.Column)
        if column.name in ("x", "y", "z") and not column.table
    ]


CASES = [
    (outer, inner, position)
    for outer in WRITTEN
    for inner in WRITTEN
    for position in range(len(_operands(_read(outer))))
]


@pytest.mark.parametrize(("outer", "inner", "position"), CASES)
def test_operator_under_operator_reads_back(
    outer: str, inner: str, position: int
) -> None:
    tree = _bare(_read(outer))
    _operands(tree)[position].replace(_bare(_read(inner.replace("x", "a"))))
    printed = tree.sql(dialect="asql")
    assert _bare(_read(printed)) == _bare(tree), printed
