"""ASQL Dialect definition and registration.

This is the main dialect class that connects the tokenizer, parser, and generator.
"""

import typing as t

from sqlglot.dialects.dialect import Dialect

from asql.core import Registry
from asql.dialect.generator import ASQLGenerator
from asql.dialect.parser import ASQLParser
from asql.dialect.tokenizer import ASQLTokenizer
from asql.stdlib import REGISTRY


class ASQL(Dialect):
    """ASQL (Analytic SQL) dialect for SQLGlot.

    ASQL is a human-readable, pipeline-based query language that transpiles to SQL.
    This dialect uses SQLGlot's TRANSFORM_PARSERS pattern (like PRQL) for proper
    pipeline semantics.

    IMPORTANT: Two different dialect concepts:

    1. extend_dialect (INPUT) - What SQL syntax is allowed INSIDE ASQL queries.
       This lets users write dialect-specific SQL within their ASQL code.
       Example: extend_dialect="duckdb" allows DuckDB syntax like [x FOR x IN arr]

    2. write dialect (OUTPUT) - What SQL dialect to generate.
       This is passed to transpile(write=...) or compile(dialect=...)

    These can be DIFFERENT! You might write DuckDB-flavored ASQL but output Postgres.

    Usage:
        # Simple: ASQL → DuckDB (default)
        sqlglot.transpile(query, read="asql", write="duckdb")

        # With settings: allow DuckDB syntax in input, output to Postgres
        asql = ASQL(extend_dialect="duckdb", auto_spine=False)
        sqlglot.transpile(query, read=asql, write="postgres")

    Or via inline SET statements in the query:
        SET extend_dialect = 'duckdb';
        SET auto_spine = false;
        from orders group by month(date)

    Key features handled:
    - FROM-first syntax: `from users where status = 'active'`
    - Pipeline operators: `from users | where x | group by y`
    - Proper CTE wrapping: `group by X | where Y` → CTE + WHERE
    - Descending order shorthand: `-column` → `column DESC`
    - NULL equality: `== null` → `IS NULL`
    - Ternary operator: `x ? y : z` → `CASE WHEN x THEN y ELSE z END`
    - Relative dates: `7 days ago` → `CURRENT_TIMESTAMP - INTERVAL '7' DAY`
    - Date arithmetic: `col + 7 days` → `col + INTERVAL '7' DAY`
    """

    # Every setting is declared once, in a plugin (`asql/stdlib/settings.py`
    # for the built-in ones). These two views are what sqlglot's Dialect and
    # the constructor read.
    REGISTRY: t.ClassVar[Registry] = REGISTRY
    SUPPORTED_SETTINGS = {"version", "normalization_strategy", *REGISTRY.settings}
    SETTING_DEFAULTS: dict[str, object] = REGISTRY.setting_defaults()

    # Dialect configuration constants (following ClickHouse pattern)
    DPIPE_IS_STRING_CONCAT = True  # || is string concatenation, not OR
    NORMALIZE_FUNCTIONS: bool | str = False  # Preserve function name casing

    class Tokenizer(ASQLTokenizer):
        pass

    class Parser(ASQLParser):
        pass

    class Generator(ASQLGenerator):
        pass

    def __init__(self, **kwargs: object) -> None:
        """Initialize ASQL dialect with settings.

        All ASQL settings can be passed as kwargs:
            asql = ASQL(extend_dialect="postgres", auto_spine=False)

        Settings are stored in self.settings and accessible to parser/generator.
        """
        # Apply defaults for ASQL-specific settings
        for key, default in self.SETTING_DEFAULTS.items():
            if key not in kwargs:
                # Don't set None or empty dict defaults - let them be absent
                if default is not None and default != {}:
                    kwargs[key] = default

        for key, value in kwargs.items():
            kwargs[key] = self.REGISTRY.normalize_setting(key, value)

        # The parser's transforms call Schema methods, so a dict is converted once here.
        schema = kwargs.get("schema")
        if isinstance(schema, dict):
            from asql.schema import Schema

            kwargs["schema"] = Schema.from_dict(schema)

        # Call parent __init__ which validates against SUPPORTED_SETTINGS
        super().__init__(**kwargs)
