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
from dataclasses import dataclass, field

import sqlglot
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ErrorLevel, ParseError, TokenError, UnsupportedError

from asql.core import Context, Diagnostic, Plugin, Registry
from asql.core.diagnostics import ignored_codes
from asql.core.macros import nested_too_deeply
from asql.core.passes import NO_TARGET, run_passes
from asql.core.targets import TARGET_ALIASES
from asql.date_differences import dialect_name, mark_source_differences
from asql.errors import ASQLSyntaxError

if t.TYPE_CHECKING:
    from asql.schema import Schema


@dataclass
class CompileResult:
    """What `asql.compile()` returns: the SQL, one string per statement, and
    what the compiler had to say about the query without refusing it."""

    sql: list[str]
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.level == "warning"]


def transpile(
    sql: str,
    read: str | Dialect | type[Dialect] | None = "asql",
    write: str | Dialect | None = "duckdb",
    pretty: bool = False,
    schema: dict[str, t.Any] | Schema | None = None,
    plugins: t.Sequence[Plugin | str] = (),
    **kwargs: t.Any,
) -> list[str]:
    """The SQL for `sql`, one string per statement: `compile(...).sql`.

    Use `asql.compile()` to also receive the compiler's warnings.

    Example:
        >>> import asql
        >>> asql.transpile("from users where active", write="postgres")[0]
        'SELECT * FROM users WHERE active'
    """
    return compile(
        sql,
        read=read,
        write=write,
        pretty=pretty,
        schema=schema,
        plugins=plugins,
        **kwargs,
    ).sql


