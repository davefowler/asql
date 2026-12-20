"""`*_since` on a real PostgreSQL: whole units, not the rounded quotient.

Skipped unless `ASQL_TEST_POSTGRES_URL` names a server.
"""

from __future__ import annotations

import typing as t

import pytest

import asql
from asql.testing.executors import EXECUTORS, get_available_executors


@pytest.fixture
def postgres() -> t.Iterator[t.Any]:
    if "postgres" not in get_available_executors():
        pytest.skip("no PostgreSQL server (ASQL_TEST_POSTGRES_URL)")
    executor = EXECUTORS["postgres"]()
    executor.setup()
    yield executor
    executor.teardown()


@pytest.mark.parametrize(
    ("unit", "ago", "whole"),
    [
        ("day", "40 hours", 1),
        ("day", "49 hours", 2),
        ("hour", "100 minutes", 1),
        ("minute", "110 seconds", 1),
        ("week", "11 days", 1),
        ("week", "15 days", 2),
    ],
)
def test_since_counts_whole_units(
    postgres: t.Any, unit: str, ago: str, whole: int
) -> None:
    with postgres.conn.cursor() as cursor:
        cursor.execute(
            f"CREATE TABLE t AS SELECT LOCALTIMESTAMP - INTERVAL '{ago}' AS c"
        )
    sql = asql.transpile(f"from t select {unit}s_since(c) as n", write="postgres")[0]
    assert postgres.execute(sql) == [(whole,)]
