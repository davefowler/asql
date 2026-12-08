"""Tests for alias reuse functionality."""

from __future__ import annotations

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLCompilationError
from asql.schema import Schema

from .fixtures import assert_valid_sql, transpile


def test_alias_reuse_duckdb() -> None:
    """Test that DuckDB emits alias reuse directly."""
    asql = """
    from order_items
      select
        unit_price * (1 - discount) as discount_price,
        discount_price * quantity as total_price,
        total_price * (1 + tax_rate) as taxed_price
    """
    sql = transpile(asql, dialect="duckdb")

    # DuckDB should emit directly without CTEs
    assert "WITH" not in sql.upper()
    assert "discount_price" in sql
    assert "total_price" in sql
    assert "taxed_price" in sql
    assert_valid_sql(sql, dialect="duckdb")


def test_alias_reuse_postgres_cte() -> None:
    """Test that PostgreSQL generates CTE chain for alias reuse."""
    asql = """
    from order_items
      select
        unit_price * (1 - discount) as discount_price,
        discount_price * quantity as total_price
    """
    sql = transpile(asql, dialect="postgres")

    # PostgreSQL should generate CTE chain
    assert "WITH" in sql.upper()
    # CTE names use _alias prefix (e.g., _alias1_0, _alias1_1)
    assert "_alias" in sql or "_step" in sql
    assert "discount_price" in sql
    assert "total_price" in sql
    assert_valid_sql(sql, dialect="postgres")


def test_alias_reuse_simple() -> None:
    """Test simple alias reuse case."""
    asql = """
    from users
      select
        first_name || ' ' || last_name as full_name,
        upper(full_name) as full_name_upper
    """
    sql = transpile(asql, dialect="postgres")

    assert "WITH" in sql.upper()
    assert "full_name" in sql
    assert "full_name_upper" in sql
    assert_valid_sql(sql, dialect="postgres")


def test_alias_reuse_three_levels() -> None:
    """Test alias reuse with three levels of dependencies."""
    asql = """
    from sales
      select
        price * quantity as revenue,
        revenue * (1 - discount) as discounted_revenue,
        discounted_revenue * tax_rate as tax_amount
    """
    sql = transpile(asql, dialect="postgres")

    assert "WITH" in sql.upper()
    assert "revenue" in sql
    assert "discounted_revenue" in sql
    assert "tax_amount" in sql
    assert_valid_sql(sql, dialect="postgres")


def test_alias_reuse_with_where() -> None:
    """Test alias reuse with WHERE clause."""
    asql = """
    from order_items
      select
        unit_price * (1 - discount) as discount_price,
        discount_price * quantity as total_price
      where total_price > 100
    """
    sql = transpile(asql, dialect="postgres")

    assert "WITH" in sql.upper()
    assert "WHERE" in sql.upper()
    assert "total_price > 100" in sql or "total_price > 100" in sql.replace(" ", "")
    assert_valid_sql(sql, dialect="postgres")


def test_alias_reuse_with_order_by() -> None:
    """Test alias reuse with ORDER BY clause."""
    asql = """
    from order_items
      select
        unit_price * (1 - discount) as discount_price,
        discount_price * quantity as total_price
      order by total_price desc
    """
    sql = transpile(asql, dialect="postgres")

    assert "WITH" in sql.upper()
    assert "ORDER BY" in sql.upper()
    assert "total_price" in sql
    assert_valid_sql(sql, dialect="postgres")


def test_alias_reuse_no_dependencies() -> None:
    """Test that queries without alias dependencies don't generate CTEs."""
    asql = """
    from users
      select
        name,
        email,
        age * 2 as double_age
    """
    sql = transpile(asql, dialect="postgres")

    # Should not generate CTEs if no dependencies
    assert "WITH" not in sql.upper() or "_step" not in sql
    assert_valid_sql(sql, dialect="postgres")


@pytest.mark.xfail(
    reason="Forward references (alias_b undefined when referenced) not detected as circular yet"
)
def test_alias_reuse_circular_dependency() -> None:
    """Test that circular dependencies are detected and raise error.

    Note: This test uses a forward reference pattern where alias_b is referenced
    before it's defined. The current implementation only detects backward references.
    A true circular dependency would need both aliases defined before the cycle.
    """
    asql = """
    from users
      select
        name as alias_a,
        alias_b as alias_a,
        alias_a as alias_b
    """

    with pytest.raises(ASQLCompilationError) as exc_info:
        transpile(asql, dialect="postgres")

    assert "circular" in str(exc_info.value).lower() or "Circular" in str(
        exc_info.value
    )


