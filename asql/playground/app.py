"""ASQL Interactive Playground - FastAPI application."""

import json
import os
import re
import typing as t
from pathlib import Path

import sqlglot
import sqlglot.errors
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlglot.dialects import Dialects
from sqlglot.schema import MappingSchema

import asql
from asql.core.diagnostics import DiagnosticDef
from asql.core.macros import EXPANSION_LIMIT_SETTING, nested_too_deeply
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError, ASQLError, ASQLSyntaxError
from asql.json_schema import json_to_asql
from asql.schema import Schema
from asql.stdlib.diagnostics.syntax import coded, coded_token_error
from asql.transpile import transpile_sql
from asql.visual_dialect import VisualASQLGenerator

from .examples import (
    COHORT_EXAMPLES,
    COLUMN_OPERATOR_EXAMPLES,
    COUNT_INFERENCE_EXAMPLES,
    PIPE_EXAMPLES,
    RESHAPING_EXAMPLES,
    SAMPLING_EXAMPLES,
    SQL_EXAMPLES,
    SYNTAX_STYLES_EXAMPLES,
    get_visual_asql_examples,
)
from .jinja_utils import strip_jinja_templates
from .schema import (
    PLAYGROUND_SCHEMA,
    get_columns_for_table,
    get_schema_with_metadata,
    get_table_names,
    playground_schema,
)
from .settings_schema import settings_schema


def get_dialect_options(panel: str = "from") -> list[dict[str, t.Any]]:
    """
    Get list of available dialects from SQLGlot with metadata.

    Args:
        panel: "from" for input panel, "to" for output panel

    Returns list of dicts with: value, label, editor (text/visual).
    """
    # Special entries that aren't SQLGlot dialects
    dialects = [
        {"value": "asql", "label": "ASQL", "editor": "text"},
        {"value": "visual-asql", "label": "Visual ASQL", "editor": "visual"},
    ]

    # Get SQLGlot dialects
    sqlglot_dialects: list[dict[str, str]] = []
    for d in Dialects:
        if d.value:  # Skip empty DIALECT entry
            # Create nice display name
            label = d.value.replace("_", " ").title()
            # Special cases for better display
            label_map = {
                "bigquery": "BigQuery",
                "clickhouse": "ClickHouse",
                "databricks": "Databricks",
                "duckdb": "DuckDB",
                "mysql": "MySQL",
                "postgres": "PostgreSQL",
                "prql": "PRQL",
                "redshift": "Redshift",
                "snowflake": "Snowflake",
                "spark": "Spark",
                "spark2": "Spark 2",
                "sqlite": "SQLite",
                "tsql": "T-SQL (SQL Server)",
                "athena": "AWS Athena",
                "trino": "Trino",
                "presto": "Presto",
                "hive": "Hive",
                "oracle": "Oracle",
                "teradata": "Teradata",
                "starrocks": "StarRocks",
                "risingwave": "RisingWave",
                "materialize": "Materialize",
                "doris": "Apache Doris",
                "druid": "Apache Druid",
                "dremio": "Dremio",
                "drill": "Apache Drill",
                "dune": "Dune Analytics",
                "fabric": "Microsoft Fabric",
                "tableau": "Tableau",
                "solr": "Apache Solr",
                "exasol": "Exasol",
            }
            label = str(label_map.get(d.value, label))
            sqlglot_dialects.append(
                {"value": str(d.value), "label": label, "editor": "text"}
            )

    # Sort SQLGlot dialects alphabetically by label
    sqlglot_dialects.sort(key=lambda x: x["label"].lower())

    # No dialect: sqlglot's generic SQL parser on input, ANSI on output.
    # (Nothing detects the dialect of the input.)
    if panel == "from":
        dialects.append({"value": "", "label": "SQL (generic)", "editor": "text"})
    else:
        dialects.append({"value": "", "label": "SQL (ANSI)", "editor": "text"})

    dialects.extend(sqlglot_dialects)

    return dialects


def generate_dialect_options_html(
    dialects: list[dict[str, t.Any]], selected: str = ""
) -> str:
    """Generate HTML <option> elements for dialect select."""
    options = []
    for d in dialects:
        selected_attr = " selected" if d["value"] == selected else ""
        # Store editor type as data attribute
        options.append(
            f'<option value="{d["value"]}" data-editor="{d["editor"]}"{selected_attr}>'
            f"{d['label']}</option>"
        )
    return "\n                            ".join(options)


