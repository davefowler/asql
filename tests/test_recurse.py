"""Tests for recursive query syntax."""

from __future__ import annotations

import duckdb
import pytest

import asql
from asql.errors import ASQLCompilationError, ASQLError

from .fixtures import transpile


class TestRecurseCompilation:
    """Test that recurse() compiles to valid SQL."""

    def test_basic_recurse(self) -> None:
        """Test basic recurse transformation to CTE."""
        asql = """
        from employees
          where id = 1
          recurse(manager_id)
        """
        result = transpile(asql)

        # Should generate WITH RECURSIVE
        assert "WITH RECURSIVE" in result
        assert "_recurse_employees" in result
        assert "_level" in result
        assert "UNION ALL" in result
        assert "manager_id" in result

    def test_recurse_with_max_depth(self) -> None:
        """Test recurse with explicit max depth."""
        asql = """
        from employees
          where id = 1
          recurse(manager_id, 5)
        """
        result = transpile(asql)

        assert "WITH RECURSIVE" in result
        assert "_level < 5" in result

    def test_recurse_default_max_depth(self) -> None:
        """Test that recurse without max_depth defaults to 100."""
        asql = """
        from employees
          where id = 1
          recurse(manager_id)
        """
        result = transpile(asql)

        # Default max depth should be 100
        assert "_level < 100" in result

    def test_recurse_with_different_fk(self) -> None:
        """Test recurse with different FK column name."""
        asql = """
        from categories
          where slug = 'electronics'
          recurse(parent_id)
        """
        result = transpile(asql)

        assert "WITH RECURSIVE" in result
        assert "_recurse_categories" in result
        assert "parent_id" in result

    def test_recurse_with_continuation(self) -> None:
        """Test recurse with clauses after it."""
        asql = """
        from employees
          where id = 1
          recurse(manager_id, 3)
          order by _level
          limit 10
        """
        result = transpile(asql)

        assert "WITH RECURSIVE" in result
        # Case-insensitive check for ORDER BY and LIMIT
        assert "order by" in result.lower()
        assert "limit" in result.lower()

    def test_compile_recurse_postgres(self) -> None:
        """Test compiling recursive query for PostgreSQL."""
        asql = """
        from employees
          where id = 1
          recurse(manager_id, 5)
        """
        sql = transpile(asql, dialect="postgres")

        assert "WITH RECURSIVE" in sql
        assert "UNION ALL" in sql

    def test_compile_recurse_bigquery(self) -> None:
        """Test compiling recursive query for BigQuery."""
        asql = """
        from categories
          where id = 100
          recurse(parent_id, 10)
        """
        sql = transpile(asql, dialect="bigquery")

        # BigQuery also supports WITH RECURSIVE
        assert "WITH RECURSIVE" in sql

    def test_compile_recurse_with_select(self) -> None:
        """Test recursive query with explicit select."""
        asql = """
        from employees
          where id = 1
          recurse(manager_id)
          select id, name, _level
        """
        sql = transpile(asql, dialect="duckdb")

        # The outer select should include the specified columns
        assert "WITH RECURSIVE" in sql


class TestRecurseSemantics:
    """Test the semantic correctness of generated recursive CTEs."""

    def test_anchor_condition_preserved(self) -> None:
        """Test that the anchor condition is preserved in the CTE."""
        asql = """
        from employees
          where department = 'Engineering' and active = true
          recurse(manager_id)
        """
        result = transpile(asql)

        # The anchor condition should be in the base case
        assert "department" in result
        assert "active" in result

    def test_fk_to_id_join(self) -> None:
        """Test that the recursive join is FK -> id."""
        asql = """
        from employees
          where id = 1
          recurse(manager_id)
        """
        result = transpile(asql)

        # Should join FK column to id
        assert "manager_id" in result
        # The join should reference the CTE's id column
        assert "_recurse_employees.id" in result

    def test_level_column_increments(self) -> None:
        """Test that _level column increments in recursive part."""
        asql = """
        from employees
          where id = 1
          recurse(manager_id)
        """
        result = transpile(asql)

        # Base case starts at 1
        assert "1 AS _level" in result
        # Recursive case increments
        assert "_level + 1" in result


class TestRecurseEdgeCases:
    """Test edge cases and error handling."""

    def test_no_where_clause(self) -> None:
        """Test recurse without a WHERE clause (all rows as roots)."""
        asql = """
        from employees
          recurse(manager_id)
        """
        result = transpile(asql)

        # Should still work, using 1=1 as anchor
        assert "WITH RECURSIVE" in result

    def test_multiple_roots(self) -> None:
        """Test that multiple anchor rows work correctly."""
        asql = """
        from employees
          where department = 'Engineering'
          recurse(manager_id, 3)
        """
        result = transpile(asql)

        # Should work - creates a forest of trees
        assert "WITH RECURSIVE" in result
        assert "department" in result

    def test_recurse_with_equality_operator(self) -> None:
        """Test that recurse works with other ASQL features."""
        asql = """
        from employees
          where id == 1
          recurse(manager_id)
        """
        # The == should be transformed to = by the dialect/compiler
        result = transpile(asql)

        assert "WITH RECURSIVE" in result
        # == should be converted to =
        assert "id = 1" in result


@pytest.mark.parametrize("depth", ["2.5", "1e3", "'3'", "depth", ""])
def test_a_depth_that_is_not_a_whole_number_is_a_coded_error(depth):
    with pytest.raises(ASQLError) as raised:
        asql.compile(f"from employees where id = 1 recurse(manager_id, {depth})")
    assert raised.value.code == "ERR-MISSING-NUMBER"
    assert "recurse(manager_id," in str(raised.value)


