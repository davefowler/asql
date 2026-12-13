"""ASQL Documentation Macros - Provides a mini-playground for ASQL code blocks.

This module is loaded by mkdocs-macros-plugin and provides:
1. A hook to process markdown and add a mini-playground to ASQL code blocks
2. Pre-compilation of ASQL to all supported SQL dialects
"""

import base64
import hashlib
import html
import json
import logging
import os
import re
import warnings

# Suppress SQLGlot warnings during compilation (they're noisy for unsupported features)
logging.getLogger("sqlglot").setLevel(logging.ERROR)


# Top 4 dialects (most commonly used, shown as tabs)
TOP_DIALECTS = ["postgres", "snowflake", "bigquery", "databricks"]

# All available dialects
ALL_DIALECTS = [
    "postgres",
    "mysql",
    "sqlite",
    "oracle",
    "tsql",
    "bigquery",
    "snowflake",
    "redshift",
    "presto",
    "trino",
    "spark",
    "hive",
    "clickhouse",
    "duckdb",
    "databricks",
]

# Dialect display names
DIALECT_NAMES = {
    "postgres": "PostgreSQL",
    "snowflake": "Snowflake",
    "bigquery": "BigQuery",
    "redshift": "Redshift",
    "mysql": "MySQL",
    "sqlite": "SQLite",
    "oracle": "Oracle",
    "tsql": "SQL Server",
    "presto": "Presto",
    "trino": "Trino",
    "spark": "Spark",
    "hive": "Hive",
    "clickhouse": "ClickHouse",
    "duckdb": "DuckDB",
    "databricks": "Databricks",
}

DEFAULT_DOCS_URL = "https://analyticsql.com"
DEFAULT_PLAYGROUND_URL = "https://play.analyticsql.com"


def _normalize_base_url(url: str) -> str:
    """Normalize a base URL (no trailing slash)."""
    return url.strip().rstrip("/")


def _runtime_config_script_tag() -> str:
    """Inject runtime config for docs JavaScript (per-page)."""
    docs_url = _normalize_base_url(os.environ.get("DOCS_URL", DEFAULT_DOCS_URL))
    playground_url = _normalize_base_url(
        os.environ.get("PLAYGROUND_URL", DEFAULT_PLAYGROUND_URL)
    )
    return (
        "<script>"
        f"window.__ASQL_DOCS_URL__ = {json.dumps(docs_url)};"
        f"window.__ASQL_PLAYGROUND_URL__ = {json.dumps(playground_url)};"
        "</script>\n"
    )


def get_dialect_name(dialect: str) -> str:
    """Get display name for a dialect."""
    return DIALECT_NAMES.get(dialect, dialect.title())


def _split_top_level_commas(text: str) -> list[str]:
    """
    Split a string on commas that are not nested in parentheses.
    This is a small heuristic formatter for docs readability (not a parser).
    """
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)

        if ch == "," and depth == 0:
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
            continue

        buf.append(ch)

    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)

    return parts


def _format_paren_list_block(prefix: str, inner: str, indent: str) -> str:
    items = _split_top_level_commas(inner)
    if len(items) <= 1:
        return f"{prefix}({inner.strip()})"

    formatted_lines: list[str] = []
    for idx, item in enumerate(items):
        is_last = idx == len(items) - 1
        suffix = "" if is_last else ","
        formatted_lines.append(f"{indent}{item}{suffix}")
    formatted_items = "\n".join(formatted_lines)
    return f"{prefix}(\n{formatted_items}\n)"


