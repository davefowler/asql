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
from asql.errors import ASQLCompilationError
from asql.json_schema import _expression_to_asql, json_to_asql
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


def test_count_of_a_column_is_still_structured() -> None:
    """`#(col)` is never an entity count, so it stays `count(col)`."""
    (group,) = _transforms("from orders group by status ( #(amount) as c )")
    assert group["aggregates"] == [
        {"function": "count", "column": "amount", "alias": "c"}
    ]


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


def test_limit_percent_is_structured() -> None:
    (limit,) = _transforms("from t limit 10 percent")
    assert (limit["count"], limit["percent"]) == (10, True)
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


def test_comments_of_a_raw_pipeline_are_kept() -> None:
    query = "SELECT a, /* agg */ SUM(b) AS s FROM t JOIN u USING (id) /* tail */"
    (pipeline,) = _visual(query)
    assert pipeline["raw"]
    assert sorted(pipeline["comments"]) == ["agg", "tail"]
    back = json_to_asql([pipeline])
    assert _sql_comments(asql.transpile(back)[0]) == ["agg", "tail"]


def test_comment_text_cannot_break_out() -> None:
    """A line break or `*/` in a comment must not end it early."""
    text = json_to_asql(
        [
            {
                "from": {"table": "t", "comments": ["one", "two"]},
                "comments": ["a\nb */ limit 1"],
                "transforms": [
                    {
                        "type": "where",
                        "condition": {"type": "column", "name": "x"},
                        "comments": ["why"],
                    },
                    {"type": "select", "columns": [], "comments": ["nothing"]},
                ],
            }
        ]
    )
    assert asql.transpile(text)[0].startswith("/* a\nb * / limit 1 */ SELECT * FROM t")
    assert text.splitlines()[2:] == [
        "from t  /* one */ /* two */",
        "  where x  -- why",
        "-- nothing",
    ]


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
def test_star_replace_raises_instead_of_changing_column_order(clause: str) -> None:
    """ASQL reads `replace` / `rename` after `*` as its own steps, which move
    the column to the end; there is no text that keeps its place."""
    read = "duckdb" if clause.startswith("REPLACE") else "snowflake"
    with pytest.raises(ASQLCompilationError, match="has no ASQL spelling"):
        sqlglot.transpile(f"SELECT * {clause} FROM t", read=read, write="visual_asql")


def test_group_concat_from_another_dialect_reads_back() -> None:
    query = "SELECT k, GROUP_CONCAT(DISTINCT a ORDER BY b SEPARATOR '-') AS s FROM t GROUP BY k"
    back = json_to_asql(_visual(query, read="mysql"))
    assert "STRING_AGG(DISTINCT a, '-' ORDER BY b)" in back
    expected = sqlglot.transpile(query, read="mysql", write="postgres")[0]
    assert _tree(asql.transpile(back, write="postgres")[0], "postgres") == _tree(
        expected, "postgres"
    )


# --- V12: `--` -------------------------------------------------------------


@pytest.mark.parametrize(
    "operand",
    [
        {"type": "literal", "value": -1, "data_type": "number"},
        {
            "type": "unary_op",
            "operator": "-",
            "operand": {"type": "column", "name": "b"},
        },
        {"type": "raw", "asql": "-b"},
    ],
)
def test_negated_negative_is_not_a_comment(operand: dict[str, t.Any]) -> None:
    text = _expression_to_asql(
        {"type": "unary_op", "operator": "-", "operand": operand}
    )
    assert "--" not in text
    sql = asql.transpile(f"from t where a = {text} and c = 1")[0]
    assert sql.endswith("AND c = 1")


def test_descending_negative_order_key_is_not_a_comment() -> None:
    text = json_to_asql(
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
    )
    assert "--" not in text
    assert asql.transpile(text) == ["SELECT * FROM t ORDER BY (-y) DESC LIMIT 3"]


# --- V13: explode ----------------------------------------------------------


def test_two_explodes_are_two_transforms() -> None:
    transforms = _transforms("from posts explode tags as tag explode cats as cat")
    assert [(tr["type"], tr["column"], tr["alias"]) for tr in transforms] == [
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
    assert where["condition"]["right"] == {"type": "raw", "asql": "$1"}


@pytest.mark.parametrize("dialect", ["snowflake", "postgres"])
def test_quoting_decides_case_sensitivity_and_is_kept(dialect: str) -> None:
    query = (
        "from `Orders` as `O` where `O`.`Total` > total select `Total` as `T`, total"
    )
    back = json_to_asql(_visual(query))
    assert asql.transpile(back, write=dialect) == asql.transpile(query, write=dialect)


# --- V15: TABLESAMPLE ------------------------------------------------------


def test_tablesample_without_a_method_is_not_bernoulli() -> None:
    (pipeline,) = _visual("SELECT * FROM t TABLESAMPLE (10 PERCENT)")
    assert pipeline["transforms"] == []
    assert pipeline["from"]["raw"] == "t TABLESAMPLE (10 PERCENT)"
    (sample,) = _transforms("from t sample 10%")
    assert (sample["type"], sample["size"]) == ("sample", "10%")


# --- found on the way --------------------------------------------------------


def test_with_recursive_keeps_its_cte() -> None:
    query = (
        "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 5) "
        "SELECT * FROM r"
    )
    assert json_to_asql(_visual(query)).startswith("WITH RECURSIVE r AS (")


def test_step_word_after_a_comma_is_a_function_call() -> None:
    assert asql.transpile("from t select a, left(name, 2) as l limit 3") == [
        "SELECT a, LEFT(name, 2) AS l FROM t LIMIT 3"
    ]
    with pytest.raises(sqlglot.errors.ParseError, match="Trailing comma"):
        asql.transpile("from t select a, where a = 1")
