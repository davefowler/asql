"""The row-number helper, over the steps that may need one, the names a
column may have, and the targets, with and without a schema.

The rules:

- A `*` is listed, or refused for want of a schema, only where the target
  will really add a column beside it: a QUALIFY whose condition holds a
  window, on a target without QUALIFY; a DISTINCT ON, on a target without
  one. A `qualify` on a column, or on the alias of a window the SELECT
  names, adds none and compiles as it did.
- A subquery whose columns are not returned (`exists (...)`) is not
  touched.
- A listed column is named as the schema spells it, quoted: a reserved
  word, a name with capitals and a name with a space are all columns the
  target reads.

Every query that compiles is run, and returns the columns and the rows it
returns on DuckDB.
"""

from __future__ import annotations

import sqlite3
import typing as t

import pytest

import asql
from asql.errors import ASQLDialectError
from asql.testing.executors import EXECUTORS, get_available_executors

# Names as the database has them: plain, reserved, capitals, a space.
NAMES = ["id", "user_id", "group", "CreatedAt", "some col", "order"]
ROWS = [
    (1, 10, 1, 5, 3, 9),
    (2, 10, 2, 7, 3, 8),
    (3, 10, 1, 2, 4, 7),
    (4, 20, 1, 9, 4, 6),
    (5, 20, 2, 1, 5, 5),
    (6, 30, 3, 4, 5, 4),
]
SCHEMA: dict[str, t.Any] = {"tables": {"ev": {"columns": NAMES}}}

_ROW_NUMBER = "row_number() over (partition by user_id order by -id)"

# The step, the query, and what the helper is for: "qualify" (a QUALIFY
# with a window), "distinct" (a DISTINCT ON), "named" (either, over a source
# that names its columns: listed with no schema) or None (no helper).
QUERIES: dict[str, tuple[str, str | None]] = {
    "per first by": ("from ev per user_id first by -id", "qualify"),
    "per last by": ("from ev per user_id last by id", "qualify"),
    "per, by a reserved word": (
        "from ev per `group` first by -`order`, -id",
        "qualify",
    ),
    "per, by capitals and a space": (
        "from ev per `some col` first by -`CreatedAt`, -id",
        "qualify",
    ),
    "deduplicate by": ("from ev deduplicate by user_id order by -id", "qualify"),
    "deduplicate by a reserved word": (
        "from ev deduplicate by `group` order by -id",
        "qualify",
    ),
    "sample per": ("from ev sample 5 per user_id", "qualify"),
    "sample per a name with a space": ("from ev sample 5 per `some col`", "qualify"),
    "distinct on": ("from ev order by -id distinct on (user_id)", "distinct"),
    "distinct on a reserved word": (
        "from ev order by -id distinct on (`group`)",
        "distinct",
    ),
    "qualify on a window": (f"from ev qualify {_ROW_NUMBER} = 1", "qualify"),
    "qualify on a window and a column": (
        f"from ev qualify {_ROW_NUMBER} = 1 and id > 2",
        "qualify",
    ),
    "qualify on the alias of a window": (
        f"from ev select *, {_ROW_NUMBER} as nth qualify nth = 1",
        None,
    ),
    "qualify on a column": ("from ev qualify id > 2", None),
    "qualify on a quoted column": ("from ev qualify `some col` > 3", None),
    "per in an exists": (
        "from ev where exists (from ev as e per user_id first by -id)",
        None,
    ),
    "distinct on in an exists": (
        "from ev where exists (from ev as e order by -id distinct on (user_id))",
        None,
    ),
    # A subquery that is compared with a value has one column, and the
    # helper would be a second: it is listed away, from the columns the
    # subquery's own source names, with no schema.
    "per in an in (...)": (
        "from ev where id in "
        "(from (from ev select `some col` as c) as s per c first by -c)",
        "named",
    ),
    "distinct on in an in (...)": (
        "from ev where id in "
        "(from (from ev select `some col` as c) as s order by -c distinct on (c))",
        "named",
    ),
    "per in a not in (...)": (
        "from ev where id not in "
        "(from (from ev select `some col` as c) as s per c first by -c)",
        "named",
    ),
    "per over a stage, in an in (...)": (
        "from ev select `some col` as c stash as cs\n"
        "from ev where id in (from cs per c first by -c)",
        "named",
    ),
    "a stage with per, read through a star in an in (...)": (
        "from ev select `some col` as c per c first by -c stash as firsts\n"
        "from ev where id in (from firsts)",
        "named",
    ),
    "per in a scalar subquery": (
        "from ev where id = "
        "(from (from ev select id where id = 3) as s per id first by -id)",
        "named",
    ),
    "per in a scalar subquery of the select": (
        "from ev select id, "
        "(from (from ev select id where id = 3) as s per id first by -id) as three",
        "named",
    ),
    # One side of a UNION has as many columns as the other, whoever reads
    # the union and however.
    "per in one side of a union that is read by name": (
        "from (from ev per user_id first by -id union all from ev) as u "
        "select u.id, u.`some col`",
        "qualify",
    ),
    "per in one side of a union in an exists": (
        "from ev where exists "
        "(from ev as a per user_id first by -id union all from ev as b)",
        "qualify",
    ),
    # Both sides get the helper: as many columns each, and nothing reads
    # them here, so nothing is listed and no schema is needed.
    "per in both sides of a union whose columns nothing reads": (
        "from (from ev per user_id first by -id union all "
        "from ev per `group` first by -id) as u select count(*) as n",
        None,
    ),
    "per in both sides of a union in an exists": (
        "from ev where exists (from ev as a per user_id first by -id "
        "union all from ev as b per `group` first by -id)",
        None,
    ),
    "per in both sides of a union that is returned": (
        "from ev per user_id first by -id union all from ev per `group` first by -id",
        "qualify",
    ),
    "per in a subquery read through a star": (
        "from (from ev per user_id first by -id) as latest where id > 1",
        "qualify",
    ),
    "per in a stage read through a star": (
        "from ev per `group` first by -id stash as firsts\nfrom firsts where id > 1",
        "qualify",
    ),
    "per, then named columns": (
        "from ev per user_id first by -id select id, `some col`, `group`",
        None,
    ),
}
LACKS = {"qualify": ("postgres", "sqlite"), "distinct": ("sqlite",)}
# DuckDB takes a QUALIFY only where the SELECT has a window: these are
# compared with the WHERE they are on a target without QUALIFY.
ON_DUCKDB = {
    "qualify on a column": "from ev where id > 2",
    "qualify on a quoted column": "from ev where `some col` > 3",
}