app = FastAPI(title="ASQL Playground", version="1.0.0")

STATIC_DIR = Path(__file__).parent / "static"
TEMPLATES_DIR = Path(__file__).parent / "templates"


# Middleware to disable caching for static files in development
@app.middleware("http")
async def add_no_cache_headers(request: Request, call_next: t.Any) -> t.Any:
    response = await call_next(request)
    # Add no-cache headers for static files to help with Safari's aggressive caching
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


app.mount(
    "/static/playground",
    StaticFiles(directory=str(STATIC_DIR)),
    name="playground_static",
)


# --- Pydantic Models ---


class CompileRequest(BaseModel):
    asql: str
    dialect: str = ""
    settings: dict[str, t.Any] = {}  # CompileSettings overrides


class ReverseCompileRequest(BaseModel):
    sql: str
    source_dialect: str = ""
    settings: dict[str, t.Any] = {}  # StyleConfig overrides


class NormalizeRequest(BaseModel):
    asql: str
    style: dict[str, t.Any] = {}


Tables = dict[str, dict[str, t.Any]]  # {table: {column: type}}
VisualQuery = dict[str, t.Any] | list[dict[str, t.Any]]


class VisualParseRequest(BaseModel):
    asql: str = ""
    # The tables to parse against; the playground's own when absent.
    tables: Tables | None = Field(default=None, alias="schema")
    settings: dict[str, t.Any] = {}


class VisualParseSQLRequest(BaseModel):
    sql: str = ""
    dialect: str = ""
    tables: Tables | None = Field(default=None, alias="schema")


class VisualCompileRequest(BaseModel):
    query: VisualQuery | None = None


class VisualTranspileRequest(BaseModel):
    query: VisualQuery | None = None
    target_dialect: str = "duckdb"
    tables: Tables | None = Field(default=None, alias="schema")
    settings: dict[str, t.Any] = {}


# --- Errors, statements, schema: what every endpoint shares ---

# The endpoints that parse or compile are plain functions, not coroutines:
# the work is CPU-bound, and FastAPI runs a plain function in a worker thread,
# so one slow query does not hold up every other request on the event loop.

# Limits that protect the server; a request cannot change them.
_SERVER_SETTINGS = frozenset({EXPANSION_LIMIT_SETTING})

# What the playground refuses in a request before any compiling. They are
# the playground's own codes, not the language's: no query fires them.
SERVER_SETTING = DiagnosticDef(
    code="ERR-REQUEST-SERVER-SETTING",
    title="A setting the server sets",
    message="The setting '{setting}' is set by the server",
    fix="Leave '{setting}' out of the request's `settings`.",
    doc=(
        "The playground sets the limits that protect it, and a request "
        "cannot change them."
    ),
)
DIALECT_NAME = DiagnosticDef(
    code="ERR-REQUEST-DIALECT-NAME",
    title="A dialect given with settings after its name",
    message=(
        "'{dialect}' is not a dialect name; settings go in `settings`, "
        "not after the name"
    ),
    fix="Give the dialect's name alone, and its settings in `settings`.",
    doc=(
        'A dialect string may carry settings (`"asql, name=value"`), which '
        "would go around the check on the request's `settings`."
    ),
)


class RequestRefused(ValueError):
    """A request the playground refuses, with a code."""

    def __init__(self, definition: DiagnosticDef, **fields: t.Any) -> None:
        self.diagnostic = definition.format(**fields)
        super().__init__(self.diagnostic.message)

    def __str__(self) -> str:
        return self.diagnostic.render()


# What a query that cannot be read or compiled raises (ValueError: a setting's
# value, an unknown dialect). Only these are reported as the user's error;
# anything else is a bug in ASQL and is answered 500 by `unexpected_error`.
QUERY_ERRORS = (ASQLError, sqlglot.errors.SqlglotError, ValueError)
_SYNTAX_ERRORS = (ASQLSyntaxError, sqlglot.errors.ParseError, sqlglot.errors.TokenError)
_ANSI_CODES = re.compile(r"\x1b\[[0-9;]*m")
# Between the statements of a multi-statement result. ASQL and SQL both read it.
STATEMENT_SEPARATOR = ";\n\n"


def error_text(error: Exception, limit: int | None = None) -> str:
    """An error's message without sqlglot's terminal underlining."""
    text = _ANSI_CODES.sub("", str(error))
    return text[:limit] + "..." if limit and len(text) > limit else text


