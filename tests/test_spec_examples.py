"""The language reference's own examples compile.

`tests/test_docs_examples.py` compiles the runnable ` ```asql-play ` blocks;
`docs/spec.md` shows its examples in plain ` ```asql ` fences, which nothing
compiled, so an example of the reference could stop working unnoticed (the
aliased join of section 7.3 did). Here each query of each ` ```asql ` block in
the spec that reads from a playground table is compiled with the playground
schema, as the docs' own playground would compile it.

A block holds several queries: one starts at each unindented `from`, `with`
or `set`. A query that reads from a table the playground does not have is an
illustration and is not compiled. The examples known not to compile are
listed in `NOT_YET` with the reason, and fail the suite when they start to.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import asql
from asql.errors import ASQLError
from asql.playground.schema import PLAYGROUND_SCHEMA, playground_schema

SPEC = Path(__file__).resolve().parents[1] / "docs" / "spec.md"

_BLOCK = re.compile(r"```asql\s*\n(.*?)```", re.DOTALL)
_STARTS_A_QUERY = re.compile(r"(from|with|set)\b", re.IGNORECASE)
_FROM = re.compile(r"^\s*from\s+(\w+)", re.IGNORECASE | re.MULTILINE)

# A line of the example → why the example does not compile.
NOT_YET = {
    "from users & accounts on owner_id": (
        "needs a schema that lists `accounts.owner_id`; the playground has no "
        "`accounts` table"
    ),
    'if status = "open"': "the `if` spelling of `where` is not implemented",
    "first(customers) over cohort as cohort_size": (
        "`first(x) over <group column>` is not implemented"
    ),
    "first(active) over cohort as cohort_size": (
        "`first(x) over <group column>` is not implemented"
    ),
    "SELECT first_name, created_at FROM users": (
        "the block shows the generated SQL beside the query"
    ),
}


def _is_code(line: str) -> bool:
    return bool(line.strip()) and not line.strip().startswith("--")


def queries(block: str) -> list[str]:
    """The queries of one fenced block."""
    found: list[list[str]] = [[]]
    for line in block.splitlines():
        if _STARTS_A_QUERY.match(line) and any(map(_is_code, found[-1])):
            found.append([])
        found[-1].append(line)
    return ["\n".join(lines) for lines in found if any(map(_is_code, lines))]


def _examples() -> list[tuple[str, str]]:
    examples = []
    for number, block in enumerate(_BLOCK.findall(SPEC.read_text(encoding="utf-8"))):
        for part, query in enumerate(queries(block)):
            table = _FROM.search(query)
            if table and table.group(1).lower() in PLAYGROUND_SCHEMA:
                examples.append((f"spec.md#{number}.{part}", query))
    return examples


EXAMPLES = _examples()


def test_spec_examples_found() -> None:
    assert len(EXAMPLES) > 100, len(EXAMPLES)


def test_a_block_is_split_at_each_unindented_query() -> None:
    block = (
        "-- one\nfrom users\n  where active\n\n-- two\nfrom orders\nfrom sales\n"
        "  select region\n"
    )
    assert queries(block) == [
        "-- one\nfrom users\n  where active\n\n-- two",
        "from orders",
        "from sales\n  select region",
    ]


@pytest.mark.parametrize(
    ("example_id", "query"), EXAMPLES, ids=[example[0] for example in EXAMPLES]
)
def test_spec_example_compiles(example_id: str, query: str) -> None:
    reasons = [reason for line, reason in NOT_YET.items() if line in query]

    def compile_it() -> None:
        asql.transpile(query, schema=playground_schema(), infer_join_keys=True)

    if reasons:
        with pytest.raises(ASQLError):
            compile_it()
        return
    compile_it()


def test_every_listed_exception_is_still_in_the_spec() -> None:
    text = "\n".join(query for _, query in EXAMPLES)
    assert [line for line in NOT_YET if line not in text] == []
