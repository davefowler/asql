"""Visual round trip: audit 2026-11-30 findings V5-V15 that are not plain
ASQL -> JSON -> ASQL cases (those are in tests/test_visual_roundtrip.py).

Here: what the JSON itself holds, round trips that start from another SQL
dialect or end under a different schema, comments, and hand-built JSON.
"""

from __future__ import annotations

import json
import re
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.json_schema import json_to_asql
from asql.playground.schema import PLAYGROUND_SCHEMA
from asql.schema import Schema

_SCHEMA = Schema.from_dict(
    {"tables": {t: {"columns": cols} for t, cols in PLAYGROUND_SCHEMA.items()}}
)


def _visual(query: str, read: str = "asql") -> list[dict[str, t.Any]]:
    """The pipelines of a single statement."""
    (js,) = sqlglot.transpile(query, read=read, write="visual_asql")
    pipelines: list[dict[str, t.Any]] = json.loads(js)
    return pipelines


def _tree(sql: str, dialect: str) -> exp.Expr:
    tree = sqlglot.parse_one(sql, read=dialect)
    tree = tree.transform(lambda n: n.this if isinstance(n, exp.Paren) else n)
    for node in tree.walk():
        node.comments = None
    return tree


def _transforms(query: str, read: str = "asql") -> list[dict[str, t.Any]]:
    (pipeline,) = _visual(query, read)
    transforms: list[dict[str, t.Any]] = pipeline["transforms"]
    return transforms


# --- V5: `# users` -------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "from orders group by status ( # users as c )",
        "from orders group by status ( #users as c, # as n )",
        "from orders select # users as c",
    ],
)
def test_count_entity_keeps_its_spelling_for_a_later_schema(query: str) -> None:
    """The JSON is made without a schema (the playground does) and compiled
    with one: `# users` must still be the entity count, not `count(users)`."""
    back = json_to_asql(_visual(query))
    assert "# users" in back
    settings: dict[str, t.Any] = {"schema": _SCHEMA, "infer_join_keys": True}
    expected = asql.transpile(query, **settings)[0]
    assert "COUNT(DISTINCT user_id)" in expected
    assert asql.transpile(back, **settings)[0] == expected


def test_count_of_a_column_is_a_count() -> None:
    """`#(col)` is never an entity count, so it is `count(col)`."""
    (group,) = _transforms("from orders group by status ( #(amount) as c )")
    assert group["aggregates"] == [{"expression": "COUNT(amount)", "name": "c"}]


# --- V6: SET -------------------------------------------------------------


def test_set_statements_are_in_the_json() -> None:
    (pipeline,) = _visual(
        "SET week_start = 'sunday';\nfrom t group by week(d) ( # as n )"
    )
    assert pipeline["settings"] == [{"asql": "SET week_start = 'sunday'"}]
    assert json_to_asql([pipeline]).startswith("SET week_start = 'sunday';\n")


def test_set_position_among_definitions_is_kept() -> None:
    query = (
        "def f(x) = week(x)\nSET week_start = 'sunday';\n"
        "from t group by f(d), week(e) ( # as n )"
    )
    (pipeline,) = _visual(query)
    assert pipeline["settings"] == [
        {"asql": "SET week_start = 'sunday'", "after_definitions": 1}
    ]
    lines = json_to_asql([pipeline]).splitlines()
    assert lines[:2] == ["def f(x) = week(x)", "SET week_start = 'sunday';"]


def test_statement_before_a_set_does_not_get_it() -> None:
    first, second = (
        json.loads(js)
        for js in sqlglot.transpile(
            "from a select x;\nset auto_spine = false;\nfrom b select y",
            read="asql",
            write="visual_asql",
        )
    )
    assert "settings" not in first[0]
    assert second[0]["settings"] == [{"asql": "set auto_spine = false"}]


def test_hand_written_settings_are_printed() -> None:
    text = json_to_asql(
        [
            {
                "from": {"table": "t"},
                "transforms": [],
                "settings": ["set auto_spine = false;", {"asql": "set count = 'hash'"}],
            }
        ]
    )
    assert text == "set auto_spine = false;\nset count = 'hash';\n\nfrom t"
    assert asql.transpile(text) == ["SELECT * FROM t"]


# --- V8: FETCH / LIMIT PERCENT -------------------------------------------