def compile(
    sql: str,
    read: str | Dialect | type[Dialect] | None = "asql",
    write: str | Dialect | None = "duckdb",
    pretty: bool = False,
    schema: dict[str, t.Any] | Schema | None = None,
    plugins: t.Sequence[Plugin | str] = (),
    **kwargs: t.Any,
) -> CompileResult:
    """Compile ASQL to SQL, returning the SQL with the compiler's warnings.

    For ASQL input (text, or Visual ASQL JSON with `read="visual_asql"`): the
    registry's compile-stage passes run between parse and generate. With ASQL
    as the output too (`write="asql"`, `write=VisualASQL`) they do not: the
    result is the query as written, not its expansion for a target.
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
        A `CompileResult`: `.sql` is a list of SQL strings (usually one),
        `.diagnostics` the warnings reported on the way (`.warnings` for
        short). An error is raised; one with a code carries its `Diagnostic`
        as `error.diagnostic`.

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
        try:
            return CompileResult(
                transpile_sql(sql, read=read, write=write, pretty=pretty, **kwargs)
            )
        except (ParseError, TokenError) as error:
            _reraise_coded(error, sql)
    if _reads_visual(read):
        # Visual ASQL is JSON for the same language: read it as its text.
        import json

        from asql.json_schema import json_to_asql

        # With the plugins the visual dialect was given. A visual dialect
        # checks no value itself: what an instance holds is as given, and
        # is given here, once, under whatever this call gives.
        if isinstance(read, str) or read is None:
            read = "asql"
            reader: t.Any = ASQL
        else:
            if isinstance(read, Dialect):
                kwargs = {**read.settings, **kwargs}
            visual: t.Any = read if isinstance(read, type) else type(read)
            read = reader = visual.ASQL_DIALECT
        # A plugin's steps read their own transforms back.
        registry = _with_plugins(reader, plugins).REGISTRY
        sql = json_to_asql(json.loads(sql), registry)

    # Every stage (parser transforms included) expects a Schema, never a dict.
    if isinstance(schema, dict):
        schema = Schema.from_dict(schema)

    # Always a fresh instance: inline SET statements mutate the dialect the
    # parser runs with, and the compile stage reads its settings back. A
    # caller's instance is copied so neither SET nor `schema` leaks into it.
    asql_dialect: Dialect
    if schema:
        kwargs["schema"] = schema
    if isinstance(read, Dialect):
        # Its settings are taken as they stand: checked when the instance
        # was made, or defaults. Only `kwargs` are values given here.
        asql_dialect = _with_plugins(type(read), plugins).standing_as(read, **kwargs)
    else:
        dialect_class = read if isinstance(read, type) else ASQL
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
    from asql.dialect import ASQL, division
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
        writer.generate(
            division.mark_source(
                mark_source_differences(tree, read), dialect_name(read)
            ),
            copy=False,
            **opts,
        )
        if tree
        else ""
        for tree in sqlglot.parse(sql, read, error_level=error_level)
    ]


# The target the compile-stage checks run against when ASQL is written out.
_CHECK_TARGET = "duckdb"


def _compile(
    sql: str, asql_dialect: t.Any, write: t.Any, pretty: bool
) -> CompileResult:
    """Parse ASQL, run the compile-stage passes, print for `write`."""
    from asql.stdlib.targets.unsupported import refusal
    from asql.stdlib.targets.written import unwritten

    # As given, before any inline SET: what the query is read with.
    read_with = dict(asql_dialect.settings)
    try:
        asts = sqlglot.parse(sql, dialect=asql_dialect)
    except (ParseError, TokenError) as error:
        _reraise_coded(error, sql)

    ctx_target = _get_dialect_name(write) or "duckdb"
    # ASQL out (text, or the visual editor's JSON) is the query as written:
    # the compile-stage passes prepare SQL for a target, and there is none.
    # `sqlglot.transpile(read=ASQL, write=VisualASQL)` gives the same.
    to_asql = _writes_asql(write)
    registry: Registry = asql_dialect.REGISTRY
    if to_asql:
        # Written with the plugins the query was read with: their steps
        # say how they are written.
        write = _writer(write, registry)
        # A writer reads what it wrote to check it, as the query was read.
        write.reads_with = read_with

    # Refuse a bad ignore_diagnostics whether or not anything is compiled.
    ignored_codes(asql_dialect.settings.get("ignore_diagnostics"), registry.diagnostics)

    # Raises for text with no statement at all; SET or def lines alone still
    # return [].
    if asts and all(ast is None for ast in asts):
        from asql.stdlib.diagnostics.syntax import EMPTY_QUERY

        raise ASQLSyntaxError.from_code(EMPTY_QUERY)

    results = []
    for ast in asts:
        if ast is None:
            continue
        # Each statement gets its own context: settings as left by any inline
        # SET, the target dialect, and scratch state for the passes.
        ctx = Context.from_dialect(asql_dialect, target=ctx_target)
        if to_asql:
            # Printed as parsed. The passes still run, on a copy, for what
            # they have to say about the query: an error is raised and a
            # warning reported whatever the query is written out as.
            # No target is being written, so they check against the default
            # one, which refuses nothing for being DuckDB, and the passes
            # that write a target's SQL do not run (`NO_TARGET`).
            checking = Context.from_dialect(asql_dialect, target=_CHECK_TARGET)
            checking.state[NO_TARGET] = True
            run_passes(ast.copy(), registry.passes, "compile", checking)
        else:
            ast = run_passes(ast, registry.passes, "compile", ctx)
            left = unwritten(ast)
            if left is not None:
                # No pass wrote it for the target: said so, with a code,
                # where sqlglot's generator would fail on a class it does
                # not know.
                raise refusal(
                    ast,
                    ctx_target,
                    f"`{left.sql(dialect='asql')}`, which no pass wrote as "
                    f"{ctx_target}'s SQL",
                )
        try:
            results.append(
                ast.sql(
                    dialect=write, pretty=pretty, unsupported_level=ErrorLevel.RAISE
                )
            )
        except UnsupportedError as error:
            # sqlglot would log this and print the query without the part the
            # target cannot express.
            raise refusal(ast, ctx_target, str(error)) from error

    return CompileResult(results, list(getattr(asql_dialect, "diagnostics", ())))


def _reraise_coded(error: ParseError | TokenError, sql: str) -> t.NoReturn:
    """A parse error as it leaves `compile()`: always one with a code.

    An error a parser method raised with `raise_coded` passes as it is. One
    from sqlglot's own grammar, or from a `raise_error` site without a code,
    becomes `ERR-SYNTAX`: an `ASQLSyntaxError` (still a `ParseError`) with the
    original message, its line and column as the span, and the original as
    `__cause__`. One that says sqlglot's parser ran out of stack becomes
    `ERR-NESTED-TOO-DEEPLY`, an `ASQLCompilationError` and no `ParseError`.
    """
    from asql.stdlib.diagnostics.syntax import coded, coded_token_error

    with_code: Exception = (
        coded_token_error(error, sql) if isinstance(error, TokenError) else coded(error)
    )
    if with_code is error:
        raise error
    raise with_code from error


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
_WRITE_ALIASES = TARGET_ALIASES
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


def _writer(write: str | Dialect | type[Dialect], registry: Registry) -> Dialect:
    """The ASQL dialect `write` names (text or visual; a name, a class or
    an instance), with the plugins of `registry` and the settings `write`
    carries (`"asql, equality=double"`, `ASQL(equality="double")`)."""
    named = Dialect.get_or_raise(write)
    with_plugins = getattr(type(named), "with_plugins", None)
    if with_plugins is None:
        return named
    # A new instance, for this call (the caller's is left as it is), with
    # the same settings, taken as they stand: checked when `named` was made.
    writer: Dialect = with_plugins(registry.plugins)()
    writer.settings.update(named.settings)
    return writer


def _writes_asql(write: str | Dialect | type[Dialect] | None) -> bool:
    """Whether `write` prints ASQL: its text or the visual editor's JSON."""
    from asql.dialect.generator import ASQLGenerator
    from asql.visual_dialect import VisualASQLGenerator

    if write is None:
        return False
    generator = Dialect.get_or_raise(write).generator_class
    return issubclass(generator, (ASQLGenerator, VisualASQLGenerator))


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
