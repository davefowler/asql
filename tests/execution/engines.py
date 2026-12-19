"""One query, every database the suite can run: DuckDB, SQLite, and
PostgreSQL when `ASQL_TEST_POSTGRES_URL` names a server.

`rows_by_engine` compiles the query for each and returns what each gave,
with the differences that are a database's way of writing a value removed
(a date is its ISO text, a whole float is an integer, midnight is the date),
so the same answer compares equal.
"""

from __future__ import annotations

import datetime as dt
import decimal
import sqlite3
import typing as t

import duckdb

import asql
from asql.testing.executors import EXECUTORS, get_available_executors

# name → (column → type in DuckDB's spelling, rows)
Tables = t.Mapping[str, tuple[t.Mapping[str, str], t.Sequence[tuple[t.Any, ...]]]]
Rows = list[tuple[t.Any, ...]]

_POSTGRES_TYPES = {"DOUBLE": "DOUBLE PRECISION"}


def _value(value: t.Any) -> t.Any:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, dt.datetime):
        value = value.replace(tzinfo=None).isoformat(sep=" ")
    elif isinstance(value, dt.date):
        value = value.isoformat()
    if isinstance(value, str):
        return value.removesuffix(" 00:00:00")
    if isinstance(value, decimal.Decimal):
        value = float(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def normalized(rows: t.Iterable[t.Sequence[t.Any]], ordered: bool = False) -> Rows:
    """The rows as they compare across databases; sorted unless `ordered`."""
    out = [tuple(_value(value) for value in row) for row in rows]
    return out if ordered else sorted(out, key=repr)


def _create(execute: t.Callable[..., t.Any], tables: Tables, mark: str) -> None:
    for name, (columns, rows) in tables.items():
        spec = ", ".join(
            f"{column} {_POSTGRES_TYPES.get(kind, kind) if mark == '%s' else kind}"
            for column, kind in columns.items()
        )
        execute(f"CREATE TABLE {name} ({spec})")
        for row in rows:
            execute(
                f"INSERT INTO {name} VALUES ({', '.join([mark] * len(row))})",
                list(row),
            )


def engines() -> list[str]:
    """The databases this run reaches."""
    names = ["duckdb", "sqlite"]
    if "postgres" in get_available_executors():
        names.append("postgres")
    return names


def run_sql(engine: str, tables: Tables, sql: str) -> tuple[list[str], Rows]:
    """Column names and rows of `sql` on `engine`, over fresh `tables`."""
    if engine == "duckdb":
        con = duckdb.connect()
        _create(con.execute, tables, "?")
        cursor = con.execute(sql)
        return [d[0] for d in cursor.description], cursor.fetchall()
    if engine == "sqlite":
        lite = sqlite3.connect(":memory:")
        _create(lite.execute, tables, "?")
        found = lite.execute(sql)
        return [d[0] for d in found.description], found.fetchall()
    executor: t.Any = EXECUTORS["postgres"]()
    executor.setup()
    try:
        with executor.conn.cursor() as cur:
            _create(cur.execute, tables, "%s")
        return executor.execute_and_fetch_columns(sql)
    finally:
        executor.teardown()


def rows_by_engine(
    tables: Tables, query: str, ordered: bool = False, **settings: t.Any
) -> dict[str, Rows]:
    """What `query` returns on each database, normalized."""
    return {
        engine: normalized(
            run_sql(engine, tables, asql.transpile(query, write=engine, **settings)[0])[
                1
            ],
            ordered,
        )
        for engine in engines()
    }


def same_rows(
    tables: Tables, query: str, ordered: bool = False, **settings: t.Any
) -> Rows:
    """The rows `query` returns, which every database agrees on."""
    found = rows_by_engine(tables, query, ordered, **settings)
    first = found["duckdb"]
    assert all(rows == first for rows in found.values()), (query, found)
    return first