def labelled_error(error: Exception, syntax: str = "Syntax Error") -> str:
    if getattr(error, "diagnostic", None) is not None:
        return error_text(error)  # already `error[CODE]: ...`
    if isinstance(error, _SYNTAX_ERRORS):
        return f"{syntax}: {error_text(error)}"
    if isinstance(error, ASQLCompilationError):
        return f"Compilation Error: {error_text(error)}"
    return f"Error: {error_text(error)}"


def error_response(
    error: Exception,
    label: str | None = None,
    limit: int | None = None,
    query: str = "",
    **also: t.Any,
) -> dict[str, t.Any]:
    """`error` as the text every client shows, with the coded form beside it
    when the error has a code.

    `label` replaces the default prefix (`Syntax Error`, `Compilation Error`,
    `Error`) and `limit` cuts the text short; `also` is what the endpoint's
    responses carry besides (`success=False`). A parse error from an
    endpoint that parses without `asql.compile()` gets the code `compile()`
    would have given it; so does a tokenizer error, given the `query` text it
    is about.
    """
    diagnostic = getattr(error, "diagnostic", None)
    if diagnostic is None and isinstance(error, sqlglot.errors.ParseError):
        with_code = coded(error)
        if not isinstance(with_code, sqlglot.errors.ParseError):
            # Not a mistake in the syntax (a query nested too deeply): its
            # own words, under the endpoint's label.
            error = with_code
        diagnostic = with_code.diagnostic
    text = (
        f"{label}: {error_text(error, limit=limit)}" if label else labelled_error(error)
    )
    response: dict[str, t.Any] = {**also, "error": text}
    if diagnostic is None and isinstance(error, sqlglot.errors.TokenError):
        diagnostic = coded_token_error(error, query).diagnostic
    if diagnostic is not None:
        response["diagnostic"] = diagnostic.to_dict()
    return response


@app.exception_handler(Exception)
async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
    """A bug in ASQL, said as one: not dressed up as an error in the query.

    Starlette re-raises after this response, so the traceback reaches the
    server log.
    """
    return JSONResponse(
        status_code=500,
        content={
            "success": False,
            "error": f"Internal error ({type(error).__name__}). "
            "This is a bug in ASQL, not a problem with your query.",
        },
    )


def join_statements(statements: t.Iterable[str]) -> str:
    """Every statement of a result, as `asql.transpile` returns them, in one text."""
    return STATEMENT_SEPARATOR.join(s for s in statements if s.strip())


def checked_settings(settings: dict[str, t.Any]) -> dict[str, t.Any]:
    """Request settings, refused unless every name is a declared setting.

    They are passed on as keyword arguments, where an unknown name would
    collide with a parameter (`write`, `schema`) or be a TypeError.
    """
    for name in settings:
        if name == "schema" or name not in ASQL.REGISTRY.settings:
            raise ValueError(f"Unknown setting '{name}'")
        if name in _SERVER_SETTINGS:
            raise RequestRefused(SERVER_SETTING, setting=name)
    return dict(settings)


_DIALECT_NAME = re.compile(r"[A-Za-z0-9_]*")


def checked_dialect(name: str) -> str:
    """A request's dialect, refused unless it is a bare name (or none).

    sqlglot reads settings out of a dialect string (`"asql, name=value"`),
    which would pass `checked_settings` by: the limits the server sets
    (`_SERVER_SETTINGS`) included.
    """
    if not _DIALECT_NAME.fullmatch(name):
        raise RequestRefused(DIALECT_NAME, dialect=name)
    return name


def schemas_for(tables: Tables | None) -> tuple[Schema, Tables]:
    """The schema to compile against, and its tables as column tracking reads
    them: the request's, or the playground's."""
    if not tables:
        return playground_schema(), PLAYGROUND_SCHEMA
    return (
        Schema.from_dict(
            {"tables": {name: {"columns": cols} for name, cols in tables.items()}}
        ),
        tables,
    )


def single_statement(statements: list[t.Any], what: str) -> t.Any:
    """The one query the visual editor can show; ValueError for none or several."""
    statements = [statement for statement in statements if statement is not None]
    if not statements:
        raise ValueError(f"Empty {what} query")
    if len(statements) > 1:
        raise ValueError(
            f"The visual editor shows one query, and this text has "
            f"{len(statements)} statements. Convert them one at a time."
        )
    return statements[0]


# --- Routes ---