def format_asql_for_docs(asql_query: str) -> str:
    """
    Format ASQL for docs display (prefer short vertical lines).

    Heuristics:
    - `select (...)` → one item per line inside parens
    - `group by <keys> (...)` → keep keys, one item per line inside parens
    - leaves unknown patterns untouched
    """
    lines = asql_query.strip().splitlines()
    out: list[str] = []

    for line in lines:
        raw = line.rstrip()
        if not raw.strip():
            out.append(raw)
            continue

        leading_ws = raw[: len(raw) - len(raw.lstrip())]
        body = raw.strip()

        # select (a, b, c)
        if body.lower().startswith("select"):
            m = re.match(r"^select\s*\((.*)\)\s*$", body, flags=re.IGNORECASE)
            if m:
                inner = m.group(1)
                out.append(
                    leading_ws
                    + _format_paren_list_block("select ", inner, leading_ws + "  ")
                )
                continue

        # group by <keys> (a, b, c)
        if body.lower().startswith("group by"):
            # Require a whitespace boundary before the aggregation parens so we don't
            # accidentally treat function-call parens in the grouping keys (e.g. month(created_at))
            # as the start of the aggregation list.
            m = re.match(
                r"^group\s+by\s+(.+?)\s+\((.*)\)\s*$", body, flags=re.IGNORECASE
            )
            if m:
                keys = m.group(1).strip()
                inner = m.group(2)
                prefix = f"group by {keys} "
                out.append(
                    leading_ws
                    + _format_paren_list_block(prefix, inner, leading_ws + "  ")
                )
                continue

        out.append(raw)

    # Trim trailing blank lines introduced by formatting
    return "\n".join(out).rstrip() + "\n"


def precompile_asql_query(
    asql_query: str, skip_compilation: bool = False
) -> dict[str, str]:
    """
    Pre-compile an ASQL query to all dialects.

    Args:
        asql_query: The ASQL query to compile
        skip_compilation: If True, skip SQL compilation and only return formatted ASQL

    Returns a dict mapping dialect -> SQL string.
    """
    import io
    import sys

    import asql
    from asql.errors import ASQLDialectError
    from asql.playground.schema import playground_schema

    formatted_asql = format_asql_for_docs(asql_query)
    results = {"asql": formatted_asql}

    # Skip compilation if flag is set
    if skip_compilation:
        return results

    compilation_errors: list[str] = []

    for dialect in ALL_DIALECTS:
        try:
            # Suppress all output during compilation (SQLGlot prints warnings to stdout/stderr)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                old_stdout, old_stderr = sys.stdout, sys.stderr
                sys.stdout = sys.stderr = io.StringIO()
                try:
                    # Docs examples compile against the playground's tables, the
                    # same schema the playground compiles with.
                    sql_list = asql.transpile(
                        formatted_asql,
                        write=dialect,
                        infer_join_keys=True,
                        schema=playground_schema(),
                    )
                    sql = sql_list[0] if sql_list else ""
                finally:
                    sys.stdout, sys.stderr = old_stdout, old_stderr
            # Pretty-print for docs readability (adds newlines/indentation)
            try:
                import sqlglot

                parsed = sqlglot.parse_one(sql, dialect=dialect)
                results[dialect] = parsed.sql(dialect=dialect, pretty=True)
            except Exception:  # noqa: BLE001
                # If pretty formatting fails for any reason, fall back to raw SQL
                results[dialect] = sql
        except ASQLDialectError as e:
            # A documented limitation of this dialect: the tab says so, the
            # example still compiles everywhere else.
            results[dialect] = f"-- Not available on {dialect}: {e}"
        except Exception as e:  # noqa: BLE001
            compilation_errors.append(f"{dialect}: {e}")

    if compilation_errors:
        # Fail fast: docs build should fail if any compiled example doesn't compile.
        msg = (
            "ASQL docs example failed to compile for one or more dialects.\n"
            f"Errors: {', '.join(compilation_errors)}\n"
            "ASQL:\n"
            f"{formatted_asql}"
        )
        raise RuntimeError(msg)

    return results


