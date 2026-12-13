"""`when` expressions: `is null` arms, and any expression as the base."""

from __future__ import annotations

from .fixtures import transpile


# P9 ---------------------------------------------------------------------------
def test_when_is_null() -> None:
    assert transpile("from t select when status is null then 1, otherwise 0 as z") == (
        "SELECT CASE WHEN status IS NULL THEN 1 ELSE 0 END AS z FROM t"
    )
    assert (
        transpile("from t select when status is not null then 1, otherwise 0 as z")
        == "SELECT CASE WHEN NOT status IS NULL THEN 1 ELSE 0 END AS z FROM t"
    )


def test_when_base_can_be_any_expression() -> None:
    assert transpile(
        'from t select when upper(status) is "A" then 1, is "B" then 2, otherwise 0 as z'
    ) == (
        "SELECT CASE WHEN UPPER(status) = 'A' THEN 1 WHEN UPPER(status) = 'B' THEN 2 "
        "ELSE 0 END AS z FROM t"
    )
    assert transpile('from t select when a.b is "x" then 1, otherwise 0 as z') == (
        "SELECT CASE WHEN a.b = 'x' THEN 1 ELSE 0 END AS z FROM t"
    )
