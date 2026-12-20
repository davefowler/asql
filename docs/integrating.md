---
description: "How to use ASQL from Python, the command line and other tools: compile and transpile, schemas, settings, and patterns for dbt and BI tools."
---

# Integrating Analytic SQL

This guide shows how to integrate Analytic SQL into your applications and workflows, whether as a Python library or integrated into other tools like dbt, BI platforms, or databases.

## Using as a Python Library

### Basic Usage

The simplest way to use Analytic SQL is as a Python library:

```python
import asql

# Basic query
asql_query = """
from users
where status = "active"
group by country ( # as total_users )
order by -total_users
limit 10
"""

# transpile() returns a list of SQL strings (one per statement)
sql_list = asql.transpile(asql_query, write="postgres")
sql = sql_list[0]
print(sql)
```

### API Reference

#### `asql.compile(sql, read="asql", write="duckdb", pretty=False, schema=None, plugins=(), **kwargs)`

Compiles ASQL to SQL and returns the SQL together with the compiler's
warnings. Takes the same arguments as `transpile()`.

```python
result = asql.compile("from orders where created_at >= 7 days ago", write="bigquery")
result.sql                 # list of SQL strings, what transpile() returns
for warning in result.warnings:
    print(warning.render())  # warning[WARN-...]: message / Fix: / At: / Docs:
    warning.to_dict()        # the same as JSON-ready data
```

A warning has a `code`, a `message`, a `fix`, a `span` (line and column, when
known) and a `docs_url`. Silence one by code with
`ignore_diagnostics="WARN-..."` or `SET ignore_diagnostics = '...'`.

An error is raised, as with `transpile()`. An error that has a code carries
the same data: `error.code` and `error.diagnostic`. If you pass compiler
output to an AI agent, pass `str(error)` or `warning.render()`: both include
the fix.

See [Errors](reference/errors.md) and [Warnings](reference/warnings.md) for
every code.

#### `asql.transpile(sql, read="asql", write="duckdb", pretty=False, schema=None, **kwargs)`

Transpiles ASQL to SQL for a target dialect.

**Parameters:**
- `sql` (str): ASQL query string. Can contain multiple queries separated by semicolons.
- `read` (str, optional): Source dialect. Default: `"asql"`. Can also be `"visual_asql"` for JSON-based visual queries.
- `write` (str, optional): Target SQL dialect. Default: `"duckdb"`. Supported dialects include:
  - `duckdb` (default)
  - `postgres` / `postgresql`
  - `mysql`
  - `bigquery`
  - `snowflake`
  - `redshift`
  - `sqlite`
  - `oracle`
  - `mssql` / `sqlserver`
  - And more (see SQLGlot dialects)
- `pretty` (bool): Whether to format SQL output with indentation. Default: `False`
- `schema` (dict or Schema, optional): Schema information for column operators, join inference, etc. Pass `Schema.from_graph(load_graph("graph.yaml"))` to resolve metric names and `relationship.attribute` references; see [Metrics and Relationships](concepts/semantic-layer.md).
- `**kwargs`: Additional settings passed to the ASQL dialect (e.g., `week_start`, `infer_join_keys`)

**Returns:**
- `List[str]`: List of generated SQL strings (one per statement)

**Raises:**
- `ASQLSyntaxError`: If ASQL syntax is invalid
- `ASQLCompilationError`: If compilation fails
- `ASQLResolutionError`: If a metric or `relationship.attribute` reference can't be resolved safely against the semantic graph

**Example:**
```python
import asql

# Single query - transpile() returns a list, get first element
sql = asql.transpile("""
from users
where status == 'active'
""", write="postgres")[0]

# Query with CTE using stash as
multi_query = """
from users where status == 'active' stash as active_users
from active_users group by country ( # as total )
"""

sql = asql.transpile(multi_query, write="bigquery", pretty=True)[0]
```

#### SQL to ASQL Conversion

Convert SQL back to ASQL syntax using `asql.transpile()` with reversed dialects:

**Example:**
```python
import asql

sql = "SELECT country, COUNT(*) AS total FROM users WHERE status = 'active' GROUP BY country"
asql_query = asql.transpile(sql, read='postgres', write='asql')[0]
# Returns:
# from users where status = 'active' group by country select country, COUNT(*) AS total
```

You can also specify the source dialect for better parsing:
```python
# From BigQuery SQL
asql_query = asql.transpile(sql, read='bigquery', write='asql')[0]

# From PostgreSQL
asql_query = asql.transpile(sql, read='postgres', write='asql')[0]
```

### Error Handling

```python
import asql
from asql.errors import ASQLSyntaxError, ASQLCompilationError

try:
    sql = asql.transpile("""
from users
where invalid syntax
""", write="postgres")[0]
except ASQLSyntaxError as e:
    print(f"Syntax error: {e}")
except ASQLCompilationError as e:
    print(f"Compilation error: {e}")
```

### Advanced Usage

#### Pretty Printing

```python
sql = asql.transpile(asql_query, write="postgres", pretty=True)[0]
# Returns formatted SQL with indentation
```

#### Multiple Dialects

```python
asql_query = """
from users
group by country ( # as total )
"""

dialects = ["postgres", "bigquery", "snowflake"]
for dialect in dialects:
    sql = asql.transpile(asql_query, write=dialect)[0]
    print(f"{dialect}: {sql}")
```

#### Batch Compilation

```python
queries = [
    """
from users
where status == 'active'
""",
    """
from orders
where amount > 100
""",
    """
from products
where category == 'electronics'
"""
]

compiled = []
for query in queries:
    try:
        sql = asql.transpile(query, write="postgres")[0]
        compiled.append(sql)
    except ASQLSyntaxError as e:
        print(f"Error in query: {e}")
```

## Command Line

Installing the package installs the `asql` command (`python -m asql` is the
same thing).

```bash
asql compile query.asql --to postgres        # prints the SQL
echo "from users limit 5" | asql compile -   # reads standard input; DuckDB by default
asql check query.asql --to bigquery          # prints ok, or the error; no SQL
```

Both commands take `--to DIALECT`, `--schema FILE` (the tables, columns and
relationships: an `asql_schema.yml` file, or JSON in the form
`asql.compile(schema=...)` takes), `--plugin NAME` (repeatable) and `--json`.
`compile` alone takes `--pretty`, which indents the SQL.

The command reads `asql.config.yaml` the way a program does with
`asql.ASQLConfig.load()`: the file in the working directory, or the nearest
one above it. Its `plugins` are loaded (before any `--plugin`, which adds to
them), its `compile:` settings apply, and its `dialect` is the target when
there is no `--to`. `--config FILE` names another file; `--no-config` reads
none. A file with an unknown key, a value a setting refuses or a plugin that
cannot be loaded stops the command with exit status 2.

```yaml
# asql.config.yaml
dialect: postgres
plugins:
  - macros.asql
compile:
  week_start: sunday
```

Warnings and errors go to standard error in their [text form](reference/errors.md);
an error ends with a `Guide:` line that names `asql skill`.
With `--json` anywhere on the command line the command prints one object on
standard output instead and nothing on standard error, whatever happens (a
mistyped option included; only `--help` prints help): `ok`, `diagnostics`,
`sql` (from `compile`; `check` has no such key), and `error` when it failed,
with `diagnostic` beside it when the error has a code.

| Exit status | Meaning |
|---|---|
| 0 | The query compiles (warnings or not) |
| 1 | The query does not compile: a syntax error, a compilation error, a `SET` with a bad value, or no statement at all |
| 2 | The command could not run as given: an unknown command, option, dialect or plugin; a query, schema, plugin or config file that cannot be read (missing, a directory, not UTF-8); a schema that is not in the form of a schema; a plugin that cannot be loaded; a config file with an unknown key or a refused value |
| 70 | A fault inside ASQL, not in the query: one line that says so and asks for a report. `--debug`, or `ASQL_DEBUG=1` in the environment, adds the traceback |

`asql skill` and `asql init skills` use 0, 2 and 70 the same way.

## AI Agents

