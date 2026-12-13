"""What a target cannot express, said with what to write instead.

sqlglot's generator refuses `PIVOT` for PostgreSQL, MySQL and SQLite, and
interval arithmetic on a value of unknown type for SQLite. Its words were
passed on under `ERR-TARGET-UNSUPPORTED` ("PIVOT unsupported"; "... use
annotate_types with the source schema", which is advice for sqlglot's API)
with a fix that named nothing. Each has a code of its own and a fix that is
ASQL the target compiles.
"""

from __future__ import annotations

import pytest

import asql
from asql.core.diagnostics import Diagnostic
from asql.errors import ASQLDialectError


def _refused(query: str, target: str) -> Diagnostic:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(query, write=target)
    assert refused.value.diagnostic is not None
    return refused.value.diagnostic


@pytest.mark.parametrize("target", ["postgres", "mysql", "sqlite"])
def test_pivot_says_to_write_an_aggregate_per_value(target: str) -> None:
    diagnostic = _refused(
        "from sales pivot sum(amount) by region values ('east', 'west')", target
    )
    assert diagnostic.code == "ERR-TARGET-NO-PIVOT"
    assert target in diagnostic.message
    assert diagnostic.fix is not None
    assert "group by" in diagnostic.fix
    assert "case when" in diagnostic.fix
    assert "Rewrite that part" not in diagnostic.fix


@pytest.mark.parametrize("target", ["postgres", "mysql", "sqlite"])
def test_the_rewrite_the_pivot_message_shows_compiles(target: str) -> None:
    (sql,) = asql.transpile(
        "from sales group by day ("
        "sum(case when region = 'east' then amount end) as east, "
        "sum(case when region = 'west' then amount end) as west)",
        write=target,
    )
    assert "CASE WHEN region = 'east' THEN amount END" in sql


@pytest.mark.parametrize(
    "query",
    [
        "from orders select order_date + 7 days as due",
        "from orders where shipped_date - 2 weeks > order_date",
    ],
)
def test_sqlite_interval_on_an_untyped_value_says_to_cast(query: str) -> None:
    diagnostic = _refused(query, "sqlite")
    assert diagnostic.code == "ERR-TARGET-INTERVAL-NEEDS-TYPE"
    assert diagnostic.fix is not None
    assert "annotate_types" not in diagnostic.message + diagnostic.fix
    assert "::date" in diagnostic.fix
    assert "::timestamp" in diagnostic.fix


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("order_date::date + 7 days", "DATE(DATE(order_date), '7 DAY')"),
        (
            "order_date::timestamp + 7 days",
            "DATETIME(DATETIME(order_date), '7 DAY')",
        ),
    ],
)
def test_the_casts_the_interval_message_shows_compile(
    written: str, expected: str
) -> None:
    (sql,) = asql.transpile(f"from orders select {written} as due", write="sqlite")
    assert expected in sql


def test_another_refusal_keeps_the_general_code() -> None:
    # Not a step or function of ASQL's: a list literal, on a target with no arrays.
    diagnostic = _refused("from orders select [1, 2] as xs", "mysql")
    assert diagnostic.code == "ERR-TARGET-UNSUPPORTED"
    assert "Arrays are not supported by MySQL" in diagnostic.message


class TestSeveralRefusalsInOneQuery:
    """sqlglot reports everything it could not write at once. One kind of
    refusal has its own code; several kinds are all named, under the general
    code, each with what ASQL says about it."""

    def test_the_same_refusal_twice_is_that_refusal(self) -> None:
        diagnostic = _refused(
            "from orders select order_date + 7 days as due, shipped + 2 days as s",
            "sqlite",
        )
        assert diagnostic.code == "ERR-TARGET-INTERVAL-NEEDS-TYPE"

    @pytest.mark.parametrize(
        ("query", "also"),
        [
            (
                "from posts explode tags as tag select d + 7 days as due",
                "`explode`",
            ),
            (
                "from orders pivot sum(amount) by region values ('a', 'b') "
                "select *, d + 7 days as due",
                "PIVOT",
            ),
        ],
    )
    def test_an_interval_beside_another_refusal_hides_neither(
        self, query: str, also: str
    ) -> None:
        diagnostic = _refused(query, "sqlite")
        assert diagnostic.code == "ERR-TARGET-UNSUPPORTED"
        assert also in diagnostic.message
        assert "::date" in diagnostic.message
        assert "annotate_types" not in diagnostic.message
        assert ".;" not in diagnostic.message
        assert not diagnostic.message.rstrip().endswith("..")

    def test_a_pivot_beside_an_interval_names_the_rewrite_of_both(self) -> None:
        diagnostic = _refused(
            "from orders pivot sum(amount) by region values ('a', 'b') "
            "select *, d + 7 days as due",
            "sqlite",
        )
        assert "case when" in diagnostic.message