def _normalize_base_url(url: str) -> str:
    """Normalize a base URL (no trailing slash)."""
    return url.strip().rstrip("/")


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    """Render the playground interface."""
    import time

    template_path = TEMPLATES_DIR / "index.html"
    if template_path.exists():
        content = template_path.read_text()

        # Add cache-busting query param to static files for development
        # This forces Safari (and other aggressive cachers) to fetch fresh copies
        cache_buster = f"?v={int(time.time())}"
        content = content.replace('.css">', f'.css{cache_buster}">')
        content = content.replace('.js">', f'.js{cache_buster}">')
        content = content.replace(".js'></script>", f".js{cache_buster}'></script>")

        docs_url = _normalize_base_url(
            os.environ.get("DOCS_URL", "https://analyticsql.com")
        )
        playground_url = _normalize_base_url(
            os.environ.get("PLAYGROUND_URL", "https://play.analyticsql.com")
        )
        content = content.replace("__DOCS_URL__", docs_url)
        content = content.replace("__PLAYGROUND_URL__", playground_url)

        # Inject examples data directly into the template
        import json

        examples_data = {
            "pipe": PIPE_EXAMPLES,
            "cohort": COHORT_EXAMPLES,
            "sampling": SAMPLING_EXAMPLES,
            "reshaping": RESHAPING_EXAMPLES,
            "column_operators": COLUMN_OPERATOR_EXAMPLES,
            "count_inference": COUNT_INFERENCE_EXAMPLES,
            "syntax_styles": SYNTAX_STYLES_EXAMPLES,
            "sql": SQL_EXAMPLES,
            "visual_asql": get_visual_asql_examples(),
        }
        examples_json = json.dumps(examples_data)

        # Escape </script> to prevent breaking HTML parser
        # Use \u003c instead of < in the closing script tag
        examples_json = examples_json.replace("</script>", r"<\/script>")
        examples_json = examples_json.replace("</Script>", r"<\/Script>")
        examples_json = examples_json.replace("</SCRIPT>", r"<\/SCRIPT>")

        # Replace the placeholder with actual data
        content = content.replace("/* EXAMPLES_DATA_PLACEHOLDER */ {}", examples_json)

        # Inject dialect options (dynamically from SQLGlot)
        from_dialects = get_dialect_options(panel="from")
        to_dialects = get_dialect_options(panel="to")
        from_options = generate_dialect_options_html(from_dialects, selected="asql")
        to_options = generate_dialect_options_html(to_dialects, selected="snowflake")
        content = content.replace("<!-- FROM_DIALECT_OPTIONS -->", from_options)
        content = content.replace("<!-- TO_DIALECT_OPTIONS -->", to_options)

        return HTMLResponse(content=content)
    return HTMLResponse(content="<h1>Template not found</h1>", status_code=500)


@app.post("/api/compile")
def api_compile(request: CompileRequest) -> dict[str, t.Any]:
    """API endpoint to compile ASQL to SQL.

    Uses asql.transpile() to apply full ASQL transforms including:
    - Spine (explicit gap-filling via spine by syntax)
    - Alias reuse (column references in same SELECT)
    - List comprehensions (dialect-specific conversion)
    - Column operators (EXCEPT expansion for non-native dialects)

    Every statement of the input is compiled; `sql` holds them all,
    separated by `;` and a blank line. `diagnostics` lists the compiler's
    warnings when there are any; a failed compile has `error`, and
    `diagnostic` when the error has a code.
    """
    if not request.asql.strip():
        return {"error": "Empty ASQL query"}
    try:
        result = asql.compile(
            request.asql,
            write=checked_dialect(request.dialect),
            pretty=True,
            schema=playground_schema(),
            **checked_settings(request.settings),
        )
    except QUERY_ERRORS as e:
        return error_response(e)
    response: dict[str, t.Any] = {"sql": join_statements(result.sql)}
    if result.diagnostics:
        response["diagnostics"] = [d.to_dict() for d in result.diagnostics]
    return response


@app.post("/api/reverse-compile")
def api_reverse_compile(request: ReverseCompileRequest) -> dict[str, t.Any]:
    """API endpoint to compile SQL to ASQL using sqlglot.transpile().

    Style settings (equality, count, coalesce, etc.) flow through dialect.settings.
    Every statement of the input is converted.
    """
    if not request.sql.strip():
        return {"error": "Empty SQL query"}
    try:
        results = transpile_sql(
            request.sql,
            read=checked_dialect(request.source_dialect) or None,
            write=ASQL(**checked_settings(request.settings)),
        )
    except RecursionError:
        # sqlglot's own parsers, too, work on the Python stack.
        return error_response(nested_too_deeply())
    except sqlglot.errors.ParseError as e:
        return error_response(e, "Parse Error", limit=500)
    except QUERY_ERRORS as e:
        return error_response(e, "Error", limit=500, query=request.sql)

    converted = join_statements(results)
    if not converted:
        return {"error": "Failed to convert SQL to ASQL"}
    return {"asql": converted}


