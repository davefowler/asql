"""ASQL Dialect Feature Support Registry.

Which ASQL features each target dialect has natively, so a pass can choose
between the native form and a fallback.
"""

from enum import Enum


class Feature(Enum):
    """ASQL features that have varying dialect support."""

    COLUMN_EXCLUDE = "column_exclude"  # except, rename, replace operators


# Which target dialects have each feature natively; a dialect not listed has
# none of them.
DIALECT_SUPPORT: dict[str, set[Feature]] = {
    "bigquery": {Feature.COLUMN_EXCLUDE},
    "snowflake": {Feature.COLUMN_EXCLUDE},
    "duckdb": {Feature.COLUMN_EXCLUDE},
}


def check_feature(feature: Feature, dialect: str | None) -> bool:
    """Check if a feature is supported by the given dialect.

    Args:
        feature: The feature to check
        dialect: SQL dialect name (e.g., 'postgres', 'bigquery')

    Returns:
        True if feature is supported, False otherwise
    """
    if not dialect:
        return False

    # Normalize dialect name
    dialect_lower = dialect.lower()

    # Handle aliases
    if dialect_lower == "postgresql":
        dialect_lower = "postgres"

    return feature in DIALECT_SUPPORT.get(dialect_lower, set())


def supports_column_exclude(dialect: str | None) -> bool:
    """Check if dialect supports EXCLUDE/EXCEPT column syntax.

    Some dialects (BigQuery, Snowflake, DuckDB) support native column
    exclusion syntax like `SELECT * EXCEPT(col)` or `SELECT * EXCLUDE(col)`.

    For dialects without this support, ASQL can use schema-aware
    column expansion as a fallback.

    Args:
        dialect: SQL dialect name (e.g., 'postgres', 'bigquery')

    Returns:
        True if dialect supports EXCLUDE/EXCEPT, False otherwise
    """
    return check_feature(Feature.COLUMN_EXCLUDE, dialect)
