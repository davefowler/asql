"""
Tests for asql/json_schema.py

Tests for json_to_asql and related functions.
For AST to JSON conversion, see tests/test_visual_dialect.py which tests
the visual_asql dialect.
"""

import json

import pytest
import sqlglot

from asql.errors import ASQLCompilationError
from asql.json_schema import json_to_asql, validate_pipelines


def _asql(*transforms: dict[str, object]) -> str:
    """The step lines of `from users` with `transforms`, a space apart."""
    text = json_to_asql([{"from": {"table": "users"}, "transforms": list(transforms)}])
    assert text.startswith("from users")
    return " ".join(text[len("from users") :].split())


class TestJsonToAsql:
    """A transform is the fields of its step, each expression ASQL text."""

    def test_simple_from_clause(self):
        assert _asql() == ""

    @pytest.mark.parametrize(
        ("transform", "written"),
        [
            (
                {"type": "where", "condition": "status = 'active'"},
                "where status = 'active'",
            ),
            ({"type": "having", "condition": "total > 10"}, "having total > 10"),
            ({"type": "qualify", "condition": "rn = 1"}, "qualify rn = 1"),
            (
                {
                    "type": "join",
                    "join_type": "inner",
                    "table": "orders",
                    "on": "a = b",
                },
                "& orders on a = b",
            ),
            (
                {"type": "join", "join_type": "left", "table": "orders AS o"},
                "&? orders AS o",
            ),
            ({"type": "join", "join_type": "right", "table": "orders"}, "?& orders"),
            ({"type": "join", "join_type": "full", "table": "orders"}, "?&? orders"),
            (
                {"type": "join", "join_type": "cross", "table": "products", "on": None},
                "cross join products",
            ),
            (
                {
                    "type": "select",
                    "columns": ["id", {"expression": "upper(name)", "name": "n"}],
                },
                "select id, upper(name) AS n",
            ),
            (
                {"type": "select", "columns": ["id"], "distinct": True},
                "select distinct id",
            ),
            ({"type": "except", "columns": ["password"]}, "except password"),
            (
                {
                    "type": "group_by",
                    "dimensions": ["country", {"expression": "month(d)", "name": "m"}],
                },
                "group by country, month(d) AS m",
            ),
            (
                {
                    "type": "group_by",
                    "dimensions": ["country"],
                    "aggregates": [
                        {"expression": "count(*)", "name": "total"},
                        "sum(x)",
                    ],
                },
                "group by country ( count(*) AS total, sum(x) )",
            ),
            (
                {
                    "type": "order_by",
                    "expressions": [
                        {"expression": "created_at", "direction": "desc"},
                        "name",
                        {"expression": "x", "nulls": "first"},
                    ],
                },
                "order by -created_at, name, x nulls first",
            ),
            ({"type": "limit", "count": 10}, "limit 10"),
            ({"type": "limit", "count": "10", "percent": True}, "limit 10 percent"),
            ({"type": "offset", "count": 5}, "offset 5"),
            ({"type": "distinct"}, "distinct"),
            ({"type": "sample", "size": "10"}, "sample 10"),
            ({"type": "sample", "size": "10", "percent": True}, "sample 10%"),
            (
                {"type": "extend", "columns": [{"expression": "a + b", "name": "c"}]},
                "extend a + b AS c",
            ),
            (
                {"type": "rename", "columns": [{"column": "a", "name": "b"}]},
                "rename a as b",
            ),
            (
                {
                    "type": "replace",
                    "columns": [{"column": "a", "expression": "a + 1"}],
                },
                "replace a with a + 1",
            ),
            (
                {"type": "explode", "array": "tags", "name": "tag"},
                "explode tags as tag",
            ),
            (
                {"type": "raw", "asql": "per customer_id first by -created_at"},
                "per customer_id first by -created_at",
            ),
            (
                {"type": "where", "condition": {"type": "raw", "asql": "a > 1"}},
                "where a > 1",
            ),
        ],
    )
    def test_a_transform_is_its_step(self, transform, written):
        assert _asql(transform) == written

    def test_every_written_transform_compiles(self):
        text = json_to_asql(
            [
                {
                    "from": {"table": "users"},
                    "transforms": [
                        {"type": "where", "condition": "status = 'active'"},
                        {"type": "select", "columns": ["id", "name"]},
                        {"type": "order_by", "expressions": ["name"]},
                        {"type": "limit", "count": 10},
                    ],
                }
            ]
        )
        assert sqlglot.transpile(text, read="asql", write="duckdb") == [
            "SELECT id, name FROM users WHERE status = 'active' "
            "ORDER BY name NULLS FIRST LIMIT 10"
        ]

    def test_a_step_after_a_star_is_set_off(self):
        replace = {"type": "replace", "columns": [{"column": "a", "expression": "1"}]}
        assert _asql({"type": "select", "columns": ["*"]}, replace) == (
            "select * | replace a with 1"
        )

    @pytest.mark.parametrize(
        "transform",
        [
            {"type": "select", "columns": []},
            {"type": "order_by", "expressions": []},
            {"type": "where", "condition": None},
        ],
    )
    def test_a_step_with_nothing_to_write_is_refused(self, transform):
        with pytest.raises(ASQLCompilationError):
            _asql(transform)

    def test_one_pipeline_that_is_not_in_a_list_is_refused(self):
        with pytest.raises(ASQLCompilationError, match="a list of pipelines"):
            json_to_asql({"from": {"table": "users"}, "transforms": []})