def test_explode_on_sqlite_names_the_step_and_what_to_write() -> None:
    diagnostic = _refused("from posts explode tags as tag", "sqlite")
    assert diagnostic.code == "ERR-TARGET-NO-EXPLODE"
    assert "`explode`" in diagnostic.message
    assert "Named columns" not in diagnostic.message
    assert diagnostic.fix is not None
    assert "`from posts & post_tags on post_tags.post_id = posts.id`" in diagnostic.fix


def test_the_join_the_explode_message_shows_compiles() -> None:
    (sql,) = asql.transpile(
        "from posts & post_tags on post_tags.post_id = posts.id", write="sqlite"
    )
    assert "JOIN post_tags ON post_tags.post_id = posts.id" in sql


@pytest.mark.parametrize(
    ("query", "target"),
    [
        ("from monthly_metrics unpivot jan, feb into month, value", "postgres"),
        ("from orders sample 10%", "mysql"),
        ("from orders sample 10%", "sqlite"),
        ("from orders sample 10%", "redshift"),
        ("from prices order by day select fill_forward(price) as p", "postgres"),
        ("from posts explode tags as tag", "sqlite"),
    ],
)
def test_no_step_of_the_language_gets_the_generic_refusal(
    query: str, target: str
) -> None:
    """Each compiles, or is refused under a code that names it."""
    code, said = None, ""
    try:
        asql.transpile(query, write=target, schema=SCHEMA_FOR_STARS)
    except ASQLDialectError as refused:
        code, said = refused.code, str(refused)
    assert code != "ERR-TARGET-UNSUPPORTED"
    assert "Rewrite that part" not in said


SCHEMA_FOR_STARS = {
    "tables": {"monthly_metrics": {"columns": ["id", "jan", "feb"]}},
}


def test_two_refusals_are_both_said_as_asql_describes_them() -> None:
    diagnostic = _refused(
        "from sales pivot sum(amount) by region values ('east', 'west') "
        "order by day select fill_forward(east) as e",
        "postgres",
    )
    assert diagnostic.code == "ERR-TARGET-UNSUPPORTED"
    assert "`pivot`" in diagnostic.message
    assert "`fill_forward(east)`" in diagnostic.message
    assert "PIVOT unsupported" not in diagnostic.message


# --- the node that was refused -------------------------------------------------


@pytest.mark.parametrize(
    ("query", "written", "runs"),
    [
        # A fill the user wrote out, in the case they wrote it in.
        (
            "from p select last_value(price ignore nulls) over (partition by sym "
            "order by day rows between unbounded preceding and current row) as f",
            "last_value(price ignore nulls)",
            "count(price) over (partition by sym order by day)",
        ),
        # Beside an IGNORE NULLS window that is no fill, in either order.
        (
            "from p select first_value(price ignore nulls) over (order by day) as a, "
            "fill_forward(price) over (order by day) as f",
            "fill_forward(price)",
            "count(price) over (order by day)",
        ),
        (
            "from p select fill_backward(price) over (order by day) as f, "
            "first_value(price ignore nulls) over (order by day) as a",
            "fill_backward(price)",
            "count(price) over (order by day desc)",
        ),
    ],
)
def test_a_fill_is_found_among_the_windows_the_target_refused(
    query: str, written: str, runs: str
) -> None:
    diagnostic = _refused(query, "postgres")
    assert diagnostic.code == "ERR-TARGET-NO-FILL"
    assert f"`{written}`" in diagnostic.message
    assert f"`{runs}`" in diagnostic.message


def test_an_ignore_nulls_that_is_no_fill_keeps_the_general_code() -> None:
    diagnostic = _refused(
        "from p select first_value(price ignore nulls) over (order by day) as a",
        "postgres",
    )
    assert diagnostic.code == "ERR-TARGET-UNSUPPORTED"


def test_only_the_nodes_the_target_refuses_are_judged() -> None:
    """A named-column alias that is not an `explode` gets no advice about
    `explode`, whatever else the query holds."""
    import sqlglot

    from asql.stdlib.targets.unsupported import REFUSALS, refused

    says = "Named columns are not supported in table alias"
    tree = sqlglot.parse_one(
        "SELECT * FROM (SELECT 1) AS t(a) CROSS JOIN UNNEST(xs) AS x", read="duckdb"
    )
    nodes = refused(tree, "sqlite", sqlglot.exp.TableAlias, says)
    assert [node.sql() for node in nodes] == ["t(a)"]
    (entry,) = (each for each in REFUSALS if each.says == says)
    assert entry.fields(nodes) is None
    exploded = sqlglot.parse_one("SELECT * FROM t CROSS JOIN UNNEST(xs) AS x(x)")
    assert entry.fields(refused(exploded, "sqlite", sqlglot.exp.TableAlias, says)) == {}
    assert refused(exploded, "duckdb", sqlglot.exp.TableAlias, says) == []
