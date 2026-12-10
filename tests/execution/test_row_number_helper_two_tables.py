"""Two tables whose columns differ only by case, in one statement with a
row-number helper: `ev` has `CreatedAt` and `date`, `other` has `createdat`
and `Date`. PostgreSQL keeps a quoted name's case, so a column of `ev`
listed under the spelling of `other`'s is a column that does not exist.
Run on SQLite and PostgreSQL against DuckDB's columns and rows; the
property over targets is `tests/test_row_number_helper_two_relations.py`.

What each database can tell apart: PostgreSQL fails on the other table's
spelling (no such column). SQLite matches names without regard to case,
so its rows are the same either way, and nothing run on it could make
them differ; it names a result column as the list spells it, though
(`createdat` for `"createdat"`), so the comparison of column names is
what fails there. `test_sqlite_names_a_column_as_the_list_spells_it`
holds SQLite to that, since the cases depend on it.
"""

from __future__ import annotations

import sqlite3
import typing as t

import pytest

import asql
from asql.testing.executors import EXECUTORS, get_available_executors

TABLES: dict[str, tuple[list[str], list[tuple[int, ...]]]] = {
    "ev": (
        ["id", "user_id", "CreatedAt", "date"],
        [(1, 10, 5, 3), (2, 10, 7, 3), (3, 20, 2, 4), (4, 20, 9, 4), (5, 30, 1, 5)],
    ),
    "other": (
        ["id", "createdat", "Date", "x"],
        [(1, 8, 1, 2), (2, 9, 2, 4), (3, 7, 3, 5), (4, 6, 4, 4)],
    ),
}
SCHEMA: dict[str, t.Any] = {
    "tables": {name: {"columns": columns} for name, (columns, _) in TABLES.items()}
}
PER = "per user_id first by -id"
QUERIES = {
    "in (...), bare": f"from ev where id in (from other where createdat > 6 select x) {PER}",
    "in (...), backticked": f"from ev where id in (from other where `Date` > 1 select x) {PER}",
    "a correlated exists": "from ev where exists "
    f"(from other where other.x = ev.id and other.`Date` > 0) {PER}",
    "an earlier stage": "from other where createdat > 6 and `Date` > 1 select x "
    f"stash as o\nfrom ev where id in (from o) {PER}",
    "a joined table": "from ev & other on ev.id = other.x "
    "where other.createdat > 6 and other.`Date` > 0 "
    "select ev.* per ev.user_id first by -ev.id",
    "the other side of a union": f"from ev {PER} union all "
    "from other where createdat > 6 select id, x, createdat, `Date`",
    "its own columns, backticked": "from ev where `CreatedAt` > 1 "
    "per user_id first by -`date`, -id",
    "both tables' columns": "from ev where `CreatedAt` > 1 and id in "
    f"(from other where createdat > 6 select x) {PER}",
    "distinct on": "from ev where id in (from other where `Date` > 1 select x) "
    "order by -id distinct on (user_id)",
}


class Database:
    def __init__(self, dialect: str) -> None:
        self.dialect = dialect
        self.sqlite: sqlite3.Connection | None = None
        self.executor: t.Any = None
        if dialect == "sqlite":
            self.sqlite = sqlite3.connect(":memory:")
            for name, (columns, rows) in TABLES.items():
                typed = ", ".join(f'"{column}" INTEGER' for column in columns)
                self.sqlite.execute(f"CREATE TABLE {name} ({typed})")
                self.sqlite.executemany(f"INSERT INTO {name} VALUES (?, ?, ?, ?)", rows)
            return
        if dialect not in get_available_executors():
            pytest.skip("no PostgreSQL server (ASQL_TEST_POSTGRES_URL)")
        self.executor = EXECUTORS[dialect]()
        self.executor.setup()
        for name, (columns, rows) in TABLES.items():
            typed = {f'"{column}"': "INTEGER" for column in columns}
            self.executor.create_table(name, typed, rows)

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


@pytest.mark.parametrize("name", QUERIES)
def test_the_columns_and_rows_of_duckdb(
    database: Database, duck: Database, name: str
) -> None:
    query = QUERIES[name]
    (sql,) = asql.transpile(query, write=database.dialect, schema=SCHEMA)
    (reference,) = asql.transpile(query, write="duckdb", schema=SCHEMA)
    expected = duck.run(reference)
    assert expected[1], reference
    assert database.run(sql) == expected, sql


# A later step gives a projection of its own the name of one of `ev`'s
# columns and reads it back. The alias is the step's: `ev`'s column is
# listed as the schema spells it (`"CreatedAt"`; PostgreSQL has no
# `createdat`). DuckDB is not the reference here: it names a second column
# of one name in a way of its own.
READ_BACK = {
    "the next step, order by": "from ev per user_id first by -id "
    "select *, id * 2 as createdat order by createdat",
    "a later stage, where": "from ev per user_id first by -id where id > 0 "
    "select *, id * 2 as createdat where id > 1",
    "a named stash": "from ev per user_id first by -id stash as e\n"
    "from e select *, id * 2 as createdat order by createdat",
    "deduplicate": "from ev deduplicate by user_id order by -id "
    "select *, id * 2 as createdat order by createdat",
    "a quoted alias": "from ev per user_id first by -id "
    "select *, id * 2 as `Date` order by `Date`",
}


@pytest.mark.parametrize("name", READ_BACK)
def test_a_later_step_s_alias_is_not_the_spelling_of_a_column(
    database: Database, name: str
) -> None:
    (sql,) = asql.transpile(READ_BACK[name], write=database.dialect, schema=SCHEMA)
    columns, rows = database.run(sql)
    assert columns[:4] == ["id", "user_id", "CreatedAt", "date"], sql
    assert len(columns) == 5 and columns[4].lower()[:4] in ("crea", "date"), sql
    assert [(row[0], row[4]) for row in rows] == [(2, 4), (4, 8), (5, 10)], sql


def test_sqlite_names_a_column_as_the_list_spells_it() -> None:
    """What the SQLite cases above rest on: the other table's spelling in
    the list runs, returns the same rows, and is the result column's name."""
    database = Database("sqlite")
    (sql,) = asql.transpile(QUERIES["in (...), bare"], write="sqlite", schema=SCHEMA)
    assert '"CreatedAt"' in sql
    other = sql.replace('"CreatedAt"', '"createdat"')
    right, wrong = database.run(sql), database.run(other)
    database.close()
    assert right[1] == wrong[1]
    assert right[0][2] == "CreatedAt" and wrong[0][2] == "createdat"