def test_fetch_with_ties_is_carried_as_text() -> None:
    query = "SELECT * FROM t ORDER BY a FETCH FIRST 5 ROWS WITH TIES"
    (pipeline,) = _visual(query)
    assert "WITH TIES" in pipeline["raw"]
    back = json_to_asql([pipeline])
    assert asql.transpile(back, write="postgres") == asql.transpile(
        query, write="postgres"
    )
    assert "WITH TIES" in asql.transpile(back, write="postgres")[0]


def test_limit_percent_is_a_field() -> None:
    (limit,) = _transforms("from t limit 10 percent")
    assert (limit["count"], limit["percent"]) == ("10", True)
    (plain,) = _transforms("from t limit 10")
    assert "percent" not in plain


# --- V9: TRY_CAST ---------------------------------------------------------


def test_try_cast_keeps_try() -> None:
    back = json_to_asql(_visual("from t select try_cast(a as int) as b"))
    assert "TRY_CAST(a AS INT)" in back


# --- V10: comments ---------------------------------------------------------

_COMMENTED = """-- header
from orders -- source
& customers on orders.cid = customers.id -- join
where amount > 10 -- filter
  and status = 'x' -- second filter
group by region ( sum(amount) as total )
having total > 5 -- having
order by -total -- order
limit 10 -- limit
"""


def _sql_comments(sql: str) -> list[str]:
    return sorted(c.strip() for c in re.findall(r"/\*(.*?)\*/", sql, re.S))


def _json_comments(pipelines: list[dict[str, t.Any]]) -> list[tuple[str, list[str]]]:
    found = []
    for pipeline in pipelines:
        found.append(("pipeline", pipeline.get("comments", [])))
        found.append(("from", pipeline["from"].get("comments", [])))
        for transform in pipeline["transforms"]:
            found.append((transform["type"], transform.get("comments", [])))
    return [(where, comments) for where, comments in found if comments]


def test_comments_are_printed_and_survive() -> None:
    pipelines = _visual(_COMMENTED)
    back = json_to_asql(pipelines)
    expected = _sql_comments(asql.transpile(_COMMENTED)[0])
    assert expected == [
        "filter",
        "having",
        "header",
        "join",
        "limit",
        "order",
        "second filter",
        "source",
    ]
    # every comment the compiler keeps is in the JSON, the text and its SQL
    assert sorted(c for _, cs in _json_comments(pipelines) for c in cs) == expected
    assert _sql_comments(asql.transpile(back)[0]) == expected
    # and each stays on the step it was written on
    assert _json_comments(_visual(back)) == _json_comments(pipelines)
    assert _json_comments(pipelines) == [
        ("pipeline", ["header"]),
        ("from", ["source"]),
        ("join", ["join"]),
        ("where", ["filter", "second filter"]),
        ("having", ["having"]),
        ("order_by", ["order"]),
        ("limit", ["limit"]),
    ]


def test_comments_of_a_sql_query_are_kept() -> None:
    query = "SELECT a, /* agg */ SUM(b) AS s FROM t JOIN u USING (id) /* tail */"
    (pipeline,) = _visual(query, read="duckdb")
    assert _json_comments([pipeline]) == [("join", ["tail"]), ("select", ["agg"])]
    back = json_to_asql([pipeline])
    assert "/* tail */" in back and "/* agg */" in back
    assert _json_comments(_visual(back)) == _json_comments([pipeline])


def test_comment_text_cannot_break_out() -> None:
    """A line break or `*/` in a comment must not end it early."""
    text = json_to_asql(
        [
            {
                "from": {"table": "t", "comments": ["one", "two"]},
                "comments": ["a\nb */ limit 1"],
                "transforms": [
                    {"type": "where", "condition": "x", "comments": ["why"]},
                ],
            }
        ]
    )
    # Text no block comment can hold is line comments, a line each.
    assert text.splitlines() == [
        "-- a",
        "-- b */ limit 1",
        "from t /* one */ /* two */",
        "  where x /* why */",
    ]
    (tree,) = sqlglot.parse(asql.transpile(text)[0], read="duckdb")
    assert tree is not None and tree.args.get("limit") is None


def test_set_operation_comments_reach_a_pipeline() -> None:
    pipelines = _visual("-- one\nfrom a -- ta\nunion all\n-- two\nfrom b -- tb\n")
    assert _json_comments(pipelines) == [
        ("pipeline", ["one"]),
        ("from", ["ta"]),
        ("pipeline", ["two"]),
        ("from", ["tb"]),
    ]


# --- V11: text the parser has to read back ---------------------------------


