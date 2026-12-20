"""Every example of the language reference is compiled, and most are run.

`docs/spec.md` shows its examples in plain ` ```asql ` fences. Each one is
checked here, in the way the line above its fence says:

| Line above the fence | What is checked |
|---|---|
| (nothing) | each query of the block compiles and runs on DuckDB |
| `<!-- spec: whole -->` | the block is one query (a `stash as` read by a later `from`); it compiles and runs |
| `<!-- spec: expressions from T -->` | each line is an expression: `from T select <line>` compiles and runs |
| `<!-- spec: expression from T -->` | the block is one expression, checked the same way |
| `<!-- spec: compiles -->` | each query compiles; it is not run (it reads a table the spec schema lacks on purpose) |
| `<!-- spec: error CODE -->` | a deliberate error example: each query is refused with `CODE` |
| `<!-- spec: planned NAME -->` | a feature that is not implemented: `PLANNED[NAME]` says what happens today, and that is checked |

A ` ```sql ` fence under `<!-- spec: output -->` is the SQL of the `asql`
block before it, on DuckDB: the two are compared as parsed trees.

There is no list of skipped blocks. A query is run against empty DuckDB
tables shaped like the playground schema plus `SPEC_TABLES`, so a column the
example invents fails. A planned block must stand under a heading that says
"Planned", so the page tells a reader what this file tells the suite; when
the compiler starts to accept one, its test fails and the block moves back
into the section.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLError
from asql.playground.schema import PLAYGROUND_SCHEMA
from asql.schema import Schema

SPEC = Path(__file__).resolve().parents[1] / "docs" / "spec.md"

# Tables the reference's examples read that the playground does not have.
SPEC_TABLES: dict[str, dict[str, str]] = {
    "owners": {
        "id": "BIGINT",
        "name": "VARCHAR",
        "email": "VARCHAR",
        "is_active": "BOOLEAN",
    },
    "accounts": {
        "id": "BIGINT",
        "name": "VARCHAR",
        "owner_id": "BIGINT",
        "created_by_id": "BIGINT",
    },
}
# Who an account's two keys refer to: neither is named for the `users` table.
SPEC_RELATIONSHIPS = [
    {"from": "accounts.owner_id", "to": "users.id", "alias": "owner"},
    {"from": "accounts.created_by_id", "to": "users.id", "alias": "created_by"},
]
TABLES = {**PLAYGROUND_SCHEMA, **SPEC_TABLES}


@dataclass(frozen=True)
class Planned:
    """A feature the reference describes and the compiler does not have."""

    section: str
    # What a query that uses it gets today: a diagnostic code, "rejected"
    # (it compiles to SQL DuckDB refuses) or "ignored" (the first line of the
    # block changes nothing in the output).
    today: str


PLANNED = {
    "singular-table-name": Planned("2.2", "ERR-UNKNOWN-COLUMN"),
    "project": Planned("3", "ERR-UNKNOWN-STEP"),
    "string-agg-with-a-space": Planned("4.13", "ERR-UNCLOSED"),
    "running-shorthand": Planned("5.7", "ERR-UNKNOWN-COLUMN"),
    "first-without-per": Planned("5.7", "ERR-SYNTAX"),
    "auto-alias-names": Planned("5.1", "rejected"),
    "count-of-table": Planned("5.5", "ERR-UNEXPECTED-TOKEN"),
    "group-by-synonyms": Planned("6.1", "ERR-SYNTAX"),
    "natural-language-grouping": Planned("6.3", "ERR-SYNTAX"),
    "rollup-and-cube": Planned("6", "ERR-NOT-IMPLEMENTED"),
    "guarantee": Planned("6.4", "ERR-NOT-IMPLEMENTED"),
    "dot-traversal": Planned("7.5", "ERR-UNKNOWN-COLUMN"),
    "ampersand-as-and": Planned("9.2", "ERR-COMPARISON-CHAIN"),
    "if-as-where": Planned("9.3", "ERR-UNKNOWN-STEP"),
    "set-dialect": Planned("11.1", "ERR-NOT-IMPLEMENTED"),
    "stash-across-statements": Planned("11.2", "ERR-NOT-IMPLEMENTED"),
    "dynamic-pivot": Planned("13.3", "ERR-NOT-IMPLEMENTED"),
    "window-over-a-group-column": Planned("14.4", "ERR-MISSING-KEYWORD"),
    "nested-results": Planned("16", "ERR-SYNTAX"),
    "case-safe-names": Planned("18.1", "ERR-UNKNOWN-COLUMN"),
}

_FENCE = re.compile(
    r"(?:<!-- spec: (?P<mark>[^>\n]*?) -->\n)?```asql[ \t]*\n(?P<body>.*?)```",
    re.DOTALL,
)
_STARTS_A_QUERY = re.compile(r"(from|with|set|def)\b", re.IGNORECASE)
_PREAMBLE = re.compile(r"(set|def)\b", re.IGNORECASE)
_HEADING = re.compile(r"^#{2,6} .*$", re.MULTILINE)
_KINDS = ("runs", "whole", "expressions", "expression", "compiles", "error", "planned")


def _is_code(line: str) -> bool:
    return bool(line.strip()) and not line.strip().startswith("--")


def _is_body(line: str) -> bool:
    """A line of the query proper, not of the `SET`s and `def`s before it."""
    return _is_code(line) and not _PREAMBLE.match(line)


def queries(block: str) -> list[str]:
    """The queries of one fenced block: one starts at each unindented `from`,
    `with`, `set` or `def` that follows a line of a query's body."""
    found: list[list[str]] = [[]]
    for line in block.splitlines():
        if _STARTS_A_QUERY.match(line) and any(map(_is_body, found[-1])):
            found.append([])
        found[-1].append(line)
    return ["\n".join(lines) for lines in found if any(map(_is_code, lines))]