def generate_mini_playground_html(
    compiled: dict[str, str], block_id: str, show_split_pane: bool = True
) -> str:
    """Generate HTML for the ASQL mini-playground (split pane + global 'to' dialect).

    Args:
        compiled: Dict mapping dialect -> SQL string
        block_id: Unique ID for this code block
        show_split_pane: If False, only show ASQL pane (no compiled SQL)
    """
    initial_asql = html.escape(compiled.get("asql", ""))

    # If split pane is disabled, return simple single-pane HTML
    if not show_split_pane:
        return f"""<div class="asql-code-block asql-mini-playground" data-block-id="{block_id}">
  <div class="asql-mp-pane asql-mp-pane-left">
    <div class="asql-mp-pane-header">
      <span class="asql-mp-pane-title">ASQL</span>
      <a href="#" onclick="openInPlayground('{block_id}'); return false;" class="asql-mp-play-button" title="Open in Playground" aria-label="Open in Playground">
        <span class="asql-mp-play-label">Playground</span>
        <span class="asql-mp-play-icon" aria-hidden="true">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>
        </span>
      </a>
    </div>
    <pre><code class="language-asql" id="asql-{block_id}">{initial_asql}</code></pre>
  </div>
</div>"""

    # Encode compiled SQL for embedding in HTML
    compiled_json = json.dumps(compiled)
    compiled_b64 = base64.b64encode(compiled_json.encode()).decode()

    # Initial content (JS will update the "to" pane based on localStorage)
    default_to_dialect = "postgres"
    initial_to_sql = html.escape(compiled.get(default_to_dialect, ""))

    # Build dropdown options for all available dialects (excluding ASQL)
    options_html = ""
    for dialect in ALL_DIALECTS:
        if dialect not in compiled:
            continue
        dialect_name = get_dialect_name(dialect)
        selected_attr = ' selected="selected"' if dialect == default_to_dialect else ""
        options_html += (
            f'<option value="{dialect}"{selected_attr}>{dialect_name}</option>\n'
        )

    playground_html = f"""<div class="asql-code-block asql-mini-playground" data-block-id="{block_id}" data-compiled="{compiled_b64}">
<div class="asql-mp-grid">
  <div class="asql-mp-pane asql-mp-pane-left">
    <div class="asql-mp-pane-header">
      <span class="asql-mp-pane-title">ASQL</span>
      <a href="#" onclick="openInPlayground('{block_id}'); return false;" class="asql-mp-play-button" title="Open in Playground" aria-label="Open in Playground">
        <span class="asql-mp-play-label">Playground</span>
        <span class="asql-mp-play-icon" aria-hidden="true">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>
        </span>
      </a>
    </div>
    <pre><code class="language-asql" id="asql-{block_id}">{initial_asql}</code></pre>
  </div>
  <div class="asql-mp-pane asql-mp-pane-right">
    <div class="asql-mp-pane-header">
      <div class="asql-mp-to-wrap" aria-label="Choose SQL dialect">
        <select class="asql-mp-to-select" data-block-id="{block_id}">
          {options_html}
        </select>
      </div>
    </div>
    <pre><code class="language-sql" id="to-{block_id}">{initial_to_sql}</code></pre>
  </div>
</div>
</div>
"""

    return playground_html


def process_asql_blocks(markdown_content: str, show_split_pane: bool = True) -> str:
    """
    Process markdown content, finding ASQL playground blocks and replacing them
    with split-pane mini-playground HTML (ASQL → compiled SQL).

    Args:
        markdown_content: The markdown content to process
        show_split_pane: If False, skip compilation and only show ASQL pane
    """
    # Pattern to match ASQL playground code blocks: ```asql-play ... ```
    #
    # We intentionally do NOT auto-compile plain ```asql fences anymore.
    # - ```asql       : syntax-highlight only (snippets, templates, reference docs)
    # - ```asql-play  : must be a runnable query; compiled and shown as mini-playground
    asql_pattern = r"```asql-play\s*\n(.*?)```"

    def replace_asql_block(match):
        asql_query = match.group(1).strip()

        # Skip if empty
        if not asql_query:
            return match.group(0)

        # Pre-compile to all dialects (skip if split pane is disabled)
        compiled = precompile_asql_query(
            asql_query, skip_compilation=not show_split_pane
        )

        # Create a unique ID for this code block
        block_id = hashlib.md5(asql_query.encode()).hexdigest()[:8]

        # Generate HTML for mini playground
        tabs_html = generate_mini_playground_html(
            compiled, block_id, show_split_pane=show_split_pane
        )

        return tabs_html

    # A fence the pattern below does not read as one (`~~~`, or four backticks
    # and more) would be shown as text, or cut short, and never compiled.
    other = re.search(r"^[ \t]*(?:~{3,}|`{4,})asql-play[^\n]*$", markdown_content, re.M)
    if other:
        raise ValueError(
            f"{other.group(0).strip()!r}: write an asql-play fence with exactly "
            "three backticks (```asql-play)"
        )

    # Replace all ASQL blocks
    processed_content = re.sub(
        asql_pattern, replace_asql_block, markdown_content, flags=re.DOTALL
    )

    # The pattern wants the fence's first line to be exactly ```asql-play: one
    # with attributes after it would be shown as text and never compiled.
    skipped = re.search(r"^[ \t]*`{3,}asql-play[^\n]*$", processed_content, re.M)
    if skipped:
        raise ValueError(
            f"{skipped.group(0).strip()!r}: an asql-play fence takes nothing "
            "after ```asql-play on its opening line"
        )

    return processed_content


