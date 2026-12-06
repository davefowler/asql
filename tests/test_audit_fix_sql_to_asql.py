"""Audit 2026-11-30, L7 and L10.

L7: SQL → ASQL must not drop a clause. Each clause either prints as ASQL that
compiles back to the same meaning (checked by running the original SQL and the
round-tripped SQL on DuckDB) or raises ASQLCompilationError naming the clause.

L10: `day of week` on PostgreSQL and BigQuery, `explode ... as` on BigQuery.
"""

from __future__ import annotations

import typing as t

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLCompilationError, ASQLDialectError


@pytest.fixture(scope="module")
def con() -> t.Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect()
    connection.execute(
        """
        CREATE TABLE t AS SELECT * FROM (VALUES
            (1, 10, 'x'), (1, 20, 'y'), (1, NULL, 'z'),
            (2, 5, 'x'), (2, 5, 'y'), (3, NULL, 'x'), (NULL, 7, 'y')
        ) AS v(a, b, c)
        """
    )
    connection.execute(
        "CREATE TABLE u AS SELECT * FROM (VALUES (1, 'one'), (2, 'two'), (4, 'four')) AS v(a, d)"
    )
    connection.execute(
        "CREATE TABLE s AS SELECT * FROM (VALUES ('1'), ('x'), (NULL)) AS v(txt)"
    )
    yield connection
    connection.close()


def to_asql(sql: str, read: str = "duckdb") -> str:
    return sqlglot.transpile(sql, read=read, write="asql")[0]


def _rows(con: duckdb.DuckDBPyConnection, sql: str, ordered: bool) -> list[t.Any]:
    rows = con.execute(sql).fetchall()
    return rows if ordered else sorted(rows, key=repr)


def assert_same_rows(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    read: str = "duckdb",
    ordered: bool = False,
) -> str:
    """Run `sql` and its SQL → ASQL → SQL round trip on DuckDB; return the ASQL."""
    original = sqlglot.transpile(sql, read=read, write="duckdb")[0]
    text = to_asql(sql, read)
    back = asql.transpile(text, write="duckdb")[0]
    expected = _rows(con, original, ordered)
    actual = _rows(con, back, ordered)
    assert actual == expected, f"ASQL:\n{text}\nSQL:\n{back}"
    return text


# =============================================================================
# L7: clauses with an ASQL spelling
# =============================================================================


class TestQualify:
    def test_qualify_is_kept(self, con: duckdb.DuckDBPyConnection) -> None:
        text = assert_same_rows(
            con,
            "SELECT a, b FROM t QUALIFY ROW_NUMBER() OVER (PARTITION BY a ORDER BY b, c) = 1",
        )
        assert "qualify" in text

    def test_qualify_after_group_by(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con,
            "SELECT a, SUM(b) AS total FROM t GROUP BY a "
            "QUALIFY RANK() OVER (ORDER BY SUM(b) DESC NULLS LAST) <= 2",
        )

    def test_qualify_with_select_star(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con,
            "SELECT * FROM t QUALIFY ROW_NUMBER() OVER (PARTITION BY a ORDER BY b, c) = 1",
        )


