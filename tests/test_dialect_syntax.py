"""Tests for validating SQL syntax across all supported dialects.

These tests ensure that ASQL generates valid SQL for all target dialects
using SQLGlot's parsing capabilities, without requiring database connections.
"""

from pathlib import Path

import pytest

import asql
from asql.errors import ASQLSyntaxError
from asql.testing.syntax_validator import (
    DIALECT_LIMITATIONS,
    SUPPORTED_DIALECTS,
    validate_syntax,
)

from .fixtures import transpile

# =============================================================================
# Core Queries - Basic functionality every dialect should support
# =============================================================================
CORE_QUERIES: list[str] = [
    # Basic SELECT
    "from users select name",
    "from users select name, email",
    "from users select *",
    # WHERE clause
    "from users where status = 'active'",
    "from users where age >= 18",
    "from users where status = 'active' and verified = true",
    "from users where status = 'active' or status = 'pending'",
    # ORDER BY
    "from users order by name",
    "from users order by -created_at",  # DESC
    "from users order by name, -created_at",
    # LIMIT
    "from users limit 10",
    "from users order by -created_at limit 10",
    # Combination
    "from users where status = 'active' order by -created_at limit 10",
]


# =============================================================================
# Aggregation Queries - GROUP BY and aggregate functions
# =============================================================================
AGGREGATION_QUERIES: list[str] = [
    # Basic aggregates
    "from sales group by region (sum(amount) as total)",
    "from sales group by region (count(*) as cnt)",
    "from orders group by customer_id (avg(total) as avg_order)",
    # Multiple aggregates
    "from sales group by region (sum(amount) as total, count(*) as cnt)",
    # COUNT DISTINCT
    "from orders group by product_id (count(distinct customer_id) as unique_customers)",
    # With HAVING (via second WHERE)
    "from sales group by region (sum(amount) as total) where total > 1000",
    # With ORDER BY
    "from sales group by region (sum(amount) as total) order by -total",
]


# =============================================================================
# Join Queries - Various join types
# =============================================================================
JOIN_QUERIES: list[str] = [
    # Inner join
    "from orders & customers on orders.customer_id = customers.id select orders.id, customers.name",
    # Left join
    "from orders &? customers on orders.customer_id = customers.id select orders.id, customers.name",
    # Right join
    "from orders ?& customers on orders.customer_id = customers.id select orders.id, customers.name",
    # Multiple joins
    "from orders & customers on orders.customer_id = customers.id & products on orders.product_id = products.id select orders.id",
]


# =============================================================================
# Window Function Queries
# =============================================================================
WINDOW_QUERIES: list[str] = [
    # ROW_NUMBER
    "from orders select order_id, row_number() over (order by order_date) as rn",
    # ROW_NUMBER with PARTITION
    "from orders select order_id, row_number() over (partition by customer_id order by order_date) as rn",
    # RANK
    "from scores select player_id, rank() over (order by score desc) as rank",
    # SUM window
    "from orders select order_id, sum(amount) over (order by order_date) as running_total",
    # LAG
    "from orders select order_id, lag(amount, 1) over (order by order_date) as prev_amount",
    # LEAD
    "from orders select order_id, lead(amount, 1) over (order by order_date) as next_amount",
]


# =============================================================================
# CTE Queries - Common Table Expressions (using stash as syntax)
# =============================================================================
CTE_QUERIES: list[str] = [
    # Simple CTE with stash as - creates a CTE and selects from original table (implicit)
    "from users where status = 'active' stash as active_users",
    # CTE with aggregation stash
    "from sales group by region (sum(amount) as total) stash as totals",
    # CTE that continues the pipeline after stash
    "from users where status = 'active' stash as active_users group by country (count(*) as cnt)",
]