def _set_statement(name: str, value: t.Any) -> str:
    if isinstance(value, bool):
        return f"SET {name} = {str(value).lower()};"
    if isinstance(value, str):
        return f"SET {name} = '{value}';"
    return f"SET {name} = {value};"


@app.post("/api/normalize")
def api_normalize(request: NormalizeRequest) -> dict[str, t.Any]:
    """Normalize ASQL to the generator's standard formatting.

    Every statement is printed. An inline `SET` changes what the query after
    it means, so it is printed back ahead of the query.
    """
    if not request.asql.strip():
        return {"error": "Empty ASQL query"}
    try:
        # Inline SET statements are read into this dialect instance.
        dialect = ASQL()
        defaults = dict(dialect.settings)
        statements = [
            statement.sql(dialect=dialect)
            for statement in sqlglot.parse(request.asql, dialect=dialect)
            if statement is not None
        ]
    except QUERY_ERRORS as e:
        return error_response(e, query=request.asql)

    statements = [statement for statement in statements if statement.strip()]
    if not statements:
        return {"error": "Failed to normalize ASQL"}
    changed = {
        name: value
        for name, value in dialect.settings.items()
        if defaults.get(name) != value
    }
    if changed and len(statements) > 1:
        # Where each SET stood among the queries is not recorded.
        return {
            "error": "Error: cannot normalize SET statements together with "
            "several queries; normalize one query at a time."
        }
    sets = [_set_statement(name, value) for name, value in changed.items()]
    return {"normalized": "\n".join([*sets, join_statements(statements)])}


@app.get("/api/settings-schema")
async def api_settings_schema() -> dict[str, t.Any]:
    """The settings form: every boolean or multiple-choice setting in the
    registry, with the registry's own defaults and choices."""
    return settings_schema(ASQL.REGISTRY)


@app.get("/api/examples")
async def api_examples() -> dict[str, t.Any]:
    """Get all ASQL examples organized by category."""
    return {
        "pipe": PIPE_EXAMPLES,
        "cohort": COHORT_EXAMPLES,
        "sampling": SAMPLING_EXAMPLES,
        "reshaping": RESHAPING_EXAMPLES,
        "column_operators": COLUMN_OPERATOR_EXAMPLES,
        "count_inference": COUNT_INFERENCE_EXAMPLES,
        "syntax_styles": SYNTAX_STYLES_EXAMPLES,
    }


@app.get("/api/sql-examples")
async def api_sql_examples() -> list[t.Any]:
    """API endpoint to get SQL translation examples."""
    return SQL_EXAMPLES


