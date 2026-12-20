"""Set operations go through sqlglot's own `parse_set_operation`.

ASQL used to carry a copy of its body, which lacked what upstream does to the
operands: a VALUES operand is wrapped in a select, as it is in a CTE.
"""

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

import asql


def _parse(query: str) -> exp.Expr:
    tree = sqlglot.parse_one(query, dialect="asql")
    assert tree is not None
    return tree


@pytest.mark.parametrize(
    "query",
    [
        "values (1) union all values (2)",
        "select 1 as a union all values (2)",
        "from t select a union all values (2)",
        "values (1) union all from t select a",
        "(values (1)) union all (values (2))",
        "from t select a union all (values (2))",
        "from t select a union all values (2) union all values (3)",
    ],
)
def test_values_operand_is_wrapped_as_sqlglot_wraps_it(query: str) -> None:
    tree = _parse(query)
    assert isinstance(tree, exp.SetOperation)
    values = list(tree.find_all(exp.Values))
    assert values
    for node in values:
        # SELECT * FROM (VALUES ...) AS _values, never a bare operand.
        assert isinstance(node.parent, exp.From), query
        assert node.alias == "_values"
    for operation in tree.find_all(exp.SetOperation):
        for operand in (operation.this, operation.expression):
            assert not isinstance(operand.unnest(), exp.Values)


@pytest.mark.parametrize(
    "query",
    [
        "values (1) union all values (2)",
        "select 1 as a union all values (2)",
        "(values (1)) union all (values (2))",
        "from (values (1)) as v(a) select a union all values (2)",
        "from (values (1)) as v(a) select a union all (values (2))",
    ],
)
def test_matches_sqlglot_for_sql_it_also_reads(query: str) -> None:
    ours = asql.transpile(query, write="duckdb")[0]
    theirs = sqlglot.transpile(query, read="duckdb", write="duckdb")[0]
    assert sqlglot.parse_one(ours, read="duckdb") == sqlglot.parse_one(
        theirs, read="duckdb"
    )


def test_values_operands_run() -> None:
    con = duckdb.connect()
    con.execute("CREATE TABLE t AS SELECT 1 AS a")
    for query, expected in [
        ("from t select a union all values (2) order by 1", [(1,), (2,)]),
        ("values (3) union all from t select a order by 1", [(1,), (3,)]),
        (
            "from t where a = 1 select a union all (values (2), (3)) order by 1",
            [(1,), (2,), (3,)],
        ),
    ]:
        sql = asql.transpile(query, write="duckdb")[0]
        assert con.execute(sql).fetchall() == expected, sql


class TestWhatAsqlAdds:
    """The parts of the override that are ASQL's own still hold."""

    def test_from_first_pipeline_on_the_right(self) -> None:
        sql = asql.transpile(
            "from a select x union all from b where y > 1 select x", write="duckdb"
        )[0]
        assert sql == "SELECT x FROM a UNION ALL SELECT x FROM b WHERE y > 1"

    def test_staged_ctes_move_to_the_head(self) -> None:
        sql = asql.transpile(
            "from a select x where x > 1 union all from b select x where x > 2",
            write="duckdb",
        )[0]
        tree = sqlglot.parse_one(sql, read="duckdb")
        assert isinstance(tree, exp.Union)
        assert len(tree.args["with_"].expressions) == 2
        assert not any(
            operand.args.get("with_") for operand in (tree.this, tree.expression)
        )

    def test_intersect_binds_tighter(self) -> None:
        tree = _parse("from a select x union from b select x intersect from c select x")
        assert isinstance(tree, exp.Union)
        assert isinstance(tree.expression.unnest(), exp.Intersect)

    @pytest.mark.parametrize(
        ("operator", "name"),
        [("union all", "union"), ("UNION", "union"), ("intersect", "intersect")],
    )
    def test_missing_right_side(self, operator: str, name: str) -> None:
        with pytest.raises(ParseError, match=f"Expected a query after `{name}`") as e:
            _parse(f"from a select x {operator}")
        assert "ERR-MISSING-EXPRESSION" in str(e.value)

    def test_clause_after_limit(self) -> None:
        with pytest.raises(ParseError, match="comes after the limit"):
            _parse("from a select x union all select x from b limit 2 where x > 1")

    def test_set_operation_inside_an_operand(self) -> None:
        sql = asql.transpile(
            "from a select x union all (from b select x union all from c select x)",
            write="duckdb",
        )[0]
        assert sql == (
            "SELECT x FROM a UNION ALL (SELECT x FROM b UNION ALL SELECT x FROM c)"
        )
