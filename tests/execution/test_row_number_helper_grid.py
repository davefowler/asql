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
# with a window), "distinct" (a DISTINCT ON) or None (no helper).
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
    needs_schema = helper is not None and database.dialect in LACKS[helper]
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
    """`id` in a schema for Oracle is the column an unquoted `id` reads,
    `ID`; a name the schema spells with capitals is that name."""
    (sql,) = asql.transpile(
        "from ev per user_id first by -id", write="oracle", schema=SCHEMA
    )
    assert sql.startswith(
        'SELECT "ID", "USER_ID", "GROUP", "CreatedAt", "some col", "ORDER" FROM'
    )


def test_a_schema_object_keeps_the_spelling_through_a_dict() -> None:
    from asql.schema import Schema

    again = Schema.from_dict(Schema.from_dict(SCHEMA).to_dict())
    table = again.get_table("ev")
    assert table is not None
    assert [column.spelling for column in table.columns.values()] == NAMES
    assert table.has_column("createdat")