@app.get("/api/fivetran-examples")
async def api_fivetran_examples() -> list[t.Any]:
    """API endpoint to get Fivetran dbt examples."""
    examples: list[t.Any] = []

    # Try multiple possible paths for the examples directory
    possible_paths = [
        Path(__file__).parent.parent.parent / "examples" / "real",
        Path("examples") / "real",
        Path(os.getcwd()) / "examples" / "real",
    ]

    real_examples_dir = None
    for path in possible_paths:
        if path.exists() and path.is_dir():
            real_examples_dir = path
            break

    if not real_examples_dir or not real_examples_dir.exists():
        return examples

    sql_files = sorted(real_examples_dir.glob("dbt_*.sql"))

    for sql_file in sql_files:
        try:
            content = sql_file.read_text()

            # Skip files that are too small or contain errors
            if len(content) < 100 or "404: Not Found" in content:
                continue

            # Parse metadata from header comments
            model = None
            dialect = "snowflake"

            for line in content.split("\n")[:10]:
                if line.startswith("-- Model:"):
                    model = line.replace("-- Model:", "").strip()
                elif line.startswith("-- Dialect:"):
                    dialect = line.replace("-- Dialect:", "").strip().lower()

            # Generate title from filename
            filename = sql_file.stem
            filename_dialect = None
            for d in ["snowflake", "bigquery", "postgres", "redshift", "mysql"]:
                if filename.endswith("_" + d):
                    filename_dialect = d
                    break

            name_base = filename.replace("dbt_", "")
            if filename_dialect:
                name_base = name_base.replace("_" + filename_dialect, "")
            name_parts = name_base.split("_")

            repo = name_parts[0] if name_parts else "unknown"
            repo_display = repo.replace("_", " ").title()
            model_name = (
                " ".join(name_parts[1:])
                if len(name_parts) > 1
                else name_parts[0]
                if name_parts
                else "model"
            )
            model_name = model_name.replace("__", " ").replace("_", " ").title()

            title = f"{repo_display}: {model_name}"
            desc = f"Real query from {repo_display} dbt package"
            if model:
                desc += f" ({model})"

            final_dialect = filename_dialect or dialect
            dialect_map = {
                "snowflake": "snowflake",
                "bigquery": "bigquery",
                "postgres": "postgres",
                "redshift": "redshift",
            }
            sql_dialect = dialect_map.get(final_dialect.lower(), "snowflake")

            cleaned_content = strip_jinja_templates(content)

            examples.append(
                {
                    "title": title,
                    "desc": desc,
                    "language": sql_dialect,
                    "toLanguage": "asql",
                    "query": cleaned_content,
                }
            )
        except Exception as e:  # noqa: BLE001
            import sys

            print(f"Warning: Could not load example {sql_file}: {e}", file=sys.stderr)
            continue

    return examples


# --- Visual Editor API Endpoints ---


@app.post("/api/visual/parse")
def parse_to_visual(request: VisualParseRequest) -> dict[str, t.Any]:
    """
    Convert ASQL text to JSON representation for visual editor.

    Request body:
        {"asql": "from users where status == \"active\"",
         "schema": {...} (optional), "settings": {...} (optional)}

    Response:
        {"success": true, "query": {...}} or {"success": false, "error": "..."}

    The text is parsed as `/api/compile` parses it: against the schema (the
    request's, else the built-in playground schema) and with the settings.
    """
    asql_text = request.asql.strip()
    if not asql_text:
        return {"success": False, "error": "No ASQL query provided"}
    try:
        schema, tables = schemas_for(request.tables)
        dialect = ASQL(**checked_settings(request.settings), schema=schema)
        ast = single_statement(sqlglot.parse(asql_text, dialect=dialect), "ASQL")
        # dict() only re-types the mapping to sqlglot's invariant dict[str, object]
        # The dialect: what the generator wrote is read back with its settings.
        generator = VisualASQLGenerator(
            dialect=dialect, schema=MappingSchema(schema=dict(tables))
        )
        query_json = json.loads(generator.generate(ast))
    except ASQLSyntaxError as e:
        return error_response(e, "Syntax error", success=False)
    except QUERY_ERRORS as e:
        return error_response(e, "Parse error", query=asql_text, success=False)
    return {"success": True, "query": query_json}


@app.post("/api/visual/parse-sql")
def parse_sql_to_visual(request: VisualParseSQLRequest) -> dict[str, t.Any]:
    """
    Convert SQL from any dialect directly to JSON representation for visual editor.

    This bypasses the ASQL text step, allowing complex CTEs and window functions
    to be converted directly to visual format.

    Request body:
        {"sql": "SELECT * FROM users WHERE ...", "dialect": "snowflake",
         "schema": {...} (optional)}

    Response:
        {"success": true, "query": [...]} or {"success": false, "error": "..."}
    """
    sql_text = request.sql.strip()
    if not sql_text:
        return {"success": False, "error": "No SQL query provided"}
    try:
        _, tables = schemas_for(request.tables)
        ast = single_statement(
            sqlglot.parse(sql_text, read=checked_dialect(request.dialect) or None),
            "SQL",
        )
        generator = VisualASQLGenerator(schema=MappingSchema(schema=dict(tables)))
        query_json = json.loads(generator.generate(ast))
    except RecursionError:
        return error_response(nested_too_deeply(), success=False)
    except sqlglot.errors.ParseError as e:
        return error_response(e, "SQL Parse error", success=False)
    except QUERY_ERRORS as e:
        return error_response(e, "Error", query=sql_text, success=False)
    return {"success": True, "query": query_json}


