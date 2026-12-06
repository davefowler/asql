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
from sqlglot.errors import ErrorLevel, UnsupportedError

from asql.core import Context, Plugin, Registry
from asql.core.macros import nested_too_deeply
from asql.core.passes import run_passes
from asql.date_differences import mark_source_differences
from asql.errors import ASQLDialectError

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

    For ASQL input (text, or Visual ASQL JSON with `read="visual_asql"`): the
    registry's compile-stage passes run between parse and generate.
    For other inputs: passthrough to sqlglot.transpile(); to print SQL as ASQL
    with plugins, pass `write=ASQL.with_plugins(...)`.

    Args:
        sql: SQL string to transpile
        read: Source dialect (default: "asql")
        write: Target dialect (default: "duckdb")
        pretty: Format output with indentation
        schema: Schema dict or Schema object for column operators, joins, etc.
        plugins: asql.Plugin objects, or names of them (a `.asql` definitions
            file, `module:attribute`, or an installed plugin's name)
        **kwargs: Settings (e.g., week_start, infer_join_keys). With a dialect
            instance as `read`, they override that instance's settings.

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

    if isinstance(write, str):
        write = _WRITE_ALIASES.get(write.lower(), write)

    # Non-ASQL: passthrough to sqlglot (forward all parameters)
    if not _reads_asql(read):
        if plugins or schema is not None:
            raise ValueError(
                "`plugins` and `schema` apply to ASQL input; this call reads "
                f"{read!r}. To print SQL as ASQL with plugins, pass "
                "write=ASQL.with_plugins(...)."
            )
        return transpile_sql(sql, read=read, write=write, pretty=pretty, **kwargs)
    if _reads_visual(read):
        # Visual ASQL is JSON for the same language: read it as its text.
        import json

        from asql.json_schema import json_to_asql

        sql = json_to_asql(json.loads(sql))
        read = "asql" if not isinstance(read, Dialect) else ASQL(**read.settings)

    # Every stage (parser transforms included) expects a Schema, never a dict.
    if isinstance(schema, dict):
        schema = Schema.from_dict(schema)

    # Always a fresh instance: inline SET statements mutate the dialect the
    # parser runs with, and the compile stage reads its settings back. A
    # caller's instance is copied so neither SET nor `schema` leaks into it.
    asql_dialect: Dialect
    if isinstance(read, Dialect):
        settings = {**read.settings, **kwargs}
        if schema:
            settings["schema"] = schema
        asql_dialect = _with_plugins(type(read), plugins)(**settings)
    else:
        if schema:
            kwargs["schema"] = schema
        dialect_class = (
            read if isinstance(read, type) and not _reads_visual(read) else ASQL
        )
        asql_dialect = _with_plugins(dialect_class, plugins)(**kwargs)

    # Parse with ASQL (runs parser-stage transforms)
    try:
        return _compile(sql, asql_dialect, write, pretty)
    except RecursionError:
        # sqlglot walks the tree on the Python stack.
        raise nested_too_deeply() from None


def transpile_sql(
    sql: str,
    read: t.Any = None,
    write: t.Any = None,
    identity: bool = True,
    error_level: ErrorLevel | None = None,
    **opts: t.Any,
) -> list[str]:
    """`sqlglot.transpile` for SQL that is not ASQL. When it is printed as
    ASQL, each date difference first gets a record of what it counts in the
    dialect it was read from (`asql.date_differences`), which the ASQL
    printer keeps. Any other output is sqlglot's own, untouched."""
    from asql.dialect import ASQL
    from asql.visual_dialect import VisualASQL

    # As sqlglot.transpile chooses it.
    target = (read if write is None else write) if identity else write
    writer = Dialect.get_or_raise(target)
    if not isinstance(writer, (ASQL, VisualASQL)):
        return sqlglot.transpile(
            sql,
            read=read,
            write=write,
            identity=identity,
            error_level=error_level,
            **opts,
        )
    return [
        writer.generate(mark_source_differences(tree, read), copy=False, **opts)
        if tree
        else ""
        for tree in sqlglot.parse(sql, read, error_level=error_level)
    ]


def _compile(sql: str, asql_dialect: t.Any, write: t.Any, pretty: bool) -> list[str]:
    """Parse ASQL, run the compile-stage passes, print for `write`."""
    asts = sqlglot.parse(sql, dialect=asql_dialect)

    ctx_target = _get_dialect_name(write) or "duckdb"
    registry: Registry = asql_dialect.REGISTRY

    results = []
    for ast in asts:
        if ast is None:
            continue
        # Each statement gets its own context: settings as left by any inline
        # SET, the target dialect, and scratch state for the passes.
        ctx = Context.from_dialect(asql_dialect, target=ctx_target)
        ast = run_passes(ast, registry.passes, "compile", ctx)
        try:
            results.append(
                ast.sql(
                    dialect=write, pretty=pretty, unsupported_level=ErrorLevel.RAISE
                )
            )
        except UnsupportedError as error:
            # sqlglot would log this and print the query without the part the
            # target cannot express.
            raise ASQLDialectError(
                f"{ctx_target} cannot express part of this query: {error}"
            ) from error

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


# Names people use for a target that sqlglot spells differently.
_WRITE_ALIASES = {"postgresql": "postgres"}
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


def _reads_visual(read: str | Dialect | type[Dialect] | None) -> bool:
    from asql.visual_dialect import VisualASQL

    if isinstance(read, str):
        return read.lower() in ("visual_asql", "visualasql")
    dialect_class = read if isinstance(read, type) else type(read)
    return issubclass(dialect_class, VisualASQL)


def _get_dialect_name(dialect: str | Dialect | type[Dialect] | None) -> str:
    """The registered name of a target dialect, however it was given.

    `"bigquery, normalization_strategy=..."`, a `BigQuery()` instance and a
    subclass of `BigQuery` are all "bigquery" to the passes.
    """
    if dialect is None:
        return ""
    resolved = Dialect.get_or_raise(dialect)
    # The nearest dialect sqlglot itself ships: a user's subclass registers
    # under its own name, which no pass knows.
    for cls in type(resolved).__mro__:
        if cls is not Dialect and cls.__module__.startswith("sqlglot.dialects."):
            return cls.__name__.lower()
    return type(resolved).__name__.lower()