@dataclass(frozen=True)
class Example:
    name: str
    kind: str
    argument: str  # the table, the code or the planned feature's name
    query: str
    heading: str  # the nearest heading above the block


def _examples() -> list[Example]:
    text = SPEC.read_text(encoding="utf-8")
    examples = []
    for match in _FENCE.finditer(text):
        line = text.count("\n", 0, match.start("body"))
        mark = (match.group("mark") or "runs").split()
        kind, argument = mark[0], mark[-1] if len(mark) > 1 else ""
        body = match.group("body")
        if kind == "expressions":
            parts = [code for code in body.splitlines() if _is_code(code)]
            parts = [f"from {argument} select {code.strip()}" for code in parts]
        elif kind == "expression":
            parts = [f"from {argument} select\n{body}"]
        elif kind in ("whole", "planned"):
            parts = [body]
        else:
            parts = queries(body)
        headings = _HEADING.findall(text, 0, match.start())
        for number, query in enumerate(parts):
            examples.append(
                Example(
                    f"line{line}.{number}",
                    kind,
                    argument,
                    query,
                    headings[-1] if headings else "",
                )
            )
    return examples


EXAMPLES = _examples()


@pytest.fixture(scope="module")
def schema() -> Schema:
    return Schema.from_dict(
        {
            "tables": {name: {"columns": cols} for name, cols in TABLES.items()},
            "relationships": SPEC_RELATIONSHIPS,
        }
    )


def _duckdb_type(dtype: str) -> str:
    """The schema's types are sqlglot's; DuckDB spells arrays as T[]."""
    match = re.fullmatch(r"ARRAY<(.+)>", dtype)
    return f"{match.group(1)}[]" if match else dtype


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for table, columns in TABLES.items():
        cols = ", ".join(
            f'"{name}" {_duckdb_type(dtype)}' for name, dtype in columns.items()
        )
        con.sql(f'CREATE TABLE "{table}" ({cols})')
    return con


def _compile(query: str, schema: Schema) -> list[str]:
    return asql.transpile(query, write="duckdb", schema=schema, infer_join_keys=True)


def _run(statements: list[str], con: duckdb.DuckDBPyConnection) -> None:
    ran = False
    for sql in statements:
        if "SELECT" in sql.upper():  # not a comment-only statement
            con.sql(sql).fetchall()
            ran = True
    assert ran, statements