# =============================================================================
# Expression Queries - Arithmetic, CASE, etc.
# =============================================================================
EXPRESSION_QUERIES: list[str] = [
    # Arithmetic
    "from items select price * quantity as total",
    "from items select (price * quantity) - discount as net",
    # CASE WHEN
    "from users select name, case when status = 'active' then 1 else 0 end as is_active",
    # COALESCE
    "from users select coalesce(name, 'Unknown') as display_name",
    # IN list
    "from users where status in ('active', 'pending')",
    # BETWEEN
    "from orders where amount between 100 and 500",
    # IS NULL
    "from users where deleted_at is null",
    # IS NOT NULL
    "from users where email is not null",
]


# =============================================================================
# QUALIFY Queries - Window function filtering (dialect-specific)
# =============================================================================
QUALIFY_QUERIES: list[str] = [
    "from orders select id, customer_id, order_date "
    "qualify row_number() over (partition by customer_id order by order_date desc) = 1",
]


# =============================================================================
# Test Classes
# =============================================================================


class TestCoreSyntax:
    """Test that core SQL features generate valid syntax for all dialects."""

    @pytest.mark.parametrize("dialect", SUPPORTED_DIALECTS)
    @pytest.mark.parametrize("asql_query", CORE_QUERIES)
    def test_core_queries(self, dialect: str, asql_query: str) -> None:
        """Basic queries should generate valid SQL for all dialects."""
        sql = transpile(asql_query, dialect=dialect)
        is_valid, error = validate_syntax(sql, dialect)
        assert is_valid, (
            f"Invalid {dialect} SQL for '{asql_query}':\n{error}\nGenerated SQL:\n{sql}"
        )


class TestAggregationSyntax:
    """Test that aggregation queries generate valid syntax for all dialects."""

    @pytest.mark.parametrize("dialect", SUPPORTED_DIALECTS)
    @pytest.mark.parametrize("asql_query", AGGREGATION_QUERIES)
    def test_aggregation_queries(self, dialect: str, asql_query: str) -> None:
        """Aggregation queries should generate valid SQL for all dialects."""
        sql = transpile(asql_query, dialect=dialect)
        is_valid, error = validate_syntax(sql, dialect)
        assert is_valid, (
            f"Invalid {dialect} SQL for '{asql_query}':\n{error}\nGenerated SQL:\n{sql}"
        )


class TestJoinSyntax:
    """Test that JOIN queries generate valid syntax for all dialects."""

    @pytest.mark.parametrize("dialect", SUPPORTED_DIALECTS)
    @pytest.mark.parametrize("asql_query", JOIN_QUERIES)
    def test_join_queries(self, dialect: str, asql_query: str) -> None:
        """JOIN queries should generate valid SQL for all dialects."""
        sql = transpile(asql_query, dialect=dialect)
        is_valid, error = validate_syntax(sql, dialect)
        assert is_valid, (
            f"Invalid {dialect} SQL for '{asql_query}':\n{error}\nGenerated SQL:\n{sql}"
        )


class TestWindowSyntax:
    """Test that window function queries generate valid syntax for all dialects."""

    @pytest.mark.parametrize("dialect", SUPPORTED_DIALECTS)
    @pytest.mark.parametrize("asql_query", WINDOW_QUERIES)
    def test_window_queries(self, dialect: str, asql_query: str) -> None:
        """Window function queries should generate valid SQL for all dialects."""
        sql = transpile(asql_query, dialect=dialect)
        is_valid, error = validate_syntax(sql, dialect)
        assert is_valid, (
            f"Invalid {dialect} SQL for '{asql_query}':\n{error}\nGenerated SQL:\n{sql}"
        )


class TestCTESyntax:
    """Test that CTE queries generate valid syntax for all dialects."""

    @pytest.mark.parametrize("dialect", SUPPORTED_DIALECTS)
    @pytest.mark.parametrize("asql_query", CTE_QUERIES)
    def test_cte_queries(self, dialect: str, asql_query: str) -> None:
        """CTE queries should generate valid SQL for all dialects."""
        sql = transpile(asql_query, dialect=dialect)
        is_valid, error = validate_syntax(sql, dialect)
        assert is_valid, (
            f"Invalid {dialect} SQL for '{asql_query}':\n{error}\nGenerated SQL:\n{sql}"
        )


