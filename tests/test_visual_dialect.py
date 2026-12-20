"""
Tests for the VisualASQL dialect.

Tests bidirectional JSON <-> SQL conversion with column tracking.
"""

from __future__ import annotations

import json

import pytest
import sqlglot

from asql.errors import ASQLCompilationError


class TestJSONToSQL:
    """Test JSON input -> SQL output."""

    @staticmethod
    def _sql(*transforms: dict[str, object]) -> str:
        pipelines = [{"from": {"table": "users"}, "transforms": list(transforms)}]
        return sqlglot.transpile(
            json.dumps(pipelines), read="visual_asql", write="postgres"
        )[0]

    def test_simple_from(self):
        assert self._sql() == "SELECT * FROM users"

    def test_where_condition(self):
        sql = self._sql({"type": "where", "condition": "status = 'active'"})
        assert sql == "SELECT * FROM users WHERE status = 'active'"

    def test_limit_and_offset(self):
        # A number is as good as its text.
        sql = self._sql(
            {"type": "limit", "count": 10}, {"type": "offset", "count": "20"}
        )
        assert sql == "SELECT * FROM users LIMIT 10 OFFSET 20"

    def test_order_by(self):
        sql = self._sql(
            {
                "type": "order_by",
                "expressions": [{"expression": "name", "direction": "desc"}, "id"],
            }
        )
        assert (
            sql == "SELECT * FROM users ORDER BY name DESC NULLS LAST, id NULLS FIRST"
        )

    def test_join(self):
        sql = self._sql(
            {
                "type": "join",
                "join_type": "left",
                "table": "orders",
                "on": "users.id = orders.user_id",
            }
        )
        assert "LEFT JOIN orders ON users.id = orders.user_id" in sql

    def test_group_by(self):
        sql = self._sql(
            {
                "type": "group_by",
                "dimensions": ["region"],
                "aggregates": [{"expression": "sum(amount)", "name": "total"}],
            }
        )
        assert sql == "SELECT region, SUM(amount) AS total FROM users GROUP BY region"

    def test_what_was_written_is_read_back(self):
        query = "from users where status = 'active' order by -name limit 10"
        (written,) = sqlglot.transpile(query, read="asql", write="visual_asql")
        assert sqlglot.transpile(
            written, read="visual_asql", write="postgres"
        ) == sqlglot.transpile(query, read="asql", write="postgres")


def get_first_pipeline(json_out: str):
    """Helper to get the first pipeline from array format."""
    result = json.loads(json_out)
    if isinstance(result, list):
        return result[0] if result else {}
    return result


class TestSQLToJSON:
    """Test SQL input -> JSON output."""

    def test_simple_select(self):
        """Test simple SELECT * FROM."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users", read="postgres", write="visual_asql"
        )[0]
        result = get_first_pipeline(json_out)

        assert result["from"]["table"] == "users"
        assert isinstance(result["transforms"], list)

    def test_where_extracted(self):
        """Test WHERE clause is extracted."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users WHERE id = 1", read="postgres", write="visual_asql"
        )[0]
        result = get_first_pipeline(json_out)

        where_transforms = [t for t in result["transforms"] if t["type"] == "where"]
        assert len(where_transforms) == 1
        assert where_transforms[0]["condition"] == "id = 1"

    def test_limit_extracted(self):
        """Test LIMIT clause is extracted."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users LIMIT 10", read="postgres", write="visual_asql"
        )[0]
        result = get_first_pipeline(json_out)

        limit_transforms = [t for t in result["transforms"] if t["type"] == "limit"]
        assert len(limit_transforms) == 1
        assert limit_transforms[0]["count"] == "10"

    def test_offset_extracted(self):
        """Test OFFSET clause is extracted."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users LIMIT 10 OFFSET 20",
            read="postgres",
            write="visual_asql",
        )[0]
        result = get_first_pipeline(json_out)

        offset_transforms = [t for t in result["transforms"] if t["type"] == "offset"]
        assert len(offset_transforms) == 1
        assert offset_transforms[0]["count"] == "20"

    def test_order_by_extracted(self):
        """Test ORDER BY clause is extracted."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users ORDER BY name DESC",
            read="postgres",
            write="visual_asql",
        )[0]
        result = get_first_pipeline(json_out)

        order_transforms = [t for t in result["transforms"] if t["type"] == "order_by"]
        assert len(order_transforms) == 1
        assert order_transforms[0]["expressions"][0]["expression"] == "name"
        assert order_transforms[0]["expressions"][0]["direction"] == "desc"

    def test_join_extracted(self):
        """Test JOIN is extracted."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users LEFT JOIN orders ON users.id = orders.user_id",
            read="postgres",
            write="visual_asql",
        )[0]
        result = get_first_pipeline(json_out)

        join_transforms = [t for t in result["transforms"] if t["type"] == "join"]
        assert len(join_transforms) == 1
        assert join_transforms[0]["join_type"] == "left"
        assert join_transforms[0]["table"] == "orders"

    def test_group_by_extracted(self):
        """Test GROUP BY is extracted."""
        json_out = sqlglot.transpile(
            "SELECT region, SUM(amount) as total FROM orders GROUP BY region",
            read="postgres",
            write="visual_asql",
        )[0]
        result = get_first_pipeline(json_out)

        group_transforms = [t for t in result["transforms"] if t["type"] == "group_by"]
        assert len(group_transforms) == 1
        assert "region" in group_transforms[0]["dimensions"]