class TestRoundTrip:
    """Tests for round-trip conversion: ASQL -> JSON (via visual_asql) -> ASQL."""

    def test_simple_query_roundtrip(self):
        """Test simple query round-trip."""
        original_asql = "from users"

        # ASQL -> JSON using visual_asql dialect
        json_str = sqlglot.transpile(original_asql, read="asql", write="visual_asql")[0]
        json_rep = json.loads(json_str)

        # JSON -> ASQL
        result_asql = json_to_asql(json_rep)

        assert "from users" in result_asql

    def test_where_roundtrip(self):
        """Test WHERE clause round-trip."""
        original_asql = 'from users where status == "active"'

        json_str = sqlglot.transpile(original_asql, read="asql", write="visual_asql")[0]
        json_rep = json.loads(json_str)
        result_asql = json_to_asql(json_rep)

        assert "from users" in result_asql
        assert "where" in result_asql
        assert "status" in result_asql

    def test_limit_roundtrip(self):
        """Test LIMIT round-trip."""
        original_asql = "from users limit 50"

        json_str = sqlglot.transpile(original_asql, read="asql", write="visual_asql")[0]
        json_rep = json.loads(json_str)
        result_asql = json_to_asql(json_rep)

        assert "limit 50" in result_asql

    def test_order_by_roundtrip(self):
        """Test ORDER BY round-trip."""
        original_asql = "from users order by -created_at"

        json_str = sqlglot.transpile(original_asql, read="asql", write="visual_asql")[0]
        json_rep = json.loads(json_str)
        result_asql = json_to_asql(json_rep)

        assert "order by" in result_asql
        assert "-created_at" in result_asql


class TestEdgeCases:
    """Tests for edge cases and error handling."""