class TestExpressionSyntax:
    """Test that expression queries generate valid syntax for all dialects."""

    @pytest.mark.parametrize("dialect", SUPPORTED_DIALECTS)
    @pytest.mark.parametrize("asql_query", EXPRESSION_QUERIES)
    def test_expression_queries(self, dialect: str, asql_query: str) -> None:
        """Expression queries should generate valid SQL for all dialects."""
        sql = transpile(asql_query, dialect=dialect)
        is_valid, error = validate_syntax(sql, dialect)
        assert is_valid, (
            f"Invalid {dialect} SQL for '{asql_query}':\n{error}\nGenerated SQL:\n{sql}"
        )


class TestQualifySyntax:
    """Test QUALIFY clause (dialect-specific support).

    Note: SQLGlot transpiles QUALIFY to a subquery pattern for dialects that
    don't support it natively (MySQL, Trino, Postgres, etc.), so QUALIFY
    actually works across all dialects.
    """

    @pytest.mark.parametrize("dialect", SUPPORTED_DIALECTS)
    @pytest.mark.parametrize("asql_query", QUALIFY_QUERIES)
    def test_qualify_queries(self, dialect: str, asql_query: str) -> None:
        """QUALIFY queries work for all dialects (SQLGlot transpiles to subquery where needed)."""
        sql = transpile(asql_query, dialect=dialect)
        is_valid, error = validate_syntax(sql, dialect)
        assert is_valid, (
            f"Invalid {dialect} SQL for '{asql_query}':\n{error}\nGenerated SQL:\n{sql}"
        )


EXAMPLE_FILES = sorted(
    (Path(__file__).parent.parent / "examples" / "pairs").glob("*.asql")
)

# Examples that no longer compile, with why.
STALE_EXAMPLES = {
    "11_ranking_top_n.asql": "the example ends with `take 50`; the step is `limit 50`",
}


class TestExampleFiles:
    """Every query in `examples/pairs/` compiles to valid SQL for every
    supported dialect."""

    def test_the_examples_are_found(self) -> None:
        assert len(EXAMPLE_FILES) == 20

    @pytest.mark.parametrize("dialect", SUPPORTED_DIALECTS)
    @pytest.mark.parametrize("example", EXAMPLE_FILES, ids=lambda path: path.name)
    def test_an_example_compiles_to_valid_sql(
        self, example: Path, dialect: str
    ) -> None:
        if example.name in STALE_EXAMPLES:
            with pytest.raises(ASQLSyntaxError, match="take 50"):
                asql.transpile(example.read_text(), write=dialect)
            return
        for sql in asql.transpile(example.read_text(), write=dialect):
            is_valid, error = validate_syntax(sql, dialect)
            assert is_valid, f"{example.name} for {dialect}: {error}\n{sql}"


class TestDialectLimitations:
    """Test that dialect limitations are properly documented."""

    def test_limitations_dict_has_expected_keys(self) -> None:
        """DIALECT_LIMITATIONS should only contain known dialects."""
        for dialect in DIALECT_LIMITATIONS:
            assert dialect in SUPPORTED_DIALECTS, (
                f"Unknown dialect in DIALECT_LIMITATIONS: {dialect}"
            )

    def test_limitations_values_are_lists(self) -> None:
        """DIALECT_LIMITATIONS values should be lists of feature strings."""
        for dialect, features in DIALECT_LIMITATIONS.items():
            assert isinstance(features, list), (
                f"DIALECT_LIMITATIONS['{dialect}'] should be a list"
            )
            for feature in features:
                assert isinstance(feature, str), (
                    f"Features should be strings, got {type(feature)} in {dialect}"
                )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
