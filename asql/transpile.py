"""ASQL transpile function - the main entry point for ASQL → SQL conversion.

This module provides asql.transpile() which handles the full ASQL pipeline:
1. Parse with the ASQL dialect (runs the parse-stage passes)
2. Run the compile-stage passes, which know the target dialect
3. Generate SQL for the target dialect

Which passes exist and their order is declared in asql/stdlib/passes.py.

For non-ASQL input dialects, this is a passthrough to sqlglot.transpile().
"""

from __future__ import annotations

import typing as t

import sqlglot
from sqlglot.dialects.dialect import Dialect

from asql.core import Context, Plugin, Registry
from asql.core.passes import run_passes

if t.TYPE_CHECKING:
    from asql.schema import Schema


def transpile(
    sql: str,
    read: str | Dialect | type[Dialect] | None = "asql",
    write: str | Dialect | None = "duckdb",
    pretty: bool = False,
    schema: dict[str, t.Any] | Schema | None = None,
    plugins: t.Sequence[Plugin | str] = (),
    **kwargs: t.Any,
) -> list[str]:
    """Transpile SQL with full ASQL transform support.

    For ASQL/VisualASQL input: applies dialect-aware transforms between parse and generate.
    For other inputs: passthrough to sqlglot.transpile().

    Args:
        sql: SQL string to transpile
        read: Source dialect (default: "asql")
        write: Target dialect (default: "duckdb")
        pretty: Format output with indentation
        schema: Schema dict or Schema object for column operators, joins, etc.
        plugins: asql.Plugin objects, or names of them (a `.asql` definitions
            file, `module:attribute`, or an installed plugin's name)
        **kwargs: Passed to ASQL dialect constructor (e.g., week_start, infer_join_keys)

    Returns:
        List of SQL strings (usually one element)

    Notes:
        - Inline SET statements (e.g., "SET week_start = monday;") only affect
          the current transpile() call, NOT subsequent calls.
        - When passing a pre-built dialect instance, the schema is NOT mutated;
          a copy of settings is made internally if schema is provided separately.
        - Each transpile() call is stateless - no settings persist between calls.

    Example:
        >>> import asql
        >>> asql.transpile("from users where active", write="postgres")[0]
        'SELECT * FROM users WHERE active'

        >>> asql.transpile("from orders spine by month(date) (sum(amount))", write="snowflake")[0]
        'WITH date_spine AS (...) SELECT ...'
    """
    from asql.dialect import ASQL
    from asql.schema import Schema

    # Non-ASQL: passthrough to sqlglot (forward all parameters)
    if not _reads_asql(read):
        return sqlglot.transpile(sql, read=read, write=write, pretty=pretty, **kwargs)

    # Every stage (parser transforms included) expects a Schema, never a dict.
    if isinstance(schema, dict):
        schema = Schema.from_dict(schema)

    # Always a fresh instance: inline SET statements mutate the dialect the
    # parser runs with, and the compile stage reads its settings back. A
    # caller's instance is copied so neither SET nor `schema` leaks into it.
    asql_dialect: Dialect
    if isinstance(read, Dialect):
        settings = dict(read.settings)
        if schema:
            settings["schema"] = schema
        asql_dialect = _with_plugins(type(read), plugins)(**settings)
    else:
        if schema:
            kwargs["schema"] = schema
        dialect_class = read if isinstance(read, type) else ASQL
        asql_dialect = _with_plugins(dialect_class, plugins)(**kwargs)

    # Parse with ASQL (runs parser-stage transforms)
    asts = sqlglot.parse(sql, dialect=asql_dialect)

    ctx_target = _get_dialect_name(write) or "duckdb"
    registry: Registry = asql_dialect.REGISTRY  # type: ignore[attr-defined]

    results = []
    for ast in asts:
        if ast is None:
            continue
        # Each statement gets its own context: settings as left by any inline
        # SET, the target dialect, and scratch state for the passes.
        ctx = Context.from_dialect(asql_dialect, target=ctx_target)
        ast = run_passes(ast, registry.passes, "compile", ctx)
        results.append(ast.sql(dialect=write, pretty=pretty))

    return results


def transpile_one(
    sql: str,
    read: str | Dialect | type[Dialect] | None = "asql",
    write: str | Dialect | None = "duckdb",
    pretty: bool = False,
    schema: dict[str, t.Any] | Schema | None = None,
    **kwargs: t.Any,
) -> str:
    """Transpile a single SQL statement. Convenience wrapper around transpile().

    Raises:
        ValueError: If input contains multiple statements
    """
    results = transpile(
        sql, read=read, write=write, pretty=pretty, schema=schema, **kwargs
    )
    if len(results) != 1:
        raise ValueError(f"Expected 1 statement, got {len(results)}")
    return results[0]


def _with_plugins(dialect_class: t.Any, plugins: t.Sequence[Plugin | str]) -> t.Any:
    if not plugins:
        return dialect_class
    from asql.plugins import load_all

    plugins = load_all(plugins)
    if not hasattr(dialect_class, "with_plugins"):
        raise ValueError(f"{dialect_class.__name__} does not take plugins")
    return dialect_class.with_plugins(plugins)


_ASQL_NAMES = frozenset({"asql", "visual_asql", "visualasql"})


def _reads_asql(read: str | Dialect | type[Dialect] | None) -> bool:
    """Whether `read` is ASQL: by registered name, or any dialect that parses
    with ASQLParser (so a subclass of ASQL counts whatever it is called)."""
    from asql.dialect.parser import ASQLParser

    if isinstance(read, str):
        return read.lower() in _ASQL_NAMES
    dialect_class = read if isinstance(read, type) else type(read)
    parser_class = getattr(dialect_class, "parser_class", None)
    return isinstance(parser_class, type) and issubclass(parser_class, ASQLParser)


def _get_dialect_name(dialect: str | Dialect | type[Dialect] | None) -> str:
    """Lowercase name of a target dialect given by name, class or instance."""
    if dialect is None:
        return ""
    if isinstance(dialect, str):
        return dialect.lower()
    dialect_class = dialect if isinstance(dialect, type) else type(dialect)
    return dialect_class.__name__.lower()