def _code(error: ASQLError) -> str:
    return error.diagnostic.code if error.diagnostic else ""


def test_every_fence_of_the_spec_is_an_example() -> None:
    text = SPEC.read_text(encoding="utf-8")
    assert len(_FENCE.findall(text)) == text.count("```asql")
    assert "```asql-play" not in text
    assert len(EXAMPLES) > 250, len(EXAMPLES)


def test_every_mark_is_one_this_file_knows() -> None:
    unknown = [e.name for e in EXAMPLES if e.kind not in _KINDS]
    needs_argument = ("expressions", "expression", "error", "planned")
    bare = [e.name for e in EXAMPLES if e.kind in needs_argument and not e.argument]
    assert (unknown, bare) == ([], [])
    marks = re.findall(
        r"<!-- spec: (?!output -->\n```sql\n).*?-->\n(?!```asql)",
        SPEC.read_text("utf-8"),
    )
    assert marks == [], "a mark stands on the line above its fence"


def test_a_block_is_split_at_each_unindented_query() -> None:
    block = (
        "-- one\nfrom users\n  where active\n\n-- two\nfrom orders\nfrom sales\n"
        "  select region\nSET week_start = 'sunday';\nfrom orders\n"
    )
    assert queries(block) == [
        "-- one\nfrom users\n  where active\n\n-- two",
        "from orders",
        "from sales\n  select region",
        "SET week_start = 'sunday';\nfrom orders",
    ]


@pytest.mark.parametrize("example", EXAMPLES, ids=[e.name for e in EXAMPLES])
def test_spec_example(
    example: Example, schema: Schema, con: duckdb.DuckDBPyConnection
) -> None:
    if example.kind == "error":
        with pytest.raises(ASQLError) as refused:
            _compile(example.query, schema)
        assert _code(refused.value) == example.argument
    elif example.kind == "compiles":
        assert _compile(example.query, schema)
    elif example.kind == "planned":
        _check_planned(example, schema, con)
    else:
        _run(_compile(example.query, schema), con)


def _check_planned(
    example: Example, schema: Schema, con: duckdb.DuckDBPyConnection
) -> None:
    assert "Planned" in example.heading, (
        f"a planned example stands under a 'Planned' heading, not {example.heading!r}"
    )
    today = PLANNED[example.argument].today
    if today == "ignored":
        first, _, rest = example.query.partition("\n")
        assert _compile(example.query, schema) == _compile(rest, schema), first
    elif today == "rejected":
        with pytest.raises(duckdb.Error):
            _run(_compile(example.query, schema), con)
    else:
        with pytest.raises(ASQLError) as refused:
            _compile(example.query, schema)
        assert _code(refused.value) == today


_OUTPUT = re.compile(
    r"```asql[ \t]*\n(?P<query>(?:(?!```).)*?)```(?P<between>(?:(?!```).)*?)"
    r"<!-- spec: output -->\n```sql\n(?P<sql>.*?)```",
    re.DOTALL,
)


def test_the_sql_shown_for_an_example_is_the_sql_it_compiles_to(
    schema: Schema,
) -> None:
    text = SPEC.read_text(encoding="utf-8")
    shown = list(_OUTPUT.finditer(text))
    assert len(shown) == text.count("<!-- spec: output -->") >= 3
    for match in shown:
        (compiled,) = _compile(match.group("query"), schema)
        assert sqlglot.parse_one(compiled, read="duckdb") == sqlglot.parse_one(
            match.group("sql"), read="duckdb"
        ), match.group("query")


def test_every_planned_feature_has_its_example_and_its_section() -> None:
    used = {e.argument for e in EXAMPLES if e.kind == "planned"}
    assert used == set(PLANNED)
    text = SPEC.read_text(encoding="utf-8")
    summary = text[text.index("## 23. Planned / not implemented") :]
    missing = [name for name in PLANNED if f"<!-- {name} -->" not in summary]
    assert missing == [], "each planned feature has a row in section 23"


def test_the_spec_names_the_version_of_the_package() -> None:
    first_lines = SPEC.read_text(encoding="utf-8")[:400]
    assert f"**Version:** {asql.__version__}\n" in first_lines