# MkDocs macros plugin hooks


def define_env(env):
    """
    Define the mkdocs-macros environment.
    This is called by mkdocs-macros-plugin on startup.
    """
    # Get config for split pane toggle (check env var first, then config)
    # Env var takes precedence: ASQL_SHOW_SPLIT_PANE=true enables it
    # Default is False (split pane disabled by default)
    env_var = os.environ.get("ASQL_SHOW_SPLIT_PANE", "").lower()
    if env_var in ("true", "1", "yes", "on"):
        show_split_pane = True
    elif env_var in ("false", "0", "no", "off"):
        show_split_pane = False
    else:
        # Check mkdocs config if env var not set
        # plugins is a list, need to find the macros plugin config
        plugins = env.conf.get("plugins", [])
        macros_config = None
        for plugin in plugins:
            if isinstance(plugin, dict) and "macros" in plugin:
                macros_config = plugin["macros"]
                break
            elif plugin == "macros":
                # If macros is just a string, it has no config
                macros_config = {}
                break

        if macros_config is not None:
            show_split_pane = macros_config.get("show_split_pane", False)
        else:
            # Default to False if not configured
            show_split_pane = False

    # Store in env for use in hooks
    env.variables["asql_show_split_pane"] = show_split_pane

    @env.macro
    def asql(query: str) -> str:
        """
        Macro to render an ASQL query with dialect tabs.

        Usage in markdown:
            {{ asql("SELECT * FROM users |> WHERE active") }}
        """
        compiled = precompile_asql_query(
            query.strip(), skip_compilation=not show_split_pane
        )
        block_id = hashlib.md5(query.encode()).hexdigest()[:8]
        return generate_mini_playground_html(
            compiled, block_id, show_split_pane=show_split_pane
        )

    @env.macro
    def dialect_name(dialect: str) -> str:
        """Get display name for a dialect."""
        return get_dialect_name(dialect)

    @env.macro
    def playground_url() -> str:
        """Get the configured playground base URL."""
        return _normalize_base_url(
            os.environ.get("PLAYGROUND_URL", DEFAULT_PLAYGROUND_URL)
        )

    @env.macro
    def docs_url() -> str:
        """Get the configured docs base URL."""
        return _normalize_base_url(os.environ.get("DOCS_URL", DEFAULT_DOCS_URL))


_DIAGNOSTICS_MARKER = re.compile(r"<!-- asql:diagnostics (error|warning) -->")


def insert_diagnostics_reference(markdown_content: str) -> str:
    """Replace `<!-- asql:diagnostics error -->` (or `warning`) with every
    declared code of that level, from the registry: `docs/reference/errors.md`
    and `warnings.md` hold only the marker."""
    if "asql:diagnostics" not in markdown_content:
        return markdown_content
    from asql.core.diagnostics import render_reference
    from asql.stdlib import REGISTRY

    return _DIAGNOSTICS_MARKER.sub(
        lambda match: render_reference(REGISTRY.diagnostics.values(), match.group(1)),
        markdown_content,
    )