def test_a_whole_depth_still_compiles():
    assert "_level < 5" in transpile(
        "from employees where id = 1 recurse(manager_id, 5)"
    )


def compile_(query: str, write: str = "duckdb", **settings: object) -> str:
    return asql.transpile(query, write=write, **settings)[0]


def rows(query: str, setup: str, **settings: object) -> list[tuple]:
    con = duckdb.connect()
    con.execute(setup)
    return con.execute(compile_(query, **settings)).fetchall()


EMPLOYEES = """
create schema hr;
create table employees (id int, manager_id int, name text, dept_id int);
insert into employees values
  (1, null, 'ann', 1), (2, 1, 'bo', 1), (3, 2, 'cy', 2), (4, 1, 'di', 2),
  (5, null, 'ed', 2);
create table hr.employees as select * from employees;
create table depts (dept_id int, dept text);
insert into depts values (1, 'eng'), (2, 'ops');
"""


class TestRecurseKeepsTheQuerySoFar:
    """L6: `recurse` walks the table the pipeline reads, starting from the
    rows its `where` keeps. It was rebuilt from the bare table name and the
    first WHERE found, which lost the schema, the alias and earlier stages."""

    def test_schema_and_alias(self):
        query = "from hr.employees as e where e.id = 1 recurse(manager_id) select id, _level order by id"
        assert "hr.employees" in compile_(query)
        assert rows(query, EMPLOYEES) == [(1, 1), (2, 2), (3, 3), (4, 2)]

    def test_table_qualified_filter_without_an_alias(self):
        query = "from employees where employees.id = 2 recurse(manager_id) select id order by id"
        assert rows(query, EMPLOYEES) == [(2,), (3,)]

    def test_an_earlier_stage_is_kept(self):
        query = (
            "from employees extend upper(name) as shout where id = 2 "
            "recurse(manager_id) select id, shout order by id"
        )
        assert rows(query, EMPLOYEES) == [(2, "BO"), (3, "CY")]

    def test_a_stashed_stage_is_kept(self):
        query = (
            "from employees where dept_id = 1 or id = 3 stash as some\n"
            "from some where id = 1 recurse(manager_id) select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(1,), (2,), (3,)]

    def test_the_whole_table_without_a_where(self):
        query = "from employees recurse(manager_id, 1) select id order by id"
        assert rows(query, EMPLOYEES) == [(1,), (2,), (3,), (4,), (5,)]

    def test_max_depth(self):
        query = (
            "from employees where id = 1 recurse(manager_id, 2) select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(1,), (2,), (4,)]

    def test_the_filter_of_a_subquery_is_not_the_starting_point(self):
        query = (
            "from employees where id in (from depts where dept = 'eng' select dept_id) "
            "recurse(manager_id) select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(1,), (2,), (3,), (4,)]

    def test_steps_after_it_read_its_rows(self):
        query = (
            "from employees where id = 1 recurse(manager_id)\n"
            "& depts on _recurse_employees.dept_id = depts.dept_id\n"
            "where dept = 'ops' select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(3,), (4,)]

    def test_two_recursions_get_two_names(self):
        query = (
            "from employees where id = 2 recurse(manager_id) select id stash as below\n"
            "from employees where id = 1 recurse(manager_id, 2)\n"
            "where id not in (from below select id) select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(1,), (4,)]

    def test_in_a_set_operation(self):
        query = (
            "from employees where id = 2 recurse(manager_id) select id\n"
            "union all\n"
            "from employees where id = 5 select id"
        )
        assert sorted(rows(query, EMPLOYEES)) == [(2,), (3,), (5,)]

    @pytest.mark.parametrize(
        ("query", "says"),
        [
            (
                "from employees & depts on employees.dept_id = depts.dept_id "
                "where dept = 'eng' recurse(manager_id)",
                "join after",
            ),
            (
                "from employees where id = 1 select id, manager_id recurse(manager_id)",
                "select",
            ),
            ("from employees where id = 1 order by id recurse(manager_id)", "order by"),
            ("from employees where id = 1 distinct recurse(manager_id)", "distinct"),
            (
                "from employees per dept_id first by id recurse(manager_id)",
                "per",
            ),
            (
                "from (from employees where dept_id = 1) as e where id = 1 recurse(manager_id)",
                "stash as",
            ),
        ],
    )
    def test_a_shape_it_cannot_keep_raises(self, query, says):
        with pytest.raises(ASQLCompilationError, match=says):
            compile_(query)

    @pytest.mark.parametrize(
        "query",
        [
            "from employees where id = 1 recurse(manager_id) where _level > 1 select id where id > 3",
            "from employees where id = 1 recurse(manager_id) extend _level * 2 as twice",
            "from employees where dept_id = 1 stash as some\nfrom some where id = 1 recurse(manager_id)",
            "from employees where id = 1 recurse(manager_id) stash as tree\nfrom tree where id > 1",
            "from employees where id = 2 recurse(manager_id) select id\nunion all\nfrom employees select id",
        ],
    )
    def test_the_with_stays_recursive(self, query):
        # Postgres and MySQL reject a self-referencing CTE without the keyword.
        assert compile_(query, write="postgres").startswith("WITH RECURSIVE ")
        rows(query, EMPLOYEES)