class TestDistinctOn:
    def test_single_tie_break_prints_per_first(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        text = assert_same_rows(
            con,
            "SELECT DISTINCT ON (c) c, b FROM t ORDER BY c, b DESC NULLS LAST",
            read="postgres",
            ordered=True,
        )
        assert "per c first by -b" in text

    def test_null_ordering_of_the_tie_break_is_kept(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        # PostgreSQL's `b DESC` puts NULL first, so the NULL row is the one kept;
        # `per c first by -b` would keep the largest b.
        text = assert_same_rows(
            con,
            "SELECT DISTINCT ON (c) c, b FROM t ORDER BY c, b DESC",
            read="postgres",
            ordered=True,
        )
        assert "nulls first" in text

    def test_several_tie_breaks(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con,
            "SELECT DISTINCT ON (a) a, b, c FROM t ORDER BY a, b DESC, c LIMIT 3",
            read="postgres",
            ordered=True,
        )

    def test_order_key_not_in_the_projection(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        assert_same_rows(
            con,
            "SELECT DISTINCT ON (a) a, c FROM t WHERE b IS NOT NULL ORDER BY a, b DESC",
            read="postgres",
            ordered=True,
        )

    def test_on_a_computed_output_column(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con,
            "SELECT DISTINCT ON (k) a % 2 AS k, c FROM t WHERE a IS NOT NULL ORDER BY k, c",
            read="postgres",
            ordered=True,
        )

    def test_with_group_by_dedupes_the_grouped_rows(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        assert_same_rows(
            con,
            "SELECT DISTINCT ON (c) c, a, COUNT(*) AS n FROM t WHERE a IS NOT NULL "
            "GROUP BY c, a ORDER BY c, n DESC, a",
            read="postgres",
            ordered=True,
        )

    def test_mix_of_source_and_computed_references_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="DISTINCT ON"):
            to_asql(
                "SELECT DISTINCT ON (k) a % 2 AS k, c FROM t ORDER BY k, b",
                read="postgres",
            )


class TestWindowClause:
    def test_named_window_is_inlined(self, con: duckdb.DuckDBPyConnection) -> None:
        text = assert_same_rows(
            con,
            "SELECT a, b, c, SUM(b) OVER w AS s FROM t "
            "WINDOW w AS (PARTITION BY a ORDER BY b, c)",
        )
        assert "PARTITION BY a" in text

    def test_window_extending_a_named_one(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con,
            "SELECT a, b, c, ROW_NUMBER() OVER (w ORDER BY b, c) AS n FROM t "
            "WINDOW w AS (PARTITION BY a)",
        )


class TestStarModifiers:
    def test_star_replace(self, con: duckdb.DuckDBPyConnection) -> None:
        text = assert_same_rows(con, "SELECT * REPLACE (UPPER(c) AS c) FROM t")
        assert "upper" in text.lower()

    def test_star_exclude(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(con, "SELECT * EXCLUDE (c) FROM t")

    def test_star_rename(self, con: duckdb.DuckDBPyConnection) -> None:
        sql = "SELECT * RENAME (c AS label) FROM t"
        back = asql.transpile(to_asql(sql, "snowflake"), write="duckdb")[0]
        assert [d[0] for d in con.execute(back).description] == ["a", "b", "label"]


class TestNullOrdering:
    @pytest.mark.parametrize(
        "order",
        [
            "b NULLS FIRST, c",
            "b NULLS LAST, c",
            "b DESC NULLS FIRST, c",
            "b DESC NULLS LAST, c",
            "b, c",  # DuckDB's default is NULLS LAST; ASQL's is not
            "b DESC, c",
        ],
    )
    def test_order_by_nulls(self, con: duckdb.DuckDBPyConnection, order: str) -> None:
        assert_same_rows(con, f"SELECT b, c FROM t ORDER BY {order}", ordered=True)

    def test_postgres_default_nulls_are_large(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        # PostgreSQL sorts NULL last ascending and first descending.
        text = to_asql("SELECT b FROM t ORDER BY b DESC", read="postgres")
        back = asql.transpile(text, write="duckdb")[0]
        assert con.execute(back).fetchall()[0] == (None,)

    def test_asql_default_prints_no_null_ordering(self) -> None:
        # MySQL sorts NULL as the smallest value, which is ASQL's own default.
        text = to_asql("SELECT b FROM t ORDER BY b, c DESC", read="mysql")
        assert "nulls" not in text.lower()

    def test_null_ordering_inside_a_window(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        assert_same_rows(
            con,
            "SELECT b, c, ROW_NUMBER() OVER (ORDER BY b DESC NULLS FIRST, c) AS n FROM t",
        )

    def test_suffix_style(self) -> None:
        text = sqlglot.transpile(
            "SELECT b FROM t ORDER BY b DESC NULLS FIRST",
            read="duckdb",
            write=asql.ASQL(descending="suffix"),
        )[0]
        back = asql.transpile(text, write="duckdb")[0]
        assert "DESC NULLS FIRST" in back


class TestJoins:
    def test_using_becomes_on(self, con: duckdb.DuckDBPyConnection) -> None:
        text = assert_same_rows(
            con, "SELECT t.b, u.d FROM t JOIN u USING (a)", ordered=False
        )
        assert "on t.a = u.a" in text

    def test_using_unqualified_reference(self, con: duckdb.DuckDBPyConnection) -> None:
        # `a` is not ambiguous under USING; under ON it would be.
        assert_same_rows(con, "SELECT a, b, d FROM t LEFT JOIN u USING (a) WHERE a > 1")

    def test_using_right_join_reference(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(con, "SELECT a, d FROM t RIGHT JOIN u USING (a)")

    def test_using_with_aliases(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(con, "SELECT x.b, y.d FROM t AS x JOIN u AS y USING (a)")

    @pytest.mark.parametrize("side", ["", "LEFT ", "RIGHT ", "FULL "])
    @pytest.mark.parametrize("star", ["*", "* EXCLUDE (b)", "u.d, *"])
    def test_star_over_using_raises(
        self, con: duckdb.DuckDBPyConnection, side: str, star: str
    ) -> None:
        # PR #34 review, finding 2. USING returns the merged column once;
        # the ON spelling returns it once per table, and for RIGHT/FULL the
        # first of the two is NULL where USING has the value.
        using = f"SELECT {star} FROM t {side}JOIN u USING (a)"
        on = f"SELECT {star} FROM t {side}JOIN u ON t.a = u.a"
        assert _rows(con, using, False) != _rows(con, on, False)
        with pytest.raises(ASQLCompilationError, match=r"SELECT \* over.*USING"):
            to_asql(using)

    def test_star_over_using_error_says_what_to_write(self) -> None:
        with pytest.raises(ASQLCompilationError, match="List the columns") as raised:
            to_asql("SELECT * FROM t RIGHT JOIN u USING (a)")
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None
        assert diagnostic.code == "ERR-SQL-JOIN-USING"
        assert diagnostic.span is not None

    @pytest.mark.parametrize("side", ["", "LEFT ", "RIGHT ", "FULL "])
    def test_qualified_star_over_using(
        self, con: duckdb.DuckDBPyConnection, side: str
    ) -> None:
        # `t.*` is one table's columns under USING and under ON alike.
        assert_same_rows(con, f"SELECT t.*, u.d FROM t {side}JOIN u USING (a)")
        assert_same_rows(con, f"SELECT u.*, t.b FROM t {side}JOIN u USING (a)")

    def test_count_star_over_using(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(con, "SELECT COUNT(*) FROM t RIGHT JOIN u USING (a)")

    def test_using_full_join_with_merged_column_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="USING"):
            to_asql("SELECT a FROM t FULL JOIN u USING (a)")

    def test_using_after_another_join_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="USING"):
            to_asql("SELECT * FROM t JOIN u ON t.a = u.a JOIN s USING (a)")

    def test_natural_join_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="NATURAL"):
            to_asql("SELECT * FROM t NATURAL JOIN u")

    def test_semi_join_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="SEMI"):
            to_asql("SELECT * FROM t SEMI JOIN u ON t.a = u.a")

    def test_asof_join_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="ASOF"):
            to_asql("SELECT * FROM t ASOF JOIN u ON t.a >= u.a")

    def test_comma_join_is_a_cross_join(self, con: duckdb.DuckDBPyConnection) -> None:
        # Printed as `& u`, ASQL would look for a relationship to join on.
        assert_same_rows(con, "SELECT t.b, u.d FROM t, u WHERE t.a = u.a")


class TestRecursive:
    def test_with_recursive(self, con: duckdb.DuckDBPyConnection) -> None:
        text = assert_same_rows(
            con,
            "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 5) "
            "SELECT * FROM r",
        )
        assert "recursive" in text.lower()

    def test_cte_column_names(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con, "WITH r(k, v) AS (SELECT a, b FROM t) SELECT k, v FROM r WHERE v > 5"
        )

    def test_recursive_with_column_names(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con,
            "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 4) "
            "SELECT n FROM r",
        )


class TestTryFunctions:
    def test_try_cast(self, con: duckdb.DuckDBPyConnection) -> None:
        # A plain cast of 'x' to INT fails; TRY_CAST gives NULL.
        text = assert_same_rows(con, "SELECT TRY_CAST(txt AS INT) AS n FROM s")
        assert "try_cast" in text.lower()

    def test_safe_cast(self) -> None:
        text = to_asql("SELECT SAFE_CAST(txt AS INT64) AS n FROM s", read="bigquery")
        assert asql.transpile(text, write="bigquery")[0] == (
            "SELECT SAFE_CAST(txt AS INT64) AS n FROM s"
        )

    def test_plain_cast_is_still_double_colon(self) -> None:
        assert "txt::INT" in to_asql("SELECT CAST(txt AS INT) AS n FROM s")

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT TRY_TO_NUMBER(txt) FROM s",
            "SELECT TRY_TO_DATE(txt) FROM s",
            "SELECT TRY_PARSE_JSON(txt) FROM s",
        ],
    )
    def test_try_variant_without_a_spelling_raises(self, sql: str) -> None:
        with pytest.raises(ASQLCompilationError, match="TRY_"):
            to_asql(sql, read="snowflake")

    def test_bigquery_safe_prefix_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="SAFE"):
            to_asql("SELECT SAFE.SUBSTR(txt, 1) FROM s", read="bigquery")


class TestLimit:
    def test_fetch_first(self, con: duckdb.DuckDBPyConnection) -> None:
        text = assert_same_rows(
            con,
            "SELECT b, c FROM t ORDER BY b, c FETCH FIRST 3 ROWS ONLY",
            read="postgres",
            ordered=True,
        )
        assert "limit 3" in text

    def test_fetch_with_offset(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con,
            "SELECT b, c FROM t ORDER BY b, c OFFSET 2 ROWS FETCH NEXT 3 ROWS ONLY",
            read="postgres",
            ordered=True,
        )

    def test_fetch_with_ties_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="WITH TIES"):
            to_asql(
                "SELECT b FROM t ORDER BY b FETCH FIRST 3 ROWS WITH TIES",
                read="postgres",
            )

    def test_limit_percent_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="PERCENT"):
            to_asql("SELECT b FROM t LIMIT 10 PERCENT")