class TestConditions:
    """A condition is carried as ASQL text, and means what the SQL did."""

    @pytest.mark.parametrize(
        "condition",
        [
            "name = 'test'",
            "age > 18",
            "a = 1 AND b = 2",
            "a = 1 OR b = 2",
            "email IS NULL",
            "NOT email IS NULL",
            "age BETWEEN 18 AND 65",
            "status IN ('a', 'b')",
            "(a = 1 OR b = 2) AND c = 3",
            "NOT (a = 1 AND (b = 2 OR c = 3))",
            "name LIKE 'A%'",
            "UPPER(name) = 'X'",
        ],
    )
    def test_condition_keeps_its_meaning(self, condition: str) -> None:
        sql = f"SELECT * FROM users WHERE {condition}"
        (written,) = sqlglot.transpile(sql, read="postgres", write="visual_asql")
        (where,) = get_first_pipeline(written)["transforms"]
        assert where["type"] == "where" and isinstance(where["condition"], str)
        (back,) = sqlglot.transpile(written, read="visual_asql", write="postgres")
        assert back == sqlglot.transpile(sql, read="postgres", write="postgres")[0]


class TestErrorCases:
    """Test error handling."""

    def test_invalid_json_structure(self):
        """Test error on invalid JSON structure."""
        # Valid JSON but wrong structure - causes parse error due to missing table
        json_input = '{"invalid": "structure"}'
        # This raises an error when json_to_asql produces invalid ASQL
        with pytest.raises((ValueError, Exception)):
            sqlglot.transpile(json_input, read="visual_asql", write="postgres")

    def test_empty_transforms_array(self):
        """Test empty transforms array."""
        json_input = json.dumps([{"from": {"table": "users"}, "transforms": []}])
        sql = sqlglot.transpile(json_input, read="visual_asql", write="postgres")[0]
        assert "FROM" in sql.upper()
        assert "users" in sql.lower()

    def test_missing_from_table(self):
        """Test missing from table raises error."""
        json_input = json.dumps([{"from": {}, "transforms": []}])
        # Missing table name causes parse error
        with pytest.raises((ValueError, Exception)):
            sqlglot.transpile(json_input, read="visual_asql", write="postgres")

    def test_malformed_transform(self):
        """An unknown transform is an error: skipping it would compile a
        different query than the JSON describes."""
        json_input = json.dumps(
            [
                {
                    "from": {"table": "users"},
                    "transforms": [{"type": "nonexistent_transform"}],
                }
            ]
        )
        with pytest.raises(ASQLCompilationError, match="nonexistent_transform"):
            sqlglot.transpile(json_input, read="visual_asql", write="postgres")