@pytest.mark.parametrize("clause", ["REPLACE (a + 1 AS a)", "RENAME (a AS b)"])
def test_star_replace_keeps_its_column_order(clause: str) -> None:
    """`replace` / `rename` after `*` in a `select` is the star's own: the
    column keeps its place (the steps of those names move it to the end)."""
    read = "duckdb" if clause.startswith("REPLACE") else "snowflake"
    query = f"SELECT * {clause} FROM t"
    back = json_to_asql(_visual(query, read=read))
    assert asql.transpile(back, write=read) == sqlglot.transpile(
        query, read=read, write=read
    )


def test_group_concat_from_another_dialect_reads_back() -> None:
    query = "SELECT k, GROUP_CONCAT(DISTINCT a ORDER BY b SEPARATOR '-') AS s FROM t GROUP BY k"
    back = json_to_asql(_visual(query, read="mysql"))
    assert "STRING_AGG(DISTINCT a, '-' ORDER BY b)" in back
    expected = sqlglot.transpile(query, read="mysql", write="postgres")[0]
    assert _tree(asql.transpile(back, write="postgres")[0], "postgres") == _tree(
        expected, "postgres"
    )


# --- V12: `--` -------------------------------------------------------------


def test_negated_negative_is_not_a_comment() -> None:
    back = json_to_asql(_visual("from t where a = -(-b) and c = 1"))
    assert "--" not in back
    assert asql.transpile(back)[0].endswith("AND c = 1")


def test_descending_negative_order_key_is_not_a_comment() -> None:
    text = json_to_asql(
        [
            {
                "from": {"table": "t"},
                "transforms": [
                    {
                        "type": "order_by",
                        "expressions": [{"expression": "-y", "direction": "desc"}],
                    },
                    {"type": "limit", "count": 3},
                ],
            }
        ]
    )
    assert "--" not in text
    assert asql.transpile(text) == ["SELECT * FROM t ORDER BY (-y) DESC LIMIT 3"]


# --- V13: explode ----------------------------------------------------------


def test_two_explodes_are_two_transforms() -> None:
    transforms = _transforms("from posts explode tags as tag explode cats as cat")
    assert [(tr["type"], tr["array"], tr["name"]) for tr in transforms] == [
        ("explode", "tags", "tag"),
        ("explode", "cats", "cat"),
    ]


def test_explode_after_a_sql_join_is_not_dropped() -> None:
    """The parser hung this `explode` on the UNNEST before it, which does not
    print joins."""
    sql = asql.transpile(
        "from posts cross join unnest(tags) as tag explode cats as cat"
    )
    assert sql == [
        "SELECT * FROM posts CROSS JOIN UNNEST(tags) AS tag CROSS JOIN UNNEST(cats) AS cat(cat)"
    ]


# --- V14: names keep their quoting -----------------------------------------


def test_positional_parameter_is_not_quoted() -> None:
    (where,) = _transforms("from t where a = $1")
    assert where["condition"] == "a = $1"


@pytest.mark.parametrize("dialect", ["snowflake", "postgres"])
def test_quoting_decides_case_sensitivity_and_is_kept(dialect: str) -> None:
    query = (
        "from `Orders` as `O` where `O`.`Total` > total select `Total` as `T`, total"
    )
    back = json_to_asql(_visual(query))
    assert asql.transpile(back, write=dialect) == asql.transpile(query, write=dialect)


# --- V15: TABLESAMPLE ------------------------------------------------------


def test_tablesample_without_a_method_is_not_bernoulli() -> None:
    query = "SELECT * FROM t TABLESAMPLE (10 PERCENT)"
    back = json_to_asql(_visual(query))
    assert "BERNOULLI" not in back.upper()
    assert asql.transpile(back) == asql.transpile(query)
    (sample,) = _transforms("from t sample 10%")
    assert (sample["type"], sample["size"], sample["percent"]) == ("sample", "10", True)


# --- found on the way --------------------------------------------------------


def test_with_recursive_keeps_its_cte() -> None:
    query = (
        "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 5) "
        "SELECT * FROM r"
    )
    back = json_to_asql(_visual(query))
    assert back.lower().startswith("with recursive r as (")
    assert asql.transpile(back) == asql.transpile(query)


def test_step_word_after_a_comma_is_a_function_call() -> None:
    assert asql.transpile("from t select a, left(name, 2) as l limit 3") == [
        "SELECT a, LEFT(name, 2) AS l FROM t LIMIT 3"
    ]
    with pytest.raises(sqlglot.errors.ParseError, match="Trailing comma"):
        asql.transpile("from t select a, where a = 1")