class Database:
    """A table `ev` whose columns are named as `NAMES` spells them."""

    def __init__(self, dialect: str) -> None:
        self.dialect = dialect
        self.sqlite: sqlite3.Connection | None = None
        self.executor: t.Any = None
        columns = {f'"{name}"': "INTEGER" for name in NAMES}
        if dialect == "sqlite":
            self.sqlite = sqlite3.connect(":memory:")
            self.sqlite.execute(f"CREATE TABLE ev ({', '.join(columns)})")
            self.sqlite.executemany("INSERT INTO ev VALUES (?, ?, ?, ?, ?, ?)", ROWS)
            return
        if dialect not in get_available_executors():
            pytest.skip("no PostgreSQL server (ASQL_TEST_POSTGRES_URL)")
        self.executor = EXECUTORS[dialect]()
        self.executor.setup()
        self.executor.create_table("ev", columns, ROWS)

    def run(self, sql: str) -> tuple[list[str], list[tuple[t.Any, ...]]]:
        if self.sqlite is not None:
            cursor = self.sqlite.execute(sql)
            return [each[0] for each in cursor.description], sorted(cursor.fetchall())
        columns, rows = self.executor.execute_and_fetch_columns(sql)
        return list(columns), sorted(rows)

    def close(self) -> None:
        if self.sqlite is not None:
            self.sqlite.close()
        else:
            self.executor.teardown()


@pytest.fixture(scope="module", params=["sqlite", "postgres"])
def database(request: pytest.FixtureRequest) -> t.Iterator[Database]:
    database = Database(request.param)
    yield database
    database.close()


@pytest.fixture(scope="module")
def duck() -> t.Iterator[Database]:
    database = Database("duckdb")
    yield database
    database.close()