def test_alias_reuse_multiple_dependencies() -> None:
    """Test alias reuse where one expression depends on multiple earlier aliases."""
    asql = """
    from sales
      select
        price * quantity as revenue,
        discount_rate * 100 as discount_percent,
        revenue * (1 - discount_percent / 100) as final_revenue
    """
    sql = transpile(asql, dialect="postgres")

    assert "WITH" in sql.upper()
    assert "revenue" in sql
    assert "discount_percent" in sql
    assert "final_revenue" in sql
    assert_valid_sql(sql, dialect="postgres")


def test_alias_reuse_mixed_expressions() -> None:
    """Test alias reuse with mix of dependent and independent expressions."""
    asql = """
    from order_items
      select
        unit_price,
        unit_price * (1 - discount) as discount_price,
        quantity,
        discount_price * quantity as total_price
    """
    sql = transpile(asql, dialect="postgres")

    assert "WITH" in sql.upper()
    assert "unit_price" in sql
    assert "discount_price" in sql
    assert "quantity" in sql
    assert "total_price" in sql
    assert_valid_sql(sql, dialect="postgres")


def test_alias_reuse_bigquery() -> None:
    """Test alias reuse with BigQuery dialect."""
    asql = """
    from order_items
      select
        unit_price * (1 - discount) as discount_price,
        discount_price * quantity as total_price
    """
    sql = transpile(asql, dialect="bigquery")

    assert "WITH" in sql.upper()
    assert "discount_price" in sql
    assert "total_price" in sql
    assert_valid_sql(sql, dialect="bigquery")


class TestACarriedKeyIsNoAliasOfTheQuery:
    """A projection the compiler adds to carry an ordering key out of a stage
    (`staging.carried_key`) takes no part in alias reuse, whatever its name
    and wherever it stands: no projection reads it, and the names in it are
    columns of the rows read."""

    @staticmethod
    def _rows(select, target: str) -> list[tuple]:
        import duckdb

        from asql.stdlib.rewrites.alias_reuse import apply_alias_reuse

        con = duckdb.connect()
        con.sql("create table t as select 1 as x, 50 as o")
        sql = apply_alias_reuse(select, dialect=target).sql(dialect="duckdb")
        return con.sql(sql).fetchall()

    @staticmethod
    def _select(sql: str, carried: int | None):
        from asql.dialect import staging

        select = sqlglot.parse_one(sql, read="duckdb")
        if carried is not None:
            select.expressions[carried].meta[staging.CARRIED_KEY] = True
        return select

    @pytest.mark.parametrize("target", ["postgres", "bigquery", "mysql", "duckdb"])
    def test_a_later_projection_reads_the_column_not_the_carried_key(self, target):
        # `o` after it is the table's column, 50; the key is `x`, 1.
        sql = "SELECT x AS o, o + 0 AS y, y + 1 AS z FROM t"
        assert self._rows(self._select(sql, 0), target) == [(1, 50, 51)]

    def test_unmarked_it_is_an_alias_like_any_other(self):
        sql = "SELECT x AS o, o + 0 AS y, y + 1 AS z FROM t"
        assert self._rows(self._select(sql, None), "postgres") == [(1, 1, 2)]

    @pytest.mark.parametrize("target", ["postgres", "bigquery", "mysql", "duckdb"])
    def test_a_name_in_the_carried_key_is_not_an_earlier_alias(self, target):
        # Last in the list, after an alias of the name it reads.
        sql = "SELECT o AS x, x + 0 AS y, x AS k FROM t"
        assert self._rows(self._select(sql, 2), target) == [(50, 50, 1)]

    @pytest.mark.parametrize("target", ["postgres", "duckdb"])
    def test_in_an_aggregating_select(self, target):
        sql = "SELECT x AS o, SUM(o) AS s, s + 1 AS z FROM t GROUP BY x"
        assert self._rows(self._select(sql, 0), target) == [(1, 50, 51)]