class TestHavingClause:
    """Test HAVING clause extraction."""

    def test_having_extracted(self):
        """Test HAVING clause is extracted."""
        json_out = sqlglot.transpile(
            "SELECT region, SUM(amount) as total FROM orders GROUP BY region HAVING SUM(amount) > 1000",
            read="postgres",
            write="visual_asql",
        )[0]
        result = get_first_pipeline(json_out)

        having_transforms = [t for t in result["transforms"] if t["type"] == "having"]
        assert len(having_transforms) == 1
        assert having_transforms[0]["condition"] is not None


class TestMultipleJoins:
    """Test multiple JOIN handling."""

    def test_multiple_joins_accumulated(self):
        """Test multiple JOINs accumulate columns."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users JOIN orders ON users.id = orders.user_id JOIN products ON orders.product_id = products.id",
            read="postgres",
            write="visual_asql",
        )[0]
        result = get_first_pipeline(json_out)

        join_transforms = [t for t in result["transforms"] if t["type"] == "join"]
        assert len(join_transforms) == 2
        assert join_transforms[0]["table"] == "orders"
        assert join_transforms[1]["table"] == "products"

    def test_mixed_join_types(self):
        """Test mixed join types are preserved."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users LEFT JOIN orders ON users.id = orders.user_id INNER JOIN products ON orders.product_id = products.id",
            read="postgres",
            write="visual_asql",
        )[0]
        result = get_first_pipeline(json_out)

        join_transforms = [t for t in result["transforms"] if t["type"] == "join"]
        assert join_transforms[0]["join_type"] == "left"
        assert join_transforms[1]["join_type"] == "inner"


class TestASQLSpecificFeatures:
    """Test ASQL-specific features through visual_asql."""

    def test_asql_pipe_syntax(self):
        """Test ASQL pipe syntax is preserved through JSON."""
        # ASQL -> JSON
        json_out = sqlglot.transpile(
            "from users where status == 'active' limit 10",
            read="asql",
            write="visual_asql",
        )[0]
        result = get_first_pipeline(json_out)

        assert result["from"]["table"] == "users"

        where_transforms = [t for t in result["transforms"] if t["type"] == "where"]
        assert len(where_transforms) == 1

        limit_transforms = [t for t in result["transforms"] if t["type"] == "limit"]
        assert len(limit_transforms) == 1

    def test_json_to_asql_to_sql(self):
        """Test JSON -> ASQL -> SQL chain."""
        json_input = json.dumps(
            [
                {
                    "from": {"table": "users"},
                    "transforms": [{"type": "where", "condition": "status = 'active'"}],
                }
            ]
        )
        asql_out = sqlglot.transpile(json_input, read="visual_asql", write="asql")[0]
        assert asql_out.split() == ["from", "users", "where", "status", "=", "'active'"]
        sql_out = sqlglot.transpile(asql_out, read="asql", write="postgres")[0]
        assert sql_out == "SELECT * FROM users WHERE status = 'active'"


