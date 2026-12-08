"""`except` and `rename` after a join: a qualified name keeps its qualifier."""

from __future__ import annotations

import pytest

from asql.errors import ASQLCompilationError

from .fixtures import transpile


# P6 ---------------------------------------------------------------------------
def test_except_after_a_join_keeps_its_qualifier() -> None:
    assert transpile(
        "from users & orders on users.id = orders.user_id "
        "except users.password_hash, orders.internal_notes"
    ) == (
        "SELECT users.* EXCLUDE (password_hash), orders.* EXCLUDE (internal_notes) "
        "FROM users INNER JOIN orders ON users.id = orders.user_id"
    )


def test_rename_after_a_join_keeps_its_qualifier() -> None:
    assert transpile(
        "from users & orders on users.id = orders.user_id rename users.id as user_id"
    ) == (
        "SELECT users.* EXCLUDE (id), orders.*, users.id AS user_id "
        "FROM users INNER JOIN orders ON users.id = orders.user_id"
    )


def test_unqualified_except_after_a_join_is_an_error() -> None:
    with pytest.raises(ASQLCompilationError, match="which table"):
        transpile(
            "from users & orders on users.id = orders.user_id except password_hash"
        )
