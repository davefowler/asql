"""Regressions for the parser and step bugs found by the 2026-11-30 audit
(`ai_notes/audit-2026-11-30.md`, the L findings)."""

from __future__ import annotations

import duckdb
import pytest

import asql


def compile_(query: str, write: str = "duckdb", **settings: object) -> str:
    return asql.transpile(query, write=write, **settings)[0]


def rows(query: str, setup: str) -> list[tuple]:
    con = duckdb.connect()
    con.execute(setup)
    return con.execute(compile_(query)).fetchall()


T = """
create table t (a int, b int, c int);
insert into t values (1, 1, 0), (1, 2, 1), (2, 1, 1), (2, 2, 1), (3, 1, 0), (null, 5, 1);
"""


class TestStepsAfterADedupe:
    """L1: a step after `per ... first by` reads the rows the dedupe kept."""

    def test_where_filters_the_kept_rows(self):
        staged = rows("from t per a first by b stash as f\n\nfrom f where c = 1", T)
        assert sorted(
            rows("from t per a first by b where c = 1", T), key=repr
        ) == sorted(staged, key=repr)
        assert len(staged) == 2

    def test_group_by_counts_the_kept_rows(self):
        result = rows("from t per a first by b group by c (# as n) order by c", T)
        assert result == [(0, 2), (1, 2)]

    def test_second_dedupe_reads_the_first(self):
        result = rows("from t per a first by b per c first by -a", T)
        assert len(result) == 2

    def test_order_and_limit_stay_on_the_same_select(self):
        sql = compile_("from t per a first by b order by a limit 2")
        assert "WITH" not in sql


class TestSample:
    """L2: a sample reads the rows of the query so far."""

    def test_sample_after_order_by_is_not_the_first_rows(self):
        sql = compile_("from t order by a sample 2")
        assert "ORDER BY a NULLS FIRST)" in sql  # the ordering is its own stage
        assert "ORDER BY RANDOM() LIMIT 2" in sql

    def test_percentage_after_group_by_samples_the_groups(self):
        sql = compile_("from t group by a (sum(b) as s) sample 10%")
        assert "FROM t TABLESAMPLE" not in sql
        assert "TABLESAMPLE BERNOULLI (10 PERCENT)" in sql

    def test_percentage_after_a_join_samples_the_joined_rows(self):
        sql = compile_("from t & u on t.a = u.a sample 10%")
        assert "FROM t TABLESAMPLE" not in sql

    def test_plain_table_is_sampled_in_place(self):
        assert compile_("from t where a > 1 sample 10%") == (
            "SELECT * FROM t TABLESAMPLE BERNOULLI (10 PERCENT) WHERE a > 1"
        )


class TestRelativeDateOperand:
    """L4: `7 days ago` is one operand."""

    def test_subtracting_a_relative_date(self):
        sql = compile_("from t select d - 7 days ago as age")
        assert "d - (CURRENT_TIMESTAMP - INTERVAL '7' DAY)" in sql

    def test_comparison_needs_no_parentheses(self):
        assert compile_("from t where d > 7 days ago").endswith(
            "WHERE d > CURRENT_TIMESTAMP - INTERVAL '7' DAY"
        )


class TestOrderBy:
    def test_descending_shorthand_keeps_explicit_nulls(self):
        """L12: `-a nulls first` lost the null ordering."""
        result = rows("from t select a order by -a nulls first limit 1", T)
        assert result == [(None,)]
        assert rows("from t select a order by -a limit 1", T) == [(3,)]


class TestDateLiterals:
    """L11: a partial time was read and thrown away."""

    @pytest.mark.parametrize(
        ("literal", "expected"),
        [
            ("@2024-01-15T10", "2024-01-15 10:00:00"),
            ("@2024-01-15T10:30", "2024-01-15 10:30:00"),
            ("@2024-01-15T10:30:15", "2024-01-15 10:30:15"),
        ],
    )
    def test_time_parts(self, literal, expected):
        assert f"CAST('{expected}' AS TIMESTAMP)" in compile_(
            f"from t select {literal} as x"
        )

    @pytest.mark.parametrize(
        "literal", ["@2024-13-45", "@2024-02-30", "@2024-01-15T25:00"]
    )
    def test_impossible_dates_raise(self, literal):
        with pytest.raises(Exception, match="is not a"):
            compile_(f"from t where d > {literal}")


class TestNothingIsDroppedSilently:
    """L14-L16: an empty or partial payload is an error, not a query without it."""

    @pytest.mark.parametrize(
        "query",
        [
            "from t group by a (sum(b) as s) having",
            "from t qualify",
            "from t extend",
            "from t extend a as b,",
            "from t dense rank",
            "from t per a first by",
            "from t number by",
            "from t select when a > 1 then 'x', otherwise",
            "from t select a ? b :",
            "from t group by a ()",
            "from t group by a (sum(b) as s,)",
            "from t limit 5 offset",
            "from t order by",
            "from t limit",
            "from t select ##",
            "from t group by c (first(b order by a, b) as fb)",
            "from t select rolling_sum(b, a) as r order by a",
            "from t select rolling_avg(a) as r order by a",
            "from t select bucket(a, [0, 10], ['lo', 'hi']) as k",
            "from t select bucket(a) as k",
            "from t select bucket(a, 5) as k",
            "from t select now(1)",
        ],
    )
    def test_raises_an_asql_or_parse_error(self, query):
        import sqlglot.errors

        from asql.errors import ASQLError

        with pytest.raises((ASQLError, sqlglot.errors.ParseError)) as raised:
            compile_(query)
        message = str(raised.value)
        assert "Required keyword" not in message and "cannot be None" not in message

    def test_bare_group_by_is_the_distinct_keys(self):
        assert rows("from t group by c order by c", T) == [(0,), (1,)]
        assert compile_("from t group by a as x") == "SELECT a AS x FROM t GROUP BY x"


class TestCountShorthand:
    """L13: only a bare word was read as the column."""

    def test_quoted_column(self):
        assert compile_("from t select #`a` as n") == 'SELECT COUNT("a") AS n FROM t'

    def test_qualified_column(self):
        assert "COUNT(t.id)" in compile_("from t select #t.id as n")
        assert "COUNT(DISTINCT t.id)" in compile_("from t select ##t.id as n")