_SKILL_MARKER = re.compile(r"<!-- asql:skill (\w+) -->")


def insert_skill(markdown_content: str) -> str:
    """Replace `<!-- asql:skill asql -->` with that page of the generated
    skill (`asql/skills`), without its front matter and its title: the page
    that holds the marker has its own."""
    if "asql:skill" not in markdown_content:
        return markdown_content
    from asql import skills

    def page(match: re.Match) -> str:
        try:
            body = skills.body(match.group(1))
        except skills.SkillError:
            return match.group(0)  # no such page: reported by expand_markers
        return re.sub(r"\A# .*\n+", "", body).rstrip()

    return _SKILL_MARKER.sub(page, markdown_content)


_REFERENCE_MARKER = re.compile(r"<!-- asql:(functions|operators|steps)(?: (\w+))? -->")


def insert_reference_tables(markdown_content: str) -> str:
    """Replace `<!-- asql:functions -->`, `<!-- asql:steps -->` and
    `<!-- asql:operators infix -->` (or `prefix`) with the table of everything
    of that kind in the registry: name, one-line description and example, as
    written on the registration (`doc=`, `example=`)."""
    if "<!-- asql:" not in markdown_content:
        return markdown_content
    from asql import skills

    def table(match: re.Match) -> str:
        try:
            return skills.reference_table(match.group(1), match.group(2) or "")
        except skills.SkillError:
            return match.group(0)  # no such table: reported by expand_markers

    return _REFERENCE_MARKER.sub(table, markdown_content)


# A marker stands on a line of its own; whatever is still there after the
# known ones are filled in was misspelt, and would silently leave a table out.
_ANY_MARKER = re.compile(r"^[ \t]*<!--\s*asql:.*?-->[ \t]*$", re.MULTILINE)


def expand_markers(markdown_content: str) -> str:
    """Fill in every `<!-- asql:... -->` marker: the parts of a page that are
    generated from the registry. Also used by the hook that publishes the
    pages as Markdown (`scripts/mkdocs_agent_markdown.py`)."""
    markdown_content = insert_diagnostics_reference(markdown_content)
    markdown_content = insert_reference_tables(markdown_content)
    markdown_content = insert_skill(markdown_content)
    left = _ANY_MARKER.search(markdown_content)
    if left:
        raise ValueError(
            f"unknown marker {left.group(0).strip()}: the markers are "
            "<!-- asql:functions -->, <!-- asql:steps -->, "
            "<!-- asql:operators infix -->, <!-- asql:operators prefix -->, "
            "<!-- asql:diagnostics error -->, <!-- asql:diagnostics warning --> "
            "and <!-- asql:skill NAME -->"
        )
    return markdown_content


def on_pre_page_macros(env) -> None:
    """
    Hook called by mkdocs-macros-plugin before macro rendering.
    This automatically converts ```asql-play blocks to the mini-playground.
    """
    # Access the markdown content and process it
    if hasattr(env, "markdown") and env.markdown:
        playground_url = _normalize_base_url(
            os.environ.get("PLAYGROUND_URL", DEFAULT_PLAYGROUND_URL)
        )

        # Make markdown links environment-aware (so mkdocs serve can point at localhost).
        env.markdown = env.markdown.replace(DEFAULT_PLAYGROUND_URL, playground_url)

        env.markdown = expand_markers(env.markdown)

        # Provide runtime config for docs/static/docs.js
        env.markdown = _runtime_config_script_tag() + env.markdown

        # Get split pane setting from env variables (set in define_env)
        show_split_pane = env.variables.get("asql_show_split_pane", True)

        try:
            env.markdown = process_asql_blocks(
                env.markdown, show_split_pane=show_split_pane
            )
        except Exception as e:
            page = getattr(env, "page", None)
            page_file = getattr(page, "file", None) if page is not None else None
            src_path = (
                getattr(page_file, "src_path", None) if page_file is not None else None
            )
            page_hint = f" (page: {src_path})" if src_path else ""
            raise RuntimeError(f"{e}{page_hint}") from e