An agent writes better ASQL after reading one page about it than after reading
the whole reference. That page is generated from the compiler:

```bash
asql skill                 # the language on one page (the cheat sheet)
asql skill patterns        # worked examples: windows, spine, pivot, subqueries, fan-out
asql skill steps           # every step, with an example
asql skill functions       # every function, with an example
asql skill diagnostics     # every error and warning code, with its fix
asql skill --plugin macros.asql   # the same, with your own definitions on the page
asql init skills           # writes .claude/skills/asql/SKILL.md
```

`asql init skills` installs one short file that tells the agent to run
`asql skill` before it writes a query (`--dir DIR` for another agent's skills
directory). Nothing else is copied into the project, so nothing goes out of
date when ASQL is upgraded.

On the web, the same page is the [cheat sheet](reference/cheatsheet.md). Every
page of this site is also served as Markdown (`.md` in place of `.html`),
[`/llms.txt`](https://analyticsql.com/llms.txt) is the index for agents and
`/llms-full.txt` is the whole site in one file.

## Integration Patterns

### Integration with dbt

We're building **dbt-asql** — a native dbt integration that lets you write `.asql` model files without any wrappers.

#### dbt-asql (Coming Soon)

> ⚠️ **In Development** — Not yet published to PyPI

With dbt-asql, you can write dbt models directly in ASQL:

```asql
-- models/marts/revenue.asql
SET materialized = incremental;
SET unique_key = id;

from stg_orders
  where status = 'completed'
  where created_at > {{ start_date || @2024-01-01 }}
  {% if is_incremental() %}
    where created_at > (select max(created_at) from {{ this }})
  {% endif %}
  group by region, month(created_at) (
    sum(amount) as revenue,
    # as order_count
  )
  order by -revenue
```

**Features:**
- **No wrappers** — Use `.asql` file extension, no `{% asql %}` tags
- **Auto `ref()` detection** — Just use table names, dbt-asql finds model dependencies
- **Simplified variables** — `{{ start_date }}` instead of `{{ var('start_date') }}`
- **Native config** — `SET materialized = table;` instead of `{{ config(...) }}`

This is a dbt-asql model file, not a query for `asql.compile`: dbt-asql takes
the `SET` lines out and turns them into `{{ config(...) }}`, and renders the
Jinja, before ASQL sees the query. `materialized` and `unique_key` are dbt's
settings, not ASQL's: given to `asql.compile` as they are, they are refused
with `ERR-UNKNOWN-SETTING`.

See the [dbt-asql README](https://github.com/davefowler/asql/tree/main/integrations/dbt-asql) for more details.

#### Manual Integration Options

Until dbt-asql is released, you can integrate ASQL manually:

**Option 1: Python Pre-processing**

```python
# scripts/compile_asql.py
from pathlib import Path
import asql

def compile_asql_files():
    """Compile .asql files to .sql files for dbt."""
    for asql_file in Path("models").rglob("*.asql"):
        asql_query = asql_file.read_text()
        sql = asql.transpile(asql_query, write="postgres")[0]
        sql_file = asql_file.with_suffix(".sql")
        sql_file.write_text(sql)

if __name__ == "__main__":
    compile_asql_files()
```

Run before dbt:
```bash
python scripts/compile_asql.py && dbt run
```

**Option 2: dbt Python Model**

```python
# models/active_users.py
def model(dbt, session):
    import asql

    asql_query = """
    from users
    where status == 'active'
    group by country ( # as total_users )
    """

    sql = asql.transpile(asql_query, write=dbt.config.get('target_type', 'postgres'))[0]
    return session.sql(sql)
```

### Integration with BI Tools

#### Tableau Custom SQL

Create a wrapper that converts ASQL to SQL for Tableau:

```python
# tableau_asql_wrapper.py
import asql

def tableau_query(asql_query, dialect="postgres"):
    """Convert ASQL to SQL for Tableau Custom SQL."""
    sql = asql.transpile(asql_query, write=dialect)[0]
    return sql

# Usage in Tableau Custom SQL:
# Use Python script to generate SQL, then paste into Tableau
```

#### Looker (LookML) Integration

Create a LookML macro that uses ASQL:

```python
# looker_asql_plugin.py
import asql

def compile_asql_for_looker(asql_query, dialect):
    """Compile ASQL for Looker SQL Runner."""
    return asql.transpile(asql_query, write=dialect)[0]
```

Then use in LookML:
```lookml
sql: |
  {{ compile_asql("""
  from users
  where status == 'active'
  """) }}
```

#### Power BI Integration

Use Python script in Power BI:

```python
# powerbi_asql.py
import pandas as pd
import asql
import pyodbc

def execute_asql(asql_query, connection_string, dialect="mssql"):
    """Execute ASQL query in Power BI."""
    sql = asql.transpile(asql_query, write=dialect)[0]

    conn = pyodbc.connect(connection_string)
    df = pd.read_sql(sql, conn)
    conn.close()

    return df
```

### Integration with Databases

#### PostgreSQL Function

Create a PostgreSQL function that compiles ASQL:

```python
# postgres_asql_extension.py
import asql
import psycopg2

def create_asql_function(conn):
    """Create PostgreSQL function for ASQL compilation."""
    cursor = conn.cursor()

    # This would require a PostgreSQL extension
    # For now, use Python wrapper
    pass

# Alternative: Use PL/Python
```

#### Database Driver Wrapper

Create a database driver that accepts ASQL:

```python
# asql_driver.py
import asql
import psycopg2

class ASQLConnection:
    """Database connection that accepts ASQL queries."""

    def __init__(self, connection_string, dialect="postgres"):
        self.conn = psycopg2.connect(connection_string)
        self.dialect = dialect

    def execute(self, asql_query):
        """Execute ASQL query."""
        sql = asql.transpile(asql_query, write=self.dialect)[0]
        cursor = self.conn.cursor()
        cursor.execute(sql)
        return cursor.fetchall()

    def close(self):
        self.conn.close()

# Usage
conn = ASQLConnection("postgresql://user:pass@localhost/db")
results = conn.execute("from users where status == 'active'")
conn.close()
```

### Building Custom Integrations

#### REST API Wrapper

Create a REST API that compiles ASQL:

```python
# api.py
from flask import Flask, request, jsonify
import asql
from asql.errors import ASQLSyntaxError, ASQLCompilationError

app = Flask(__name__)

@app.route('/api/compile', methods=['POST'])
def compile_asql():
    """Compile ASQL to SQL via REST API."""
    data = request.json
    asql_query = data.get('asql')
    dialect = data.get('dialect', 'postgres')
    pretty = data.get('pretty', False)

    try:
        sql = asql.transpile(asql_query, write=dialect, pretty=pretty)[0]
        return jsonify({'sql': sql})
    except ASQLSyntaxError as e:
        return jsonify({'error': str(e)}), 400
    except ASQLCompilationError as e:
        return jsonify({'error': str(e)}), 500

if __name__ == '__main__':
    app.run(debug=True)
```

#### Command-Line Tool

Create a CLI tool:

```python
# asql_cli.py
import argparse
import sys
import asql
from asql.errors import ASQLSyntaxError

def main():
    parser = argparse.ArgumentParser(description='Compile ASQL to SQL')
    parser.add_argument('query', help='ASQL query string')
    parser.add_argument('--dialect', default='postgres', help='SQL dialect')
    parser.add_argument('--pretty', action='store_true', help='Pretty print SQL')
    parser.add_argument('--file', help='Read ASQL from file')

    args = parser.parse_args()

    if args.file:
        with open(args.file) as f:
            asql_query = f.read()
    else:
        asql_query = args.query

    try:
        sql = asql.transpile(asql_query, write=args.dialect, pretty=args.pretty)[0]
        print(sql)
    except ASQLSyntaxError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == '__main__':
    main()
```

#### Jupyter Notebook Integration

Use in Jupyter notebooks:

```python
# jupyter_asql.py
import asql
from IPython.display import display, Markdown

def asql_query(query, dialect="postgres", show_sql=True):
    """Execute ASQL query in Jupyter."""
    sql = asql.transpile(query, write=dialect, pretty=True)[0]

    if show_sql:
        display(Markdown(f"**Generated SQL:**\n```sql\n{sql}\n```"))

    return sql

# Usage in notebook
sql = asql_query("""
from users
where status == 'active'
group by country ( # as total )
""")
```

#### VS Code Extension

Create a VS Code extension that compiles ASQL:

```typescript
// extension.ts
import * as vscode from 'vscode';
import { exec } from 'child_process';

export function activate(context: vscode.ExtensionContext) {
    let compileCommand = vscode.commands.registerCommand('asql.compile', () => {
        const editor = vscode.window.activeTextEditor;
        if (!editor) return;

        const asqlQuery = editor.document.getText();
        const dialect = vscode.workspace.getConfiguration('asql').get('dialect', 'postgres');

        exec(`python -c "import asql; print(asql.transpile('''${asqlQuery}''', write='${dialect}')[0])"`,
            (error, stdout, stderr) => {
                if (error) {
                    vscode.window.showErrorMessage(`Compilation error: ${stderr}`);
                    return;
                }

                // Open new document with SQL
                vscode.workspace.openTextDocument({
                    content: stdout,
                    language: 'sql'
                }).then(doc => {
                    vscode.window.showTextDocument(doc);
                });
            });
    });

    context.subscriptions.push(compileCommand);
}
```

## Best Practices

### Error Handling

Always wrap compilation in try-except blocks:

```python
import asql
from asql.errors import ASQLSyntaxError, ASQLCompilationError

def safe_transpile(asql_query, dialect="postgres"):
    """Safely transpile ASQL with error handling."""
    try:
        return asql.transpile(asql_query, write=dialect)[0]
    except ASQLSyntaxError as e:
        # Log syntax errors
        logger.error(f"ASQL syntax error: {e}")
        raise
    except ASQLCompilationError as e:
        # Log compilation errors
        logger.error(f"ASQL compilation error: {e}")
        raise
```

### Caching Compiled Queries

Cache compiled SQL for frequently used queries:

```python
from functools import lru_cache
import asql

@lru_cache(maxsize=100)
def cached_transpile(asql_query, dialect="postgres"):
    """Cache compiled ASQL queries."""
    return asql.transpile(asql_query, write=dialect)[0]
```

### Validation

Validate ASQL before compilation:

```python
import asql
from asql.errors import ASQLSyntaxError

def validate_asql(asql_query):
    """Validate ASQL query syntax."""
    try:
        asql.transpile(asql_query, write="postgres")
        return True
    except ASQLSyntaxError:
        return False
```

### Performance Considerations

- Compile queries once and reuse SQL strings
- Use connection pooling for database integrations
- Consider caching for frequently used queries
- Batch compile multiple queries when possible

## Examples

### Complete Integration Example

Here's a complete example of integrating ASQL into a data pipeline:

```python
# data_pipeline.py
import asql
import psycopg2
from typing import List, Dict

class ASQLPipeline:
    """Data pipeline using ASQL."""

    def __init__(self, connection_string, dialect="postgres"):
        self.conn = psycopg2.connect(connection_string)
        self.dialect = dialect

    def execute_query(self, asql_query: str) -> List[Dict]:
        """Execute ASQL query and return results."""
        sql = asql.transpile(asql_query, write=self.dialect)[0]
        cursor = self.conn.cursor()
        cursor.execute(sql)

        columns = [desc[0] for desc in cursor.description]
        results = [dict(zip(columns, row)) for row in cursor.fetchall()]

        cursor.close()
        return results

    def close(self):
        """Close database connection."""
        self.conn.close()

# Usage
pipeline = ASQLPipeline("postgresql://user:pass@localhost/db")

results = pipeline.execute_query("""
from users
where status == 'active'
group by country ( # as total_users )
order by -total_users
limit 10
""")

for row in results:
    print(f"{row['country']}: {row['total_users']} users")

pipeline.close()
```

## Visual ASQL (JSON)

Visual query builders render from the `visual_asql` dialect and write back
through `asql.json_schema.json_to_asql`:

```python
import json
import sqlglot
import asql
from asql.json_schema import json_to_asql

pipelines = json.loads(
    sqlglot.transpile("from main.orders where `Last Name` like 'A%'", read="asql", write="visual_asql")[0]
)
asql_text = json_to_asql(pipelines)
```

The round trip is lossless: for any ASQL query `q` and target dialect `d`,
`asql.transpile(q, write=d)` and `asql.transpile(json_to_asql(visual(q)), write=d)`
produce the same SQL (up to parentheses and comments). `tests/test_visual_roundtrip.py`
checks this over a corpus for DuckDB, PostgreSQL and Snowflake.

**Names and expressions.** Fields that hold a *name* (`from.table`, `join.table`,
`column` nodes, aliases, dimension strings, order-by columns, aggregate
columns, `except`/`rename` columns) are raw identifiers; `json_to_asql`
backtick-quotes any that is not a plain identifier (`Last Name` → `` `Last Name` ``,
each dotted part of a table name separately). A name that arrives already
backtick-quoted is kept as written: the generator does that for a name written
in quotes that `json_to_asql` would not quote, or would split (`` `Total` ``,
`` `a.b` ``, `` `a+b` ``), since quoting decides case sensitivity on some
engines. A name written without quotes that is not a plain identifier (`$1`)
is carried as expression text. Fields that hold an *expression*
(`expression` keys, `raw` nodes) are ASQL text pasted verbatim.

**Structured nodes.** Conditions use `column`, `literal`, `binary` (comparisons,
`AND`/`OR`, arithmetic, `||`), `paren`, `unary_op`, `null_check` (`is null` /
`is not null`), `in` / `not_in`, `between`, `like` / `ilike` (with `negate`),
`matches`, the string operators (`contains`, `starts_with`, `ends_with` and their
`i` variants), `function` (with `distinct` for `count(distinct x)`) and `star`.
Transforms cover `where`, `having`, `qualify`, `join`, `select`, `extend`,
`except`, `rename`, `replace`, `group_by` (dimensions as names or
`{"expression", "alias"}`; aggregates as `{"function", "column", "alias"}` or
`{"expression", "alias"}`), `order_by` (`column` or `expression`, `direction`,
optional `nulls`), `limit` (`count` or `expression`, `percent` for
`limit 10 percent`), `offset`, `distinct`, `sample` (`size`, optional
`per`), `explode`, `pivot` and `unpivot`.

**What travels with a statement.** The first pipeline of a statement carries
`definitions` (the `def` lines in scope, as text) and `settings` (the `SET`
statements in effect, each `{"asql": "SET week_start = 'sunday'"}`, with
`after_definitions: n` when it was written after the first *n* definitions).
`json_to_asql` prints both ahead of the query. Comments are kept where the
parser keeps them: `comments` on a pipeline (printed on lines of their own
above it), on `from` and on a transform (printed at the end of its line).

**Unsupported constructs stay explicit.** Anything the visual form cannot model
is carried verbatim rather than dropped:

- `{"type": "raw", "asql": "..."}` for an expression or an order-by key
  (window functions, `CASE`, intervals, subqueries, ...)
- `{"from": {"table": "", "raw": "..."}}` for a FROM source that is not a table
- `{"raw": "..."}` on a pipeline for a whole body with no pipeline form
  (joins other than table joins, `WITH RECURSIVE`, a CTE that is a set
  operation, `DISTINCT ON`, `FETCH FIRST n ROWS WITH TIES`, ...)

The one construct with no ASQL text at all is `* REPLACE (...)` / `* RENAME (...)`
from another dialect (ASQL reads those words as its own steps, which place the
column differently): generating the JSON raises `ASQLCompilationError`.

A named pipeline becomes `stash as name`; a later pipeline that does not
continue it starts with its own `from`, which ASQL reads as a new pipeline over
the stashed CTEs.

## Next Steps

- Check out the [Language Specification](spec.md) for complete syntax reference
- See [Examples](examples.md) for more query patterns
- Review [Architecture](architecture.md) for implementation details
