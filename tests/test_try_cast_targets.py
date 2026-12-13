"""`try_cast` per target: the warehouse's own safe cast where it has one, a coded refusal where it has none."""

from __future__ import annotations

import pytest
import sqlglot

import asql
from asql.errors import ASQLDialectError


class TestTryCastTargets:
    """TRY_CAST returns NULL where CAST fails, so CAST is not a substitute."""

    WITHOUT = ("postgres", "mysql", "sqlite")

    @pytest.mark.parametrize("write", WITHOUT)
    def test_a_target_without_it_raises_with_what_to_write(self, write: str) -> None:
        with pytest.raises(ASQLDialectError) as raised:
            asql.transpile("from t select try_cast(a as int) as b", write=write)
        message = str(raised.value)
        assert f"{write} has no try_cast" in message
        assert "`a::INT`" in message
        if write == "sqlite":
            # No REGEXP on stock SQLite; see tests/test_try_cast_messages.py.
            assert "`a::INT::TEXT = a ? a::INT : null`" in message
        else:
            assert "`a matches '^-?[0-9]+$' ? a::INT : null`" in message
        # asql's own message, not sqlglot's.
        assert "cannot express part of this query" not in message

    @pytest.mark.parametrize("write", WITHOUT)
    def test_in_a_filter_too(self, write: str) -> None:
        with pytest.raises(ASQLDialectError, match="has no try_cast"):
            asql.transpile("from t where try_cast(c as date) > d", write=write)

    @pytest.mark.parametrize("write", WITHOUT)
    def test_what_the_message_says_to_write_compiles(self, write: str) -> None:
        guard = "a::INT::TEXT = a" if write == "sqlite" else "a matches '^-?[0-9]+$'"
        for fix in ("a::INT", f"{guard} ? a::INT : null"):
            sql = asql.transpile(f"from t select {fix} as b", write=write)[0]
            # SQLite's cast drops a fraction, so a REAL is rounded first.
            assert "CAST(a AS" in sql or "THEN ROUND(a) ELSE a END AS" in sql
            sqlglot.parse_one(sql, read=write)

    def test_targets_that_have_it(self) -> None:
        query = "from t select try_cast(a as int) as b"
        assert asql.transpile(query, write="duckdb")[0] == (
            "SELECT TRY_CAST(a AS INT) AS b FROM t"
        )
        assert "SAFE_CAST(a AS INT64)" in asql.transpile(query, write="bigquery")[0]
