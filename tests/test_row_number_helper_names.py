"""A column is written one way in a statement.

Where a `*` beside a row-number helper is written as its columns, the list
names columns the query may name itself (`per \\`date\\` first by -id`). The
rule: the list writes a column with the identifier the query's own reference
to it has, text and quoting, so the two cannot differ; a column the query
does not name is written by `schema_column`. On a target that reads
unquoted names in upper case, `"date"` and `"DATE"` are two columns, and a
statement that says both fails whichever the table has.

The property, over names (plain, reserved somewhere, capitals, a space),
written in the query with backticks or bare, by target: in the SQL, every
reference to a column of the table is the identical identifier.

A step after the listed one (`per ... where date is not null`) reads what the
list returns and is not asked: the list is then what it is when nothing
names the column, the schema's spelling, as the `*` it replaces returned the
database's.
"""

from __future__ import annotations

import itertools
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError

NAMES = [
    "id",
    "user_id",
    "amount",
    "group",
    "order",
    "date",
    "level",
    "user",
    "size",
    "comment",
    "number",
    "CreatedAt",
    "some col",
]
SCHEMA: dict[str, t.Any] = {"tables": {"ev": {"columns": NAMES}}}
TARGETS = ["oracle", "snowflake", "postgres", "mysql", "sqlite", "duckdb", "tsql"]
# How the query names the column, and the steps it is named in.
WRITTEN = {"backticked": "`{}`", "bare": "{}"}
QUERIES = {
    "per": "from ev per {name} first by -id",
    "per, ordered by it": "from ev per user_id first by -{name}",
    "per, filtered before": "from ev where {name} is not null per {name} first by -id",
    "per, filtered after": "from ev per user_id first by -id where {name} is not null",
    "per, in a stage": "from ev per {name} first by -id stash as firsts\n"
    "from firsts where {name} is not null",
    "distinct on": "from ev order by -id distinct on ({name})",
    "qualified": "from ev per ev.{name} first by -id",
    "not named": "from ev per user_id first by -id",
}


# The column is named by a step after the listed one only.
READ_AFTER = {"per, filtered after"}


class Case(t.NamedTuple):
    target: str
    query: str
    name: str
    written: str

    @property
    def asql(self) -> str:
        return QUERIES[self.query].format(name=WRITTEN[self.written].format(self.name))


def _cases() -> t.Iterator[Case]:
    for target, query, name, written in itertools.product(
        TARGETS, QUERIES, NAMES, WRITTEN
    ):
        if query == "not named" and (name, written) != ("id", "bare"):
            continue
        if name in ("id", "user_id") and query != "not named":
            # The queries name these bare themselves; a query that writes
            # one column two ways says so itself.
            continue
        yield Case(target, query, name, written)


CASES = list(_cases())


def _identifiers(sql: str, target: str) -> dict[str, set[tuple[str, bool]]]:
    """Each column name of the table, lower-cased → the identifiers the SQL
    writes it as, as (text, quoted)."""
    known = {name.lower() for name in NAMES}
    found: dict[str, set[tuple[str, bool]]] = {}
    tree = sqlglot.parse_one(sql, read=target)
    for node in tree.find_all(exp.Column):
        identifier = node.this
        if isinstance(identifier, exp.Identifier) and identifier.name.lower() in known:
            found.setdefault(identifier.name.lower(), set()).add(
                (identifier.name, bool(identifier.args.get("quoted")))
            )
    return found


def test_the_set_is_large_enough() -> None:
    assert len(CASES) > 800


CASE = "ERR-TARGET-STAR-COLUMN-CASE"
# The targets that read an unquoted name in upper case and list the columns
# (Snowflake reads it so too, and has QUALIFY: nothing is listed there).
RAISES_CASE = {"oracle"}


def _columns(identifiers: set[tuple[str, bool]], target: str) -> set[str]:
    """The columns `identifiers` name on `target`: a quoted one as it is,
    an unquoted one as the target reads it."""
    if target not in RAISES_CASE:
        return {text.lower() for text, _ in identifiers}
    return {text if quoted else text.upper() for text, quoted in identifiers}