@app.post("/api/visual/compile")
def compile_from_visual(request: VisualCompileRequest) -> dict[str, t.Any]:
    """
    Convert JSON representation from visual editor to ASQL text.

    Request body:
        {"query": {"from": {"table": "users"}, "transforms": [...]}}

    Response:
        {"success": true, "asql": "from users\\n  where ..."} or {"success": false, "error": "..."}
    """
    if not request.query:
        return {"success": False, "error": "No query provided"}
    try:
        asql_text = json_to_asql(request.query)
    except QUERY_ERRORS as e:
        return error_response(e, "Compilation error", success=False)
    return {"success": True, "asql": asql_text}


@app.post("/api/visual/transpile")
def transpile_from_visual(request: VisualTranspileRequest) -> dict[str, t.Any]:
    """
    Full transpile from visual JSON: JSON → ASQL → SQL, with column tracking.

    This is the main endpoint for the visual editor. It:
    1. Converts visual JSON to ASQL
    2. Transpiles ASQL to target SQL dialect, as `/api/compile` does: against
       the schema (the request's, else the playground's) and with the settings
    3. Enriches the visual JSON with output_columns at each step

    Request body:
        {
            "query": {"from": {"table": "orders"}, "transforms": [...]},
            "target_dialect": "duckdb",  // optional, defaults to "duckdb"
            "settings": {...},           // optional compile settings
            "schema": {...}              // optional {table: {column: type}}
        }

    Response:
        {
            "success": true,
            "asql": "from orders...",
            "sql": "SELECT * FROM orders...",
            "enriched_query": {...}  // query with output_columns populated
        }
    """
    query_json = request.query
    if not query_json:
        return {"success": False, "error": "No query provided"}
    try:
        schema, tables = schemas_for(request.tables)
        asql_text = json_to_asql(query_json)
        result = asql.compile(
            asql_text,
            read="asql",
            write=checked_dialect(request.target_dialect),
            schema=schema,
            **checked_settings(request.settings),
        )
    except ASQLSyntaxError as e:
        return error_response(e, "Syntax error", success=False)
    except QUERY_ERRORS as e:
        return error_response(e, "Transpile error", success=False)

    response: dict[str, t.Any] = {
        "success": True,
        "asql": asql_text,
        "sql": join_statements(result.sql),
        "enriched_query": enrich_query_with_columns(query_json, asql_text, tables),
    }
    if result.diagnostics:
        response["diagnostics"] = [d.to_dict() for d in result.diagnostics]
    return response


def enrich_query_with_columns(
    query_json: dict[str, t.Any] | list[t.Any], asql_text: str, schema: dict[str, t.Any]
) -> dict[str, t.Any] | list[t.Any]:
    """
    Enrich visual JSON with output_columns at each step.

    IMPORTANT: This is the source of truth for column dropdowns in the visual editor.
    The frontend UI is intentionally "dumb" - it just renders what we tell it.
    Column dropdowns show options from output_columns, populated here.

    How it works:
    1. For each pipeline, we build ASQL incrementally (FROM, then each transform)
    2. We call SQLGlot's qualify() on each partial query with the schema
    3. qualify() resolves which columns are available after each step
    4. We store these as output_columns on each transform

    If column dropdowns aren't showing options in the UI, check:
    - Is the schema correct? (PLAYGROUND_SCHEMA in playground/schema.py)
    - Is json_to_asql producing valid ASQL?
    - Is get_output_columns_for_step returning columns?
    """
    import copy

    from sqlglot.schema import MappingSchema

    from asql.column_tracking import get_output_columns_for_step
    from asql.json_schema import json_to_asql

    enriched = copy.deepcopy(query_json)

    # Convert dict schema to MappingSchema for SQLGlot
    mapping_schema = MappingSchema(schema)

    # Handle array of pipelines
    pipelines = enriched if isinstance(enriched, list) else [enriched]

    for pipeline in pipelines:
        if not pipeline.get("from", {}).get("table"):
            continue

        table_name = pipeline["from"]["table"]

        # Build ASQL incrementally and get columns at each step
        # Start with just the FROM
        partial_pipeline = {
            "name": pipeline.get("name"),
            "from": pipeline["from"],
            "transforms": [],
        }

        # Get initial columns from the FROM table
        try:
            partial_asql = json_to_asql(
                [partial_pipeline] if pipeline.get("name") else partial_pipeline
            )
            from_columns = get_output_columns_for_step(partial_asql, mapping_schema)
            pipeline["from"]["output_columns"] = from_columns
        except Exception:  # noqa: BLE001
            # If it fails, get columns directly from schema
            table_cols = schema.get(table_name, {})
            pipeline["from"]["output_columns"] = [
                {"name": col, "type": str(typ), "table": table_name}
                for col, typ in table_cols.items()
            ]

        # Now add each transform and get its output columns
        for i, transform in enumerate(pipeline.get("transforms", [])):
            partial_pipeline["transforms"] = pipeline["transforms"][: i + 1]

            try:
                partial_asql = json_to_asql(
                    [partial_pipeline] if pipeline.get("name") else partial_pipeline
                )
                columns = get_output_columns_for_step(partial_asql, mapping_schema)
                transform["output_columns"] = columns
            except Exception:  # noqa: BLE001
                # If qualification fails, inherit from previous step
                if i > 0 and pipeline["transforms"][i - 1].get("output_columns"):
                    transform["output_columns"] = pipeline["transforms"][i - 1][
                        "output_columns"
                    ].copy()
                else:
                    transform["output_columns"] = (
                        pipeline["from"].get("output_columns", []).copy()
                    )

    return enriched if isinstance(query_json, list) else pipelines[0]


