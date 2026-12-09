"""What a target cannot express, said with what to write instead.

sqlglot's generator refuses `PIVOT` for PostgreSQL, MySQL and SQLite, and
interval arithmetic on a value of unknown type for SQLite. Its words were
passed on under `ERR-TARGET-UNSUPPORTED` ("PIVOT unsupported"; "... use
annotate_types with the source schema", which is advice for sqlglot's API)
with a fix that named nothing. Each has a code of its own and a fix that is
ASQL the target compiles.
"""

from __future__ import annotations

import pytest

import asql
from asql.core.diagnostics import Diagnostic
from asql.errors import ASQLDialectError


def _refused(query: str, target: str) -> Diagnostic:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile(query, write=target)
    assert refused.value.diagnostic is not None
    return refused.value.diagnostic


@pytest.mark.parametrize("target", ["postgres", "mysql", "sqlite"])
def test_pivot_says_to_write_an_aggregate_per_value(target: str) -> None:
    diagnostic = _refused(
        "from sales pivot sum(amount) by region values ('east', 'west')", target
    )
    assert diagnostic.code == "ERR-TARGET-NO-PIVOT"
    assert target in diagnostic.message
    assert diagnostic.fix is not None
    assert "group by" in diagnostic.fix
    assert "case when" in diagnostic.fix
    assert "Rewrite that part" not in diagnostic.fix


@pytest.mark.parametrize("target", ["postgres", "mysql", "sqlite"])
def test_the_rewrite_the_pivot_message_shows_compiles(target: str) -> None:
    (sql,) = asql.transpile(
        "from sales group by day ("
        "sum(case when region = 'east' then amount end) as east, "
        "sum(case when region = 'west' then amount end) as west)",
        write=target,
    )
    assert "CASE WHEN region = 'east' THEN amount END" in sql


@pytest.mark.parametrize(
    "query",
    [
        "from orders select order_date + 7 days as due",
        "from orders where shipped_date - 2 weeks > order_date",
    ],
)
def test_sqlite_interval_on_an_untyped_value_says_to_cast(query: str) -> None:
    diagnostic = _refused(query, "sqlite")
    assert diagnostic.code == "ERR-TARGET-INTERVAL-NEEDS-TYPE"
    assert diagnostic.fix is not None
    assert "annotate_types" not in diagnostic.message + diagnostic.fix
    assert "::date" in diagnostic.fix
    assert "::timestamp" in diagnostic.fix


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("order_date::date + 7 days", "DATE(DATE(order_date), '7 DAY')"),
        (
            "order_date::timestamp + 7 days",
            "DATETIME(DATETIME(order_date), '7 DAY')",
        ),
    ],
)
def test_the_casts_the_interval_message_shows_compile(
    written: str, expected: str
) -> None:
    (sql,) = asql.transpile(f"from orders select {written} as due", write="sqlite")
    assert expected in sql


def test_another_refusal_keeps_the_general_code() -> None:
    diagnostic = _refused("from orders sample 10%", "mysql")
    assert diagnostic.code == "ERR-TARGET-UNSUPPORTED"