@pytest.mark.parametrize("case", CASES, ids=lambda case: " | ".join(case))
def test_every_reference_to_a_column_is_the_same_identifier(case: Case) -> None:
    try:
        (sql,) = asql.transpile(case.asql, write=case.target, schema=SCHEMA)
    except ASQLError as error:
        if error.code == CASE:
            # Refused, not written two ways: a later step names, quoted, a
            # column the list has in the case an unquoted name reads.
            assert case.target in RAISES_CASE and case.query in READ_AFTER
            assert case.written == "backticked" and case.name == case.name.lower()
            return
        # A name ASQL does not read bare (`group`), or a step the target
        # has no form for: no SQL, nothing to disagree.
        if case.written == "bare" or case.target == "tsql":
            return
        raise
    found = _identifiers(sql, case.target)
    if case.query in READ_AFTER:
        (unnamed,) = asql.transpile(
            QUERIES["not named"], write=case.target, schema=SCHEMA
        )
        # The list is what it is when nothing names the column, and the
        # reader's own reference, as written or as the generator quotes a
        # reserved word, is beside it.
        its_own = {(case.name, case.written == "backticked"), (case.name, True)}
        listed = _identifiers(unnamed, case.target).get(case.name.lower(), set())
        here = found.pop(case.name.lower(), set())
        assert listed <= here and here - listed <= its_own, sql
        # Across the scopes, one column: but for a bare name in capitals on
        # a target that raises it, which names another column than the
        # schema's (`CreatedAt` is `CREATEDAT` there) whatever is listed.
        if not (case.written == "bare" and case.name != case.name.lower()):
            assert len(_columns(here, case.target)) <= 1, sql
    for name, written in found.items():
        assert len(written) == 1, (name, sorted(written), sql)


def test_the_refusal_is_reached() -> None:
    refused = [
        case
        for case in CASES
        if case.target == "oracle"
        and case.query in READ_AFTER
        and case.written == "backticked"
        and case.name == case.name.lower()
        and case.name.isidentifier()
    ]
    assert len(refused) >= 8
    for case in refused:
        with pytest.raises(ASQLError) as error:
            asql.transpile(case.asql, write="oracle", schema=SCHEMA)
        assert error.value.code == CASE, case
        assert f'"{case.name}"' in str(error.value)
        assert f'"{case.name.upper()}"' in str(error.value)


@pytest.mark.parametrize("target", ["oracle", "postgres", "mysql", "sqlite"])
def test_the_columns_are_listed_where_the_property_is_asked(target: str) -> None:
    """Or the property above would hold of a `*`."""
    (sql,) = asql.transpile(
        "from ev per `date` first by -id", write=target, schema=SCHEMA
    )
    assert "*" not in sql
    assert len(_identifiers(sql, target)) == len(NAMES)


def test_a_column_the_query_names_is_listed_as_the_query_names_it() -> None:
    (sql,) = asql.transpile(
        "from ev per `date` first by -`user_id`", write="oracle", schema=SCHEMA
    )
    written = _identifiers(sql, "oracle")
    assert written["date"] == {("date", True)}
    assert written["user_id"] == {("user_id", True)}
    (sql,) = asql.transpile(
        "from ev per date first by -user_id", write="oracle", schema=SCHEMA
    )
    written = _identifiers(sql, "oracle")
    assert written["date"] == {("date", False)}
    assert written["user_id"] == {("user_id", False)}


def test_a_column_the_query_does_not_name_is_as_an_unquoted_name_reads() -> None:
    """On a target that raises unquoted names a lower-case spelling is the
    upper-case column, quoted so that a reserved word is a name too; the
    database's own spelling cannot be known from a lower-case one there.
    Elsewhere it is the spelling, quoted."""
    (sql,) = asql.transpile(
        "from ev per user_id first by -id", write="oracle", schema=SCHEMA
    )
    written = _identifiers(sql, "oracle")
    assert written["date"] == {("DATE", True)}
    assert written["group"] == {("GROUP", True)}
    assert written["createdat"] == {("CreatedAt", True)}
    assert written["some col"] == {("some col", True)}
    (sql,) = asql.transpile(
        "from ev per user_id first by -id", write="postgres", schema=SCHEMA
    )
    written = _identifiers(sql, "postgres")
    assert written["date"] == {("date", True)}
    assert written["createdat"] == {("CreatedAt", True)}


@pytest.mark.parametrize(
    ("named", "said", "unsaid"),
    [
        # The schema's lower-case `date` is listed as an unquoted name reads.
        (
            "`date`",
            ["the schema's `date`", '"DATE"', "an unquoted name reads", '"date"'],
            [],
        ),
        # `CreatedAt` is listed as the schema spells it: nothing was raised,
        # and the schema has no `createdat`.
        (
            "`createdat`",
            ['"CreatedAt"', '"createdat"'],
            ["unquoted name reads", "the schema's", "CREATEDAT"],
        ),
    ],
)
def test_the_refusal_says_what_the_list_did(
    named: str, said: list[str], unsaid: list[str]
) -> None:
    with pytest.raises(ASQLError) as refused:
        asql.transpile(
            f"from ev per user_id first by -id where {named} is not null",
            write="oracle",
            schema=SCHEMA,
        )
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None and diagnostic.code == CASE
    for text in said:
        assert text in diagnostic.message, diagnostic.message
    for text in unsaid:
        assert text not in diagnostic.message, diagnostic.message
    # True also where the name is another table's column, or an alias.
    assert diagnostic.fix is not None
    assert "another table's column" in diagnostic.fix
