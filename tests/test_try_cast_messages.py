"""What the `try_cast` error says to write on targets without one.

The suggestion must mean what the user asked for (parentheses around an
expression argument) and, on SQLite, be true of SQLite and run on it.
"""

from __future__ import annotations

import re
import sqlite3

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLDialectError


def _message(query: str, write: str) -> str:
    with pytest.raises(ASQLDialectError) as raised:
        asql.transpile(query, write=write)
    return str(raised.value)


@pytest.mark.parametrize("write", ["postgres", "mysql", "sqlite"])
def test_refusal_has_a_code_and_a_position(write: str) -> None:
    with pytest.raises(ASQLDialectError) as raised:
        asql.transpile("from t\nselect try_cast(a as int) as n", write=write)
    diagnostic = raised.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-TARGET-NO-TRY-CAST"
    assert diagnostic.message.startswith(f"{write} has no try_cast")
    assert "a::INT" in diagnostic.fix
    assert raised.value.pass_name == "try_cast"


def _suggestions(message: str) -> tuple[str, str]:
    """The plain cast and the guarded form the message quotes."""
    plain, guarded = re.findall(r"`([^`]+)`", message)[:2]
    return plain, guarded


class TestExpressionArgument:
    @pytest.mark.parametrize("write", ["postgres", "mysql", "sqlite"])
    def test_cast_covers_the_whole_argument(self, write: str) -> None:
        message = _message(
            "from t select try_cast(a + 1 as decimal(10, 2)) as b", write
        )
        plain, guarded = _suggestions(message)
        assert plain == "(a + 1)::DECIMAL(10, 2)"
        assert "(a + 1)::DECIMAL(10, 2) : null" in guarded
        assert "a + 1::" not in message
        # It compiles to a cast of the sum, not of the 1.
        sql = asql.transpile(f"from t select {plain} as b", write=write)[0]
        cast = sqlglot.parse_one(sql, read=write).find(exp.Cast)
        assert cast is not None
        assert isinstance(cast.this.unnest(), exp.Add)

    @pytest.mark.parametrize("write", ["postgres", "mysql"])
    def test_the_test_covers_the_whole_argument(self, write: str) -> None:
        message = _message("from t select try_cast(a || b as int) as n", write)
        plain, guarded = _suggestions(message)
        assert plain == "(a || b)::INT"
        assert guarded == "(a || b) matches '^-?[0-9]+$' ? (a || b)::INT : null"
        sql = asql.transpile(f"from t select {guarded} as n", write=write)[0]
        sqlglot.parse_one(sql, read=write)

    @pytest.mark.parametrize("write", ["postgres", "mysql"])
    @pytest.mark.parametrize(
        ("argument", "printed"),
        [
            ("a", "a"),
            ("t.a", "t.a"),
            ("'12'", "'12'"),
            # The rule `::` printing uses: a call needs no parentheses.
            ("lower(a)", "LOWER(a)"),
            ("f(a + 1, b)", "f(a + 1, b)"),
            ("(a + 1)", "(a + 1)"),
            ("a + 1", "(a + 1)"),
            ("-a", "(-a)"),
            ("a ?? b", "(a ?? b)"),
        ],
    )
    def test_only_an_expression_is_wrapped(
        self, write: str, argument: str, printed: str
    ) -> None:
        message = _message(f"from t select try_cast({argument} as int) as n", write)
        assert f"`{printed} matches '^-?[0-9]+$' ? " in message


class TestSQLite:
    VALUES = ("12", "-3", "abc", "12abc", "", "007", " 5", "1.5", None)

    def _run(self, expression: str) -> list[tuple[object, object]]:
        sql = asql.transpile(f"from t select a, {expression} as n", write="sqlite")[0]
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE t (a TEXT)")
        con.executemany("INSERT INTO t VALUES (?)", [(v,) for v in self.VALUES])
        return con.execute(sql).fetchall()

    def test_message_is_true_of_sqlite(self) -> None:
        message = _message("from t select try_cast(a as int) as n", "sqlite")
        assert "sqlite has no try_cast" in message
        # A SQLite cast does not fail: CAST('abc' AS INTEGER) is 0.
        assert "fails on a value" not in message
        assert "0" in message
        assert dict(self._run("a::INT"))["abc"] == 0
        assert dict(self._run("a::INT"))["12abc"] == 12

    def test_suggestions_run_on_stock_sqlite(self) -> None:
        message = _message("from t select try_cast(a as int) as n", "sqlite")
        plain, guarded = _suggestions(message)
        # Stock SQLite has no REGEXP function, which `matches` compiles to.
        assert "matches" not in message
        assert plain == "a::INT"
        self._run(plain)
        assert dict(self._run(guarded)) == {
            "12": 12,
            "-3": -3,
            "abc": None,
            "12abc": None,
            "": None,
            "007": None,
            " 5": None,
            "1.5": None,
            None: None,
        }

    def test_expression_argument_runs(self) -> None:
        message = _message("from t select try_cast(a || '1' as int) as n", "sqlite")
        _, guarded = _suggestions(message)
        rows = dict(self._run(guarded))
        assert rows["12"] == 121
        assert rows["abc"] is None

    def test_other_types_have_no_ready_test(self) -> None:
        message = _message("from t select try_cast(a as date) as d", "sqlite")
        assert "<a test that the value converts> ? a::DATE : null" in message
        assert "matches" not in message
