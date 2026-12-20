# ASQL: Analytic SQL

ASQL is a language for analysts, readable top to bottom, for analytics and transformation queries, that compiles to plain SQL. A query is a FROM-first pipeline: one step per line, in the order the steps run.

## What is ASQL?

ASQL (Analytic SQL) transforms how you write SQL queries. Instead of the traditional nested, inside-out SQL syntax, ASQL lets you write queries as a pipeline of operations that flow top-to-bottom:

```asql
from orders
where status == "completed"
group by region ( sum(amount) as revenue )
order by -revenue
limit 10
```

This compiles to standard SQL (PostgreSQL, BigQuery, Snowflake, etc.). Steps that fit one `SELECT` share it; a step that reads the result of an earlier one (a filter after an aggregate, say) becomes a CTE.

**Key Benefits:**
- **Readable** - Queries flow top-to-bottom like natural thought
- **Multi-dialect** - One query compiles to PostgreSQL, BigQuery, Snowflake, Redshift, MySQL, and more
- **Debuggable** - `stash as name` names any point of the pipeline as a CTE you can inspect or reuse
- **Extensible** - `def` and Python plugins add your own functions, pipeline steps and operators; like macros, but on the parsed query instead of text ([docs](docs/learn-more/plugins.md))
- **Interactive** - Built-in playground to experiment in your browser

## Getting Started

### Prerequisites

ASQL uses [just](https://github.com/casey/just) as a command runner. Install it first:

```bash
# macOS
brew install just

# Linux
curl --proto '=https' --tlsv1.2 -sSf https://just.systems/install.sh | bash -s -- --to ~/bin

# Or via cargo
cargo install just
```

### Installation

```bash
git clone https://github.com/davefowler/asql.git
cd asql
just install
```

That's it! This creates a Python virtual environment (via [uv](https://docs.astral.sh/uv/)) and installs the Python and JS lint dependencies.

### Start Developing

```bash
just serve
```

This launches:
- **Playground**: http://localhost:8011
- **Documentation**: http://localhost:8012

## Common Commands

| Command | Description |
|---------|-------------|
| `just install` | Set up virtual environment and install all dependencies |
| `just serve` | Start docs + playground servers (hot reload enabled) |
| `just test` | Run all tests |
| `just test tests/test_compiler.py` | Run a specific test file |
| `just test -k "pattern"` | Run tests matching a pattern |
| `just lint` | Ruff, mypy, and ESLint |
| `just fix` | Apply ruff fixes and formatting |
| `just check` | Lint then test: what a PR must pass |
| `just review` | `check`, then the diff summary against `main` for a reviewer |
| `just docs-build` | Build the docs site into `site/` |
| `just smoke` | Build the wheel, install it in a clean venv, transpile a query |
| `just --list` | Show all available commands |

Conventions for contributors and coding agents live in [AGENTS.md](AGENTS.md).

## Quick Example

```python
import asql

query = """
from users
where status == "active"
group by country ( # as total_users )
order by -total_users
limit 10
"""

print(asql.transpile(query, write="postgres", pretty=True)[0])
```

**Output:**
```sql
SELECT
  country,
  COUNT(*) AS total_users
FROM users
WHERE
  status = 'active'
GROUP BY
  country
ORDER BY
  total_users DESC NULLS LAST
LIMIT 10
```

## Using ASQL with an AI agent

The package ships a one-page guide to the language for an agent to read
before it writes ASQL. It is generated from the compiler, so it matches the
version you have installed:

```bash
asql skill          # print the language on one page
asql init skills    # write .claude/skills/asql/SKILL.md, which tells an agent to run `asql skill` first
```

`asql init skills --dir DIR` writes the pointer into another skills directory.
`asql check query.asql --to duckdb` says whether a query compiles; an error
names what is wrong and what to write instead. On the web, the index for
agents is [llms.txt](https://analyticsql.com/llms.txt), and every page of the
docs is also served as Markdown (`.md` in place of `.html`). More in
[Integrating ASQL](docs/integrating.md#ai-agents).

## Language Overview

### Basic Syntax

ASQL uses a pipe syntax where operations flow from top to bottom:

```asql
from users                    -- Start with a table
where status == "active"      -- Filter rows
group by country (            -- Group and aggregate
    # as total_users          -- `#` counts rows
)
order by -total_users         -- Sort descending
limit 10                      -- Limit results
```

### Comparison Operators

- `==` - equals
- `!=` - not equals
- `<`, `>`, `<=`, `>=` - comparisons
- `is null`, `is not null` - null checks

```asql
from users where age >= 18 and email is not null
```

### Logical Operators

- `and` - logical AND
- `or` - logical OR
- `not` - logical NOT

```asql
from users where status == "active" or status == "pending"
```

### Aggregations

Supported functions:
- `#` or `count(*)` - count rows
- `sum(column)` - sum values
- `avg(column)` - average values
- `min(column)` - minimum value
- `max(column)` - maximum value

```asql
from sales group by region (
    sum(amount) as revenue,
    # as orders,
    avg(amount) as avg_order
)
```

### Sorting

- `order by column` - ascending
- `order by -column` - descending (use `-` prefix)

```asql
from users order by -total_users, name
```

### Limiting

```asql
from users limit 10
```

## Project Structure

```
asql/
├── asql/
│   ├── core/            # Plugin framework: Plugin, Registry, hooks, passes
│   ├── stdlib/          # The language, registered through the framework
│   │   ├── rewrites/    #   AST passes (auto alias, join inference, spine, ...)
│   │   └── targets/     #   passes for one target dialect
│   ├── dialect/         # sqlglot dialect: tokenizer, pipeline parser, SQL → ASQL
│   ├── visual_dialect/  # AST → Visual ASQL JSON (json_schema.py reads it back)
│   ├── playground/      # Interactive web playground (FastAPI)
│   ├── transpile.py     # asql.transpile()
│   └── schema.py        # Schema handling
├── docs/                # Documentation (MkDocs); docs/architecture.md has the layers
├── tests/               # Test suite
├── examples/            # Example queries
└── vscode-extension/    # VS Code syntax highlighting
```

See [AGENTS.md](AGENTS.md) for where each kind of change goes.

## Supported SQL Dialects

ASQL compiles to multiple SQL dialects via [SQLGlot](https://github.com/tobymao/sqlglot):

- PostgreSQL
- BigQuery
- Snowflake
- Redshift
- MySQL
- SQLite
- DuckDB
- And more

## Documentation

- [Quick Start Guide](docs/quick_start.md) - Get started in minutes
- [Examples](docs/examples.md) - Comprehensive examples with SQL output
- [Language Specification](docs/spec.md) - Complete ASQL syntax reference
- [Architecture](docs/architecture.md) - System design and implementation details

The published docs live at https://analyticsql.com. Or run `just serve` and browse them locally at http://localhost:8012.

## VS Code Extension

ASQL has a VS Code extension for syntax highlighting and snippets. See [`vscode-extension/README.md`](vscode-extension/README.md) for installation.

## Contributing

1. Fork the repo and create a feature branch
2. Write tests for new features (`just test`)
3. Ensure linting passes (`just lint`)
4. Submit a pull request

## Deployment

CI runs on GitHub Actions; the docs site is on Netlify and the hosted
playground is on Railway. See [DEPLOY.md](DEPLOY.md).

## License

ASQL is licensed under the [Apache License 2.0](LICENSE).