@pytest.mark.parametrize("with_schema", [True, False], ids=["schema", "no schema"])
@pytest.mark.parametrize("name", QUERIES)
def test_the_columns_and_rows_of_duckdb_or_a_refusal_for_a_schema(
    database: Database, duck: Database, name: str, with_schema: bool
) -> None:
    query, helper = QUERIES[name]
    settings = {"schema": SCHEMA} if with_schema else {}
    needs_schema = database.dialect in LACKS.get(helper or "", ())
    if needs_schema and not with_schema:
        with pytest.raises(ASQLDialectError) as refused:
            asql.transpile(query, write=database.dialect, **settings)
        assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"
        return
    (sql,) = asql.transpile(query, write=database.dialect, **settings)
    (reference,) = asql.transpile(
        ON_DUCKDB.get(name, query), write="duckdb", **settings
    )
    expected = duck.run(reference)
    assert expected[1], reference
    assert database.run(sql) == expected, sql


@pytest.mark.parametrize("target", ["postgres", "sqlite", "mysql"])
@pytest.mark.parametrize(
    "name", [name for name, (_, helper) in QUERIES.items() if helper is None]
)
def test_a_query_that_gets_no_helper_is_compiled_as_without_this_pass(
    name: str, target: str
) -> None:
    """Nothing is listed where nothing is added: the SQL with a schema is
    the SQL without one."""
    query, _ = QUERIES[name]
    assert asql.transpile(query, write=target, schema=SCHEMA) == asql.transpile(
        query, write=target
    )


def test_a_target_that_raises_unquoted_names_gets_them_raised() -> None:
    """A column the query names is listed as the query names it (`id`,
    `user_id`: bare). One it does not name, spelled in lower case, is the
    column an unquoted name reads on Oracle, quoted: `"GROUP"`. A name the
    schema spells with capitals is that name. The property over names and
    targets is `tests/test_row_number_helper_names.py`."""
    (sql,) = asql.transpile(
        "from ev per user_id first by -id", write="oracle", schema=SCHEMA
    )
    assert sql.startswith(
        'SELECT id, user_id, "GROUP", "CreatedAt", "some col", "ORDER" FROM'
    )


def test_a_reserved_word_is_listed_as_the_query_itself_writes_it() -> None:
    r"""The query's own reference to the column (`per \`group\``) is written
    `"group"`, and the list writes the same identifier."""
    (sql,) = asql.transpile(
        "from ev per `group` first by -`order`, -id", write="oracle", schema=SCHEMA
    )
    assert 'PARTITION BY "group"' in sql
    assert '"GROUP"' not in sql and '"ORDER"' not in sql
    assert sql.count('"group"') >= 2


def test_a_schema_object_keeps_the_spelling_through_a_dict() -> None:
    from asql.schema import Schema

    again = Schema.from_dict(Schema.from_dict(SCHEMA).to_dict())
    table = again.get_table("ev")
    assert table is not None
    assert [column.spelling for column in table.columns.values()] == NAMES
    assert table.has_column("createdat")


@pytest.mark.parametrize(
    ("query", "schema"),
    [
        # A table the schema knows by name and lists no column of.
        ("from ev per user_id first by -id", {"tables": {"ev": {}}}),
        # Columns renamed by the alias: neither the schema's names nor the
        # subquery's are the columns the `*` returns.
        ("from ev as e (a, b, c, d, f, g) per a first by -b", SCHEMA),
        ("from (from ev) as e (a, b, c, d, f, g) per a first by -b", SCHEMA),
        ("from (from ev as e (a, b, c, d, f, g)) as s per a first by -b", SCHEMA),
        (
            "from ev as e (a, b, c, d, f, g) stash as s\nfrom s per a first by -b",
            SCHEMA,
        ),
        # A table of another schema is not one of two the schema lists by
        # that name. (Where it lists one `ev`, `s.ev` is that table to every
        # pass: `tests/test_relations.py`.)
        (
            "from s.ev per user_id first by -id",
            {"tables": {**SCHEMA["tables"], "old.ev": {"columns": ["id"]}}},
        ),
    ],
)
def test_what_the_columns_cannot_be_known_of_is_refused(
    query: str, schema: dict[str, t.Any]
) -> None:
    """Not written as the columns of something else, or as no columns."""
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(query, write="postgres", schema=schema)
    assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"
