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

import functools
import re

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


def _operands(tree: exp.Expr, names: str = "xyz") -> list[exp.Column]:
    return [
        column
        for column in tree.find_all(exp.Column)
        if column.name in tuple(names) and not column.table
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


# -- three deep: an operand that gets parentheses has operands of its own ----------

# One operator of each level of the expression parser, loosest first.
LEVELS = [
    "x or y",
    "x and y",
    "not x",
    "x = y",
    "x < y",
    "x is null",
    "x like y",
    "x || y",
    "x + y",
    "x * y",
    "-x",
    "x[0]",
]
# The operators that are ASQL's own, or that ASQL spells its own way.
OWN = [
    "x ?? y",
    "x::INT",
    "x div y",
    "x ? y : z",
    "x contains y",
    "day of week x",
    "x[:3]",
    "x + 7 days",
]


@functools.cache
def _operator(text: str, names: str = "xyz") -> exp.Expr:
    for old, new in zip("xyz", names, strict=True):
        text = re.sub(rf"\b{old}\b", new, text)
    return _bare(_read(text))


def _nested(outer: str, middle: str, inner: str) -> list[exp.Expr]:
    """`inner` as each operand of `middle`, as each operand of `outer`."""
    trees = []
    for place in range(len(_operands(_operator(outer)))):
        for below in range(len(_operands(_operator(middle)))):
            tree = _operator(outer).copy()
            under = _operator(middle, "abc").copy()
            _operands(under, "abc")[below].replace(_operator(inner, "pqr").copy())
            _operands(tree)[place].replace(under)
            trees.append(tree)
    return trees


TRIPLES = [(outer, middle) for outer in OWN + LEVELS for middle in OWN + LEVELS]


@pytest.mark.parametrize(("outer", "middle"), TRIPLES)
def test_operator_under_operator_under_operator_reads_back(
    outer: str, middle: str
) -> None:
    """Every operator of `OWN` and `LEVELS` at each of three depths, on each
    side: the parentheses of an operand that is itself parenthesised."""
    wrong = []
    for inner in OWN + LEVELS:
        for tree in _nested(outer, middle, inner):
            printed = tree.sql(dialect="asql")
            if _bare(_read(printed)) != _bare(tree):
                wrong.append(printed)
    assert wrong == []


# A cast or `??` over arithmetic over `??`, as SQL writes them: calls.
NESTED_SQL = [
    "CAST(COALESCE(a, 0) + 1 AS INT)",
    "CAST(a + COALESCE(b, 0) * 2 AS INT)",
    "COALESCE(a + COALESCE(b, 0) * 2, 0) + 1",
    "COALESCE(COALESCE(a, b) + 1, 0) * 2",
    "CAST(-COALESCE(a, 0) * 2 AS INT)",
    "COALESCE(CAST(a + COALESCE(b, 0) AS INT), 0) - 1",
]


def _same_select(sql: str, other: str) -> bool:
    return _bare(sqlglot.parse_one(sql, read="duckdb")) == _bare(
        sqlglot.parse_one(other, read="duckdb")
    )


@pytest.mark.parametrize("value", NESTED_SQL)
def test_nested_sql_calls_read_as_asql_are_the_same_value(value: str) -> None:
    import asql

    sql = f"SELECT {value} AS c FROM t"
    (printed,) = asql.transpile(sql, read="duckdb", write="asql")
    (back,) = asql.transpile(printed, write="duckdb")
    assert _same_select(back, sql), printed


@pytest.mark.parametrize("value", NESTED_SQL)
def test_nested_sql_calls_are_the_same_value_after_the_visual_json(value: str) -> None:
    import json

    import asql
    from asql.json_schema import json_to_asql

    sql = f"SELECT {value} AS c FROM t"
    (visual,) = sqlglot.transpile(sql, read="duckdb", write="visual_asql")
    text = json_to_asql(json.loads(visual))
    (back,) = asql.transpile(text, write="duckdb")
    assert _same_select(back, sql), text


@pytest.mark.parametrize("value", NESTED_SQL)
def test_the_cast_a_try_cast_refusal_offers_is_a_cast_of_the_same_value(
    value: str,
) -> None:
    """ERR-TARGET-NO-TRY-CAST quotes the plain cast to write instead."""
    import asql
    from asql.errors import ASQLDialectError
    from asql.stdlib.targets.casts import reject_try_cast

    # Read from SQL, so that the tree has the calls and no parentheses.
    tree = sqlglot.parse_one(
        f"SELECT TRY_CAST({value} AS INT) AS c FROM t", read="duckdb"
    )
    with pytest.raises(ASQLDialectError) as refused:
        reject_try_cast(tree, "postgres")
    assert refused.value.code == "ERR-TARGET-NO-TRY-CAST"
    offered = re.search(r"Write a plain cast \(`(.+?)`\)", str(refused.value))
    assert offered is not None, str(refused.value)
    (back,) = asql.transpile(f"from t select {offered[1]} as c", write="duckdb")
    assert _same_select(back, f"SELECT CAST({value} AS INT) AS c FROM t"), offered[1]


# -- a cast, whose operand is parenthesised by the same rule ---------------------

# Functions whose ASQL text does not read back on its own, cast or not.
_NOT_READ_BACK = {
    "ArgMax",  # with no group and no `over`: ERR-PICK-OUTSIDE-GROUP
    "ArgMin",
    "ArrayContainedBy",  # `a <@ b`: no ASQL operator
    "First",  # `FIRST(a)` with no `order by`
}


def _cast_cases() -> list[str]:
    from .test_sql_passes_through import FUNCTIONS, _filled

    cases = []
    for name in FUNCTIONS:
        try:
            exp.select(_filled(getattr(exp, name))).from_("t").sql(dialect="asql")
        except Exception:  # noqa: BLE001 - sqlglot cannot write it at all
            continue
        cases.append(name)
    return cases


@pytest.mark.parametrize("name", _cast_cases())
def test_a_cast_of_any_function_reads_back_as_a_cast_of_it(name: str) -> None:
    """Some functions are printed as operators (`day of month a`, `t AT TIME
    ZONE z`): `::` after one would cast its last operand."""
    from .test_sql_passes_through import _filled

    node = exp.Cast(this=_filled(getattr(exp, name)), to=exp.DataType.build("INT"))
    printed = exp.select(exp.alias_(node, "c")).from_("t").sql(dialect="asql")
    if name in _NOT_READ_BACK:
        with pytest.raises(Exception):  # noqa: B017, PT011
            sqlglot.parse_one(printed, read="asql")
        return
    read = sqlglot.parse_one(printed, read="asql").selects[0].this
    assert isinstance(read, exp.Cast), printed


CAST_OPERANDS = [
    "a + 1",
    "-a",
    "-1",
    "COALESCE(a, b)",
    "a || b",
    "a IS NULL",
    "NOT a",
    "SUM(a) OVER (PARTITION BY b)",
    "CASE WHEN a THEN 1 ELSE 2 END",
    "CAST(a AS TEXT)",
    "COUNT(*)",
    "b.c",
    "a[1]",
    "f(a)",
]


@pytest.mark.parametrize("operand", CAST_OPERANDS)
@pytest.mark.parametrize("style", ["double_colon", "function"])
def test_a_cast_read_from_sql_is_the_same_cast_again(operand: str, style: str) -> None:
    import asql
    from asql.dialect import ASQL

    sql = f"SELECT CAST({operand} AS INT) AS c FROM t"
    (printed,) = sqlglot.transpile(sql, read="duckdb", write=ASQL(cast=style))
    assert ("::" in printed) == (style == "double_colon"), printed
    (back,) = asql.transpile(printed, write="duckdb")
    assert _bare(sqlglot.parse_one(back, read="duckdb")) == _bare(
        sqlglot.parse_one(sql, read="duckdb")
    ), printed


# -- `#` is `count(*)` where a `#` would read as something else -----------------

COUNTS = [
    "SELECT COUNT(*) OVER (PARTITION BY g) AS n FROM t",
    "SELECT COUNT(*) OVER (ORDER BY g ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS n FROM t",
    "SELECT COUNT(*) FILTER (WHERE g > 1) AS n FROM t",
    "SELECT COUNT(*) * 2 AS n FROM t",
    "SELECT 2 * COUNT(*) AS n FROM t",
    "SELECT COUNT(*) + 1 AS n FROM t",
    "SELECT g, COUNT(*) AS n FROM t GROUP BY g",
]


@pytest.mark.parametrize("sql", COUNTS)
def test_a_count_read_from_sql_is_that_count_again(sql: str) -> None:
    import asql

    (printed,) = asql.transpile(sql, read="duckdb", write="asql")
    (back,) = asql.transpile(printed, write="duckdb")
    assert _bare(sqlglot.parse_one(back, read="duckdb")) == _bare(
        sqlglot.parse_one(sql, read="duckdb")
    ), printed


@pytest.mark.parametrize(
    "query",
    [
        "from t select count(*) over (partition by g) as n",
        "from t select g, count(*) over (order by g) as n",
        "from t group by g (# as n, count(*) * 2 as twice)",
    ],
)
def test_a_count_written_in_asql_is_printed_as_one_that_reads_back(query: str) -> None:
    import asql

    (printed,) = asql.transpile(query, write="asql")
    assert asql.transpile(printed, write="duckdb") == asql.transpile(
        query, write="duckdb"
    ), printed


def _subclasses(node: type[exp.Expr]) -> set[type[exp.Expr]]:
    found = set(node.__subclasses__())
    return found | {below for each in found for below in _subclasses(each)}


def test_every_binary_node_printed_as_an_operator_has_a_level() -> None:
    """A node sqlglot adds that is printed `a <op> b` would be an operand
    with no parentheses: it has to be given a level."""
    from asql.dialect import precedence

    # Written inside a call's parentheses or a LIKE, never as an operand.
    arguments = (exp.Kwarg, exp.PropertyEQ, exp.Escape, exp.Dot, exp.NestedJSONSelect)
    unplaced = []
    for node in sorted(_subclasses(exp.Binary), key=lambda each: each.__name__):
        try:
            tree = node(this=exp.column("a"), expression=exp.column("b"))
            printed = tree.sql(dialect="asql")
        except (ValueError, NotImplementedError):  # an abstract node
            continue
        is_call = re.fullmatch(r"[A-Za-z_.]+\(.*\)", printed) is not None
        if not (is_call or printed == "" or issubclass(node, arguments)):
            if precedence.level(tree) == precedence.level(exp.column("a")):
                unplaced.append(f"{node.__name__}: {printed}")
    assert unplaced == []