class TestArrayFormat:
    """Tests for array format output (CTEs, set operations)."""

    def test_output_is_always_array(self):
        """Test that generator always outputs array format."""
        json_out = sqlglot.transpile(
            "SELECT * FROM users", read="postgres", write="visual_asql"
        )[0]
        result = json.loads(json_out)

        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["name"] is None  # Final output pipeline

    def test_union_generates_array(self):
        """Test UNION produces array of pipelines."""
        json_out = sqlglot.transpile(
            "SELECT id FROM users UNION SELECT id FROM admins",
            read="postgres",
            write="visual_asql",
        )[0]
        result = json.loads(json_out)

        assert isinstance(result, list)
        assert len(result) == 2
        # First pipeline should have set_operation
        assert result[0].get("set_operation", {}).get("type") == "union"
        # Check tables
        assert result[0]["from"]["table"] == "users"
        assert result[1]["from"]["table"] == "admins"

    def test_union_all_generates_array(self):
        """Test UNION ALL produces correct set_operation flags."""
        json_out = sqlglot.transpile(
            "SELECT id FROM users UNION ALL SELECT id FROM admins",
            read="postgres",
            write="visual_asql",
        )[0]
        result = json.loads(json_out)

        assert result[0]["set_operation"]["type"] == "union"
        assert result[0]["set_operation"]["all"] is True

    def test_intersect_generates_array(self):
        """Test INTERSECT produces array of pipelines."""
        json_out = sqlglot.transpile(
            "SELECT id FROM users INTERSECT SELECT id FROM active_users",
            read="postgres",
            write="visual_asql",
        )[0]
        result = json.loads(json_out)

        assert len(result) == 2
        assert result[0]["set_operation"]["type"] == "intersect"

    def test_except_generates_array(self):
        """Test EXCEPT produces array of pipelines."""
        json_out = sqlglot.transpile(
            "SELECT id FROM users EXCEPT SELECT id FROM banned",
            read="postgres",
            write="visual_asql",
        )[0]
        result = json.loads(json_out)

        assert len(result) == 2
        assert result[0]["set_operation"]["type"] == "except"

    def test_cte_generates_named_pipelines(self):
        """Test CTEs generate named pipelines."""
        json_out = sqlglot.transpile(
            "WITH active AS (SELECT * FROM users WHERE status = 'active') SELECT * FROM active",
            read="postgres",
            write="visual_asql",
        )[0]
        result = json.loads(json_out)

        assert isinstance(result, list)
        assert len(result) == 2

        # First is the CTE
        assert result[0]["name"] == "active"
        assert result[0]["from"]["table"] == "users"

        # Second is the main query
        assert result[1]["name"] is None
        assert result[1]["from"]["table"] == "active"

    def test_multiple_ctes(self):
        """Test multiple CTEs generate multiple named pipelines."""
        json_out = sqlglot.transpile(
            """
            WITH
                active AS (SELECT * FROM users WHERE status = 'active'),
                orders_2024 AS (SELECT * FROM orders WHERE year = 2024)
            SELECT * FROM active JOIN orders_2024 ON active.id = orders_2024.user_id
            """,
            read="postgres",
            write="visual_asql",
        )[0]
        result = json.loads(json_out)

        assert len(result) == 3
        assert result[0]["name"] == "active"
        assert result[1]["name"] == "orders_2024"
        assert result[2]["name"] is None  # Main query


class TestTranspileToVisualKeepsTheWrittenForm:
    """`asql.transpile(q, write=VisualASQL)` is `sqlglot.transpile(q,
    read=ASQL, write=VisualASQL)`: the JSON holds the query as written. The
    compile-stage passes prepare SQL for a target; there is none here."""

    QUERIES = (
        "from orders spine by month(created_at) (sum(amount) as revenue)",
        "from orders group by region (sum(amount) as revenue) "
        "select region, revenue, revenue * 2 as doubled",
        "from orders per customer_id first by -created_at limit 3",
    )

    @pytest.mark.parametrize("query", QUERIES)
    def test_same_json_as_sqlglot(self, query):
        import asql
        from asql import ASQL, VisualASQL

        through_asql = asql.transpile(query, write=VisualASQL)
        assert through_asql == sqlglot.transpile(query, read=ASQL, write=VisualASQL)
        assert through_asql == asql.transpile(query, write="visual_asql")

    def test_a_plugin_rewrite_is_not_applied(self):
        from sqlglot import exp

        import asql
        from asql import ASQL, VisualASQL

        plugin = asql.Plugin("limits")

        @plugin.rewrite()
        def default_limit(ast, ctx):
            if isinstance(ast, exp.Select) and not ast.args.get("limit"):
                return ast.limit(1000)

        query = "from orders spine by month(created_at) (sum(amount) as revenue)"
        dialect = ASQL.with_plugins([plugin])
        visual = VisualASQL.with_plugins([plugin])
        assert "LIMIT 1000" in asql.transpile(query, plugins=[plugin])[0]
        (written,) = asql.transpile(query, plugins=[plugin], write=visual)
        assert written == sqlglot.transpile(query, read=dialect, write=visual)[0]
        (stage,) = json.loads(written)
        assert [step["type"] for step in stage["transforms"]] == ["spine"]

    def test_asql_text_too(self):
        import asql

        query = "from orders spine by month(created_at) (sum(amount) as revenue)"
        (text,) = asql.transpile(query, write="asql")
        assert "spine by month(created_at)" in text and "GENERATE_SERIES" not in text
