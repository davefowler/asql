"""What compiled SQL means, on the sqlglot the wheel resolved (`just smoke`).

The clean venv gets the newest sqlglot the pin allows, which can be newer
than the lock the test suite runs on. A sqlglot minor has changed what ASQL's
output means without breaking a signature (30.41: `first(x order by y)` on
PostgreSQL read element 0 of an array that starts at 1), so a few queries
whose meaning rests on sqlglot's generators are compared with the SQL they
have to be. Run with `python -I` so the installed wheel is what is imported.
"""

from __future__ import annotations

import sqlglot

import asql
from asql.errors import ASQLCompilationError

# (query, target, the SQL it has to mean)
MEANS = [
    # The first element of an array, at each target's own base.
    (
        "from t group by g (first(x order by y) as f)",
        "postgres",
        "SELECT g, (ARRAY_AGG(x ORDER BY y ASC))[1] AS f FROM t GROUP BY g",
    ),
    ("from t select a[0] as x", "postgres", "SELECT a[1] AS x FROM t"),
    ("from t select a[0] as x", "snowflake", "SELECT a[0] AS x FROM t"),
    # A date difference in whole days.
    (
        "from t select days_between(b, a) as n",
        "duckdb",
        "SELECT DATE_SUB('DAY', a, b) AS n FROM t",
    ),
    (
        "from t select days_between(b, a) as n",
        "bigquery",
        "SELECT DIV(TIMESTAMP_DIFF(CAST(b AS TIMESTAMP), CAST(a AS TIMESTAMP), "
        "SECOND), 86400) AS n FROM t",
    ),
    # A text match: anywhere in the text, on every target.
    (
        "from t where name contains 'x'",
        "postgres",
        "SELECT * FROM t WHERE name LIKE '%x%'",
    ),
    (
        "from t where name matches 'a.c'",
        "snowflake",
        "SELECT * FROM t WHERE REGEXP_INSTR(name, 'a.c') > 0",
    ),
    # The larger of two values, a NULL passed over.
    (
        "from t select max(a, b) as m",
        "trino",
        "SELECT GREATEST(COALESCE(a, b), COALESCE(b, a)) AS m FROM t",
    ),
]

DEEP = "(" * 400 + "a" + ")" * 400


def main() -> None:
    for query, target, wanted in MEANS:
        got = asql.transpile(query, write=target)[0]
        same = sqlglot.parse_one(got, read=target) == sqlglot.parse_one(
            wanted, read=target
        )
        assert same, f"{query!r} for {target}:\n  got    {got}\n  wanted {wanted}"
    # Read as ASQL and as SQL: sqlglot's parser runs out of stack either way.
    for query, read in (
        (f"from t select {DEEP} as y", "asql"),
        (f"SELECT {DEEP}", "duckdb"),
    ):
        code = None
        try:
            asql.transpile(query, read=read, write="postgres")
        except ASQLCompilationError as error:
            code = error.diagnostic.code if error.diagnostic else None
        assert code == "ERR-NESTED-TOO-DEEPLY", f"read={read}: {code}"
    print(f"smoke: {len(MEANS) + 2} meaning checks on sqlglot {sqlglot.__version__}")


if __name__ == "__main__":
    main()