@pytest.mark.parametrize(
    "query",
    ["from t select -x as x, *", "from t order by x select -x as x, * limit 3"],
)
def test_a_star_after_an_alias_is_no_reference_to_it(query: str) -> None:
    # `select -x as x, *` is `* EXCLUDE (x)` after the alias. Was a chain
    # whose first step held `x` alone, so the `*` had none of `t`'s other
    # columns (and the `order by x` read the alias).
    import duckdb

    import asql as asql_module

    sql = asql_module.transpile(query, write="duckdb")[0]
    con = duckdb.connect()
    con.sql("create table t as select * from (values (1, 'a'), (2, 'b')) v(x, y)")
    result = con.sql(sql)
    assert result.columns == ["x", "y"]
    assert result.fetchall() == [(-1, "a"), (-2, "b")]


@pytest.mark.parametrize("target", ["duckdb", "snowflake"])
@pytest.mark.parametrize(
    ("sql", "z"),
    [
        # After the star, and before it: where the list stands says nothing.
        ("SELECT * EXCLUDE (a, c), a + 1 AS c, c AS z FROM t", 2),
        ("SELECT a + 1 AS c, c AS z, * EXCLUDE (a, c) FROM t", 2),
    ],
)
def test_a_name_a_star_leaves_out_is_a_column_of_the_source(
    sql: str, z: int, target: str
) -> None:
    # PR 52 x PR 54. `* EXCLUDE (c)` is no reference to an alias `c` (the
    # test above), and it says the source has a column `c`: an alias of
    # that name shadows it, so `c AS z` after it reads the alias on every
    # target. Left as one SELECT, DuckDB reads the table's `c` there.
    import duckdb

    import asql as asql_module

    (compiled,) = asql_module.transpile(sql, write=target)
    runnable = sqlglot.transpile(compiled, read=target, write="duckdb")[0]
    con = duckdb.connect()
    con.sql("create table t as select 1 as a, 5 as b, 10 as c")
    result = con.sql(runnable)
    row = dict(zip(result.columns, result.fetchone(), strict=True))
    assert row["z"] == z, compiled


def test_alias_chain_keeps_one_star_and_no_duplicate_outputs() -> None:
    """The CTE chain for non-DuckDB dialects projected the user's `*` next to
    its own (`SELECT *, *`) and re-selected every alias after a `*` that
    already carried it."""
    sql = asql.transpile(
        "from users select *, upper(name) as n, n || 'x' as nx", write="postgres"
    )[0]
    assert "*, *" not in sql
    con = duckdb.connect()
    con.sql("create table users as select 1 as id, 'a' as name, 'e' as email")
    rel = con.sql(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
    assert rel.columns == ["id", "name", "email", "n", "nx"]
    assert rel.fetchall() == [(1, "a", "e", "A", "Ax")]


def test_alias_chain_keeps_the_star_override_on_the_base() -> None:
    """`select *, upper(name) as name` excludes the source `name`; the chain's
    base must carry that exclusion or the CTE has two `name` columns."""
    sql = asql.transpile(
        "from users select *, upper(name) as name, name || '!' as shout",
        write="postgres",
        schema=_users_schema(),
    )[0]
    con = duckdb.connect()
    con.sql("create table users as select 1 as id, 'a' as name, 'e' as email")
    rel = con.sql(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
    assert rel.columns == ["id", "email", "name", "shout"]
    assert rel.fetchall() == [(1, "e", "A", "A!")]


def test_except_then_alias_chain_expands_on_postgres() -> None:
    """With a schema, nothing `EXCEPT`-shaped may survive to PostgreSQL."""
    sql = asql.transpile(
        "from users select *, upper(name) as n, n || 'x' as nx except email",
        write="postgres",
        schema=_users_schema(),
    )[0]
    assert "EXCEPT" not in sql.upper()
    con = duckdb.connect()
    con.sql("create table users as select 1 as id, 'a' as name, 'e' as email")
    rel = con.sql(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
    assert rel.columns == ["id", "name", "n", "nx"]


def _users_schema() -> Schema:
    return Schema.from_dict(
        {
            "tables": {
                "users": {
                    "columns": {"id": "INT", "name": "VARCHAR", "email": "VARCHAR"}
                }
            }
        }
    )