@app.get("/api/visual/operations")
async def list_visual_operations() -> dict[str, t.Any]:
    """
    List available operations for the visual editor.
    Dynamically generated from ui_schema.
    """
    from asql.ui_schema import list_all_operations

    return {"operations": list_all_operations()}


@app.get("/api/visual/operations/{operation_type}/schema")
async def get_operation_schema(operation_type: str) -> dict[str, t.Any]:
    """
    Get UI schema for a specific operation type.

    Returns the schema needed to render the operation's form,
    including parameter definitions, widgets, and validation.
    """
    from asql.ui_schema import get_operation_schema

    schema = get_operation_schema(operation_type)

    if not schema:
        return {"error": f"Unknown operation type: {operation_type}"}

    return schema


@app.get("/api/visual/aggregates")
async def list_aggregate_functions() -> dict[str, t.Any]:
    """
    List all available aggregate functions for the visual editor.

    Returns aggregates with labels, descriptions, aliases, and type restrictions.
    """
    from asql.ui_schema import get_aggregate_options

    return {"aggregates": get_aggregate_options()}


@app.get("/api/visual/functions")
async def list_functions(category: str | None = None) -> dict[str, t.Any]:
    """
    List all available functions for the visual editor.

    Args:
        category: Optional filter by category (date, string, window, etc.)

    Returns functions with labels, descriptions, aliases, and metadata.
    """
    from asql.ui_schema import get_function_options

    return {"functions": get_function_options(category)}


@app.get("/api/visual/functions/categories")
async def list_function_categories() -> dict[str, t.Any]:
    """
    List function categories with their functions.

    Used for grouped dropdowns in the visual editor.
    """
    from asql.ui_schema import get_function_categories

    return {"categories": get_function_categories()}


@app.get("/api/visual/operators")
async def list_operators() -> dict[str, t.Any]:
    """
    List all available operators for the visual editor.

    Returns operators grouped by type (comparison, string, null, list, logical).
    """
    from asql.ui_schema import get_operators

    return {"operators": get_operators()}


@app.get("/api/visual/metadata")
async def get_visual_metadata() -> dict[str, t.Any]:
    """
    Get all visual editor metadata in a single call.

    Returns operators, aggregates, functions, transforms, joins, and data types.
    More efficient than multiple API calls for editor initialization.
    """
    from asql.ui_schema import get_metadata

    return get_metadata()


# --- Schema API Endpoints ---


@app.get("/api/schema")
async def api_schema() -> dict[str, t.Any]:
    """
    Get the playground schema with metadata.

    Returns all tables and columns used in playground examples,
    with type information and table metadata.
    """
    return {
        "schema": get_schema_with_metadata(),
        "tables": get_table_names(),
    }


@app.get("/api/schema/tables")
async def api_schema_tables() -> dict[str, t.Any]:
    """Get list of all table names."""
    return {"tables": get_table_names()}


@app.get("/api/schema/tables/{table_name}")
async def api_schema_table(table_name: str) -> dict[str, t.Any]:
    """Get column definitions for a specific table."""
    columns = get_columns_for_table(table_name)
    if not columns:
        return {"error": f"Unknown table: {table_name}"}
    return {"table": table_name, "columns": columns}


@app.get("/api/schema/raw")
async def api_schema_raw() -> dict[str, t.Any]:
    """
    Get raw schema in SQLGlot MappingSchema format.

    This is the format used internally for type inference.
    """
    return PLAYGROUND_SCHEMA