class TestArrayFormat:
    """Tests for the new array format (multiple pipelines, CTEs, set operations)."""

    def test_single_pipeline_array(self):
        """Test single pipeline in array format."""
        query_json = [
            {
                "name": None,
                "from": {"table": "users"},
                "transforms": [{"type": "limit", "count": 10}],
            }
        ]
        result = json_to_asql(query_json)

        assert "from users" in result
        assert "limit 10" in result

    def test_multiple_unnamed_pipelines(self):
        """Test multiple unnamed pipelines (multiple queries)."""
        query_json = [
            {
                "name": None,
                "from": {"table": "users"},
                "transforms": [{"type": "limit", "count": 10}],
            },
            {
                "name": None,
                "from": {"table": "orders"},
                "transforms": [{"type": "limit", "count": 20}],
            },
        ]
        result = json_to_asql(query_json)

        assert "from users" in result
        assert "limit 10" in result
        assert "from orders" in result
        assert "limit 20" in result

    def test_named_pipeline_generates_stash(self):
        """Test named pipelines generate stash statements.

        When a subsequent pipeline references a CTE we just created,
        it continues the pipeline (no new FROM) instead of starting a new statement.
        This produces a single SQL statement with all CTEs in one WITH clause.
        """
        query_json = [
            {
                "name": "active_users",
                "from": {"table": "users"},
                "transforms": [
                    {
                        "type": "where",
                        "condition": "status = 'active'",
                    }
                ],
            },
            {"name": None, "from": {"table": "active_users"}, "transforms": []},
        ]
        result = json_to_asql(query_json)

        assert "from users" in result
        assert "stash as active_users" in result
        # No separate 'from active_users' - pipeline continues after stash

    def test_union_set_operation(self):
        """Test UNION set operation between pipelines."""
        query_json = [
            {
                "name": None,
                "from": {"table": "us_customers"},
                "transforms": [],
                "set_operation": {"type": "union", "all": False},
            },
            {"name": None, "from": {"table": "eu_customers"}, "transforms": []},
        ]
        result = json_to_asql(query_json)

        assert "from us_customers" in result
        assert "UNION" in result
        assert "from eu_customers" in result

    def test_union_all_set_operation(self):
        """Test UNION ALL set operation."""
        query_json = [
            {
                "name": None,
                "from": {"table": "table_a"},
                "transforms": [],
                "set_operation": {"type": "union", "all": True},
            },
            {"name": None, "from": {"table": "table_b"}, "transforms": []},
        ]
        result = json_to_asql(query_json)

        assert "UNION ALL" in result

    def test_intersect_set_operation(self):
        """Test INTERSECT set operation."""
        query_json = [
            {
                "name": None,
                "from": {"table": "table_a"},
                "transforms": [],
                "set_operation": {"type": "intersect", "all": False},
            },
            {"name": None, "from": {"table": "table_b"}, "transforms": []},
        ]
        result = json_to_asql(query_json)

        assert "INTERSECT" in result

    def test_except_set_operation(self):
        """Test EXCEPT set operation."""
        query_json = [
            {
                "name": None,
                "from": {"table": "all_users"},
                "transforms": [],
                "set_operation": {"type": "except", "all": False},
            },
            {"name": None, "from": {"table": "banned_users"}, "transforms": []},
        ]
        result = json_to_asql(query_json)

        assert "EXCEPT" in result

    def test_cte_with_transforms_and_final_query(self):
        """Test full CTE pattern with transforms.

        When a subsequent pipeline references a CTE we just created,
        it continues the pipeline (no new FROM) instead of starting a new statement.
        This produces a single SQL statement with all CTEs in one WITH clause.
        """
        query_json = [
            {
                "name": "recent_orders",
                "from": {"table": "orders"},
                "transforms": [
                    {
                        "type": "where",
                        "condition": "created_at > '2024-01-01'",
                    }
                ],
            },
            {
                "name": None,
                "from": {"table": "recent_orders"},
                "transforms": [
                    {
                        "type": "group_by",
                        "dimensions": ["customer_id"],
                        "aggregates": [
                            {"expression": "count(*)", "name": "order_count"}
                        ],
                    }
                ],
            },
        ]
        result = json_to_asql(query_json)

        assert "from orders" in result
        assert "stash as recent_orders" in result
        # No separate 'from recent_orders' - pipeline continues after stash
        assert "group by customer_id" in result