class TestOrderByAll:
    def test_order_by_all(self, con: duckdb.DuckDBPyConnection) -> None:
        text = assert_same_rows(
            con, "SELECT c, b AS amount FROM t ORDER BY ALL DESC", ordered=True
        )
        assert "order by -c, -amount" in text

    def test_order_by_all_over_star_raises(self) -> None:
        with pytest.raises(ASQLCompilationError, match="ORDER BY ALL"):
            to_asql("SELECT * FROM t ORDER BY ALL")


class TestGroupBy:
    def test_filtered_count_parses_back(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(
            con, "SELECT a, COUNT(*) FILTER (WHERE b > 5) AS n FROM t GROUP BY a"
        )

    def test_group_by_all(self, con: duckdb.DuckDBPyConnection) -> None:
        text = assert_same_rows(
            con, "SELECT a, c, SUM(b) AS total, COUNT(*) AS n FROM t GROUP BY ALL"
        )
        assert "group by a, c" in text

    def test_group_by_all_with_an_expression_key(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        assert_same_rows(
            con, "SELECT a % 2 AS parity, MAX(b) AS top FROM t GROUP BY ALL"
        )

    def test_group_by_all_without_keys(self, con: duckdb.DuckDBPyConnection) -> None:
        assert_same_rows(con, "SELECT SUM(b) AS total FROM t GROUP BY ALL")

    @pytest.mark.parametrize(
        ("clause", "name"),
        [
            ("ROLLUP (a, c)", "ROLLUP"),
            ("CUBE (a, c)", "CUBE"),
            ("GROUPING SETS ((a), (c))", "GROUPING SETS"),
            ("a, ROLLUP (c)", "ROLLUP"),
        ],
    )
    def test_grouping_sets_raise(self, clause: str, name: str) -> None:
        with pytest.raises(ASQLCompilationError, match=name):
            to_asql(f"SELECT a, c, SUM(b) AS total FROM t GROUP BY {clause}")


class TestNothingElseIsDropped:
    """Clauses the generator has no branch for raise instead of vanishing."""

    @pytest.mark.parametrize(
        ("sql", "read", "name"),
        [
            ("SELECT a FROM t FOR UPDATE", "postgres", "FOR UPDATE"),
            ("SELECT a INTO x FROM t", "postgres", "INTO"),
            ("SELECT a FROM t DISTRIBUTE BY a", "hive", "DISTRIBUTE BY"),
            ("SELECT a FROM t CLUSTER BY a", "hive", "CLUSTER BY"),
            ("SELECT AS STRUCT a FROM t", "bigquery", "SELECT AS STRUCT"),
            ("SELECT a FROM t LATERAL VIEW EXPLODE(x) y AS z", "hive", "LATERAL VIEW"),
        ],
    )
    def test_unprinted_select_clause_raises(
        self, sql: str, read: str, name: str
    ) -> None:
        with pytest.raises(ASQLCompilationError, match=name):
            to_asql(sql, read=read)

    @pytest.mark.parametrize("hint", ["MATERIALIZED", "NOT MATERIALIZED"])
    def test_materialized_cte_is_kept(self, hint: str) -> None:
        sql = f"WITH r AS {hint} (SELECT a FROM t) SELECT * FROM r"
        back = asql.transpile(to_asql(sql, read="postgres"), write="postgres")[0]
        assert back == sql

    def test_error_says_what_to_do(self) -> None:
        with pytest.raises(ASQLCompilationError) as error:
            to_asql("SELECT * FROM t NATURAL JOIN u")
        assert "ON" in str(error.value)

    def test_plain_query_is_unchanged(self) -> None:
        sql = (
            "SELECT a, SUM(b) AS total FROM t WHERE c = 'x' GROUP BY a "
            "HAVING SUM(b) > 1 ORDER BY a DESC LIMIT 5 OFFSET 1"
        )
        assert to_asql(sql, read="mysql") == (
            "from t\nwhere c = 'x'\ngroup by a\nhaving SUM(b) > 1\n"
            "select a, SUM(b) AS total\norder by -a\nlimit 5\noffset 1"
        )


# =============================================================================
# L10: target spellings
# =============================================================================


class TestDayOfWeek:
    def test_postgres(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="postgres")[0]
        assert sql == "SELECT EXTRACT(DOW FROM d) AS dow FROM t"

    def test_redshift(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="redshift")[0]
        assert "DAY_OF_WEEK" not in sql
        assert "DOW" in sql

    def test_bigquery(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="bigquery")[0]
        # BigQuery counts from 1; `day of week` is 0 (Sunday) to 6 everywhere.
        assert sql == "SELECT (EXTRACT(DAYOFWEEK FROM d) - 1) AS dow FROM t"

    def test_mysql_counts_from_one(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="mysql")[0]
        assert sql == "SELECT (DAYOFWEEK(d) - 1) AS dow FROM t"

    def test_function_form(self) -> None:
        sql = asql.transpile("from t select day_of_week(d) as dow", write="postgres")[0]
        assert sql == "SELECT EXTRACT(DOW FROM d) AS dow FROM t"

    def test_function_form_matches_the_operator(self) -> None:
        for write in ("duckdb", "bigquery", "mysql"):
            spoken = asql.transpile("from t select day of week d as dow", write=write)
            for call in ("day_of_week(d)", "dayofweek(d)"):
                called = asql.transpile(f"from t select {call} as dow", write=write)
                assert called == spoken, (write, call)

    def test_sql_that_counts_from_one_says_so_in_asql(self) -> None:
        # MySQL's DAYOFWEEK is 1 (Sunday) to 7; DuckDB's is 0 to 6.
        from_mysql = sqlglot.transpile(
            "SELECT DAYOFWEEK(d) AS dow FROM t", read="mysql", write="asql"
        )[0]
        assert "(DAY_OF_WEEK(d::DATE) + 1)" in from_mysql
        from_duckdb = sqlglot.transpile(
            "SELECT DAYOFWEEK(d) AS dow FROM t", read="duckdb", write="asql"
        )[0]
        assert "DAY_OF_WEEK(d) AS dow" in from_duckdb
        assert asql.transpile(from_mysql, write="mysql")[0] == (
            "SELECT ((DAYOFWEEK(CAST(d AS DATE)) - 1) + 1) AS dow FROM t"
        )

    def test_duckdb_is_unchanged(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="duckdb")[0]
        assert sql == "SELECT DAYOFWEEK(d) AS dow FROM t"


class TestTryCastTargets:
    """TRY_CAST returns NULL where CAST fails, so CAST is not a substitute."""

    WITHOUT = ("postgres", "mysql", "sqlite")

    @pytest.mark.parametrize("write", WITHOUT)
    def test_a_target_without_it_raises_with_what_to_write(self, write: str) -> None:
        with pytest.raises(ASQLDialectError) as raised:
            asql.transpile("from t select try_cast(a as int) as b", write=write)
        message = str(raised.value)
        assert f"{write} has no try_cast" in message
        assert "`a::INT`" in message
        if write == "sqlite":
            # No REGEXP on stock SQLite; see tests/test_try_cast_messages.py.
            assert "`a::INT::TEXT = a ? a::INT : null`" in message
        else:
            assert "`a matches '^-?[0-9]+$' ? a::INT : null`" in message
        # asql's own message, not sqlglot's.
        assert "cannot express part of this query" not in message

    @pytest.mark.parametrize("write", WITHOUT)
    def test_in_a_filter_too(self, write: str) -> None:
        with pytest.raises(ASQLDialectError, match="has no try_cast"):
            asql.transpile("from t where try_cast(c as date) > d", write=write)

    @pytest.mark.parametrize("write", WITHOUT)
    def test_what_the_message_says_to_write_compiles(self, write: str) -> None:
        guard = "a::INT::TEXT = a" if write == "sqlite" else "a matches '^-?[0-9]+$'"
        for fix in ("a::INT", f"{guard} ? a::INT : null"):
            sql = asql.transpile(f"from t select {fix} as b", write=write)[0]
            assert "CAST(a AS" in sql
            sqlglot.parse_one(sql, read=write)

    def test_targets_that_have_it(self) -> None:
        query = "from t select try_cast(a as int) as b"
        assert asql.transpile(query, write="duckdb")[0] == (
            "SELECT TRY_CAST(a AS INT) AS b FROM t"
        )
        assert "SAFE_CAST(a AS INT64)" in asql.transpile(query, write="bigquery")[0]


class TestBigQueryExplode:
    def test_alias_is_kept(self) -> None:
        sql = asql.transpile(
            "from posts\nexplode tags as tag\nselect id, tag", write="bigquery"
        )[0]
        assert sql == "SELECT id, tag FROM posts CROSS JOIN UNNEST(tags) AS tag"

    def test_written_unnest_alias_is_kept(self) -> None:
        sql = asql.transpile(
            "from posts\ncross join unnest(tags) as tag\nselect id, tag",
            write="bigquery",
        )[0]
        assert sql == "SELECT id, tag FROM posts CROSS JOIN UNNEST(tags) AS tag"

    def test_other_targets_name_the_column_too(self) -> None:
        sql = asql.transpile("from posts\nexplode tags as tag", write="postgres")[0]
        assert sql == "SELECT * FROM posts CROSS JOIN UNNEST(tags) AS tag(tag)"


def test_explode_alias_names_the_element_on_duckdb() -> None:
    """`UNNEST(tags) AS tag` names a table on DuckDB, and selecting `tag`
    returned a struct (`{'unnest': 'a'}`); the alias carries a column list."""
    import duckdb

    con = duckdb.connect()
    con.sql("create table posts as select 1 as id, ['a', 'b'] as tags")
    sql = asql.transpile("from posts\nexplode tags as tag\nselect id, tag")[0]
    assert sorted(con.sql(sql).fetchall()) == [(1, "a"), (1, "b")]


def test_explode_alias_names_the_element_on_snowflake() -> None:
    sql = asql.transpile(
        "from posts\nexplode tags as tag\nselect id, tag", write="snowflake"
    )[0]
    assert "AS tag(seq, key, path, index, tag, this)" in sql
