"""Functions called with arguments they cannot take, and alias reuse."""

from __future__ import annotations

CASES: dict[str, dict[str, object]] = {
    "ERR-BUCKET-USAGE": {
        "sql": "from orders select bucket(amount, [100]) as size",
    },
    "ERR-BUCKET-LABEL-COUNT": {
        "sql": "from orders select bucket(amount, [0, 10, 20], ['low']) as size",
    },
    "ERR-UNIT-OF-DIFFERENCE": {
        "sql": "from orders select days(created_at) as d",
    },
    "ERR-NOW-ARGUMENTS": {
        "sql": "from orders select now(3) as t",
    },
    "ERR-DATE-UNIT-COMPARED-WITH-NUMBER": {
        "sql": "from orders where month(created_at) = 3",
    },
    # PostgreSQL has no alias reuse of its own, so `r` would be written out
    # again, as a second call of random().
    "ERR-ALIAS-NOT-REUSABLE": {
        "sql": "from orders group by id (random() as r, r + 1 as s)",
        "write": "postgres",
    },
}