class TestPipelineValidation:
    """Tests for pipeline validation."""

    def test_valid_single_pipeline(self):
        """Test valid single pipeline has no errors."""
        query_json = {
            "from": {"table": "users"},
            "transforms": [{"type": "limit", "count": 10}],
        }
        errors = validate_pipelines(query_json)
        assert len(errors) == 0

    def test_valid_cte_pipeline(self):
        """Test valid CTE pattern has no errors."""
        query_json = [
            {"name": "active_users", "from": {"table": "users"}, "transforms": []},
            {"name": None, "from": {"table": "active_users"}, "transforms": []},
        ]
        errors = validate_pipelines(query_json)
        assert len(errors) == 0

    def test_missing_from_table(self):
        """Test validation catches missing FROM table."""
        query_json = [{"name": None, "from": {"table": ""}, "transforms": []}]
        errors = validate_pipelines(query_json)
        assert any("Missing FROM table" in e for e in errors)

    def test_invalid_pipeline_name(self):
        """Test validation catches invalid pipeline names."""
        query_json = [
            {"name": "invalid name", "from": {"table": "users"}, "transforms": []},
            {"name": None, "from": {"table": "invalid name"}, "transforms": []},
        ]
        errors = validate_pipelines(query_json)
        assert any("Invalid pipeline name" in e for e in errors)

    def test_duplicate_pipeline_name(self):
        """Test validation catches duplicate pipeline names."""
        query_json = [
            {"name": "cte1", "from": {"table": "users"}, "transforms": []},
            {"name": "cte1", "from": {"table": "orders"}, "transforms": []},
            {"name": None, "from": {"table": "cte1"}, "transforms": []},
        ]
        errors = validate_pipelines(query_json)
        assert any("Duplicate pipeline name" in e for e in errors)

    def test_circular_reference_direct(self):
        """Test validation catches direct circular reference."""
        query_json = [
            {"name": "a", "from": {"table": "b"}, "transforms": []},
            {"name": "b", "from": {"table": "a"}, "transforms": []},
            {"name": None, "from": {"table": "a"}, "transforms": []},
        ]
        errors = validate_pipelines(query_json)
        assert any("Circular reference" in e for e in errors)

    def test_circular_reference_indirect(self):
        """Test validation catches indirect circular reference."""
        query_json = [
            {"name": "a", "from": {"table": "c"}, "transforms": []},
            {"name": "b", "from": {"table": "a"}, "transforms": []},
            {"name": "c", "from": {"table": "b"}, "transforms": []},
            {"name": None, "from": {"table": "a"}, "transforms": []},
        ]
        errors = validate_pipelines(query_json)
        assert any("Circular reference" in e for e in errors)

    def test_set_operation_on_last_pipeline(self):
        """Test validation warns about set_operation on last pipeline."""
        query_json = [
            {
                "name": None,
                "from": {"table": "users"},
                "transforms": [],
                "set_operation": {"type": "union", "all": False},
            }
        ]
        errors = validate_pipelines(query_json)
        assert any(
            "set_operation should not be on the last pipeline" in e for e in errors
        )

    def test_empty_pipelines(self):
        """Test validation handles empty pipelines list."""
        errors = validate_pipelines([])
        assert any("No pipelines provided" in e for e in errors)


class TestNothingIsSkipped:
    """What the reader does not know is an error, not a shorter query. (It used
    to skip unknown transforms and expressions, and carried branches for
    transform types no writer produces, some of them not valid ASQL.)"""

    def test_unknown_transform_type_raises(self):
        with pytest.raises(
            ASQLCompilationError, match="Unknown transform type 'cohort'"
        ):
            json_to_asql([{"from": {"table": "t"}, "transforms": [{"type": "cohort"}]}])

    def test_missing_source_raises(self):
        with pytest.raises(ASQLCompilationError, match="no source"):
            json_to_asql([{"transforms": []}])
        with pytest.raises(ASQLCompilationError, match="no pipeline"):
            json_to_asql([])

    def test_raw_carries_any_step(self):
        pipeline = {
            "from": {"table": "t"},
            "transforms": [{"type": "raw", "asql": "per a first by -b"}],
        }
        assert json_to_asql([pipeline]) == "from t\n  per a first by -b"
