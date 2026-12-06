"""SQL → ASQL: SQL the ASQL generator cannot write.

`asql.compile(sql, read=<a SQL dialect>, write="asql")` prints SQL as ASQL,
so these cases use the same arguments as every other one.
"""

from __future__ import annotations


def _sql(sql: str, read: str = "duckdb") -> dict[str, object]:
    return {"sql": sql, "read": read, "write": "asql"}


CASES: dict[str, dict[str, object]] = {
    "ERR-NO-ASQL-SPELLING": _sql("SELECT * FROM t FOR UPDATE"),
    "ERR-SQL-JOIN-USING": _sql("SELECT * FROM a JOIN b ON a.x = b.x JOIN c USING (id)"),
    "ERR-SQL-JOIN-KIND": _sql("SELECT * FROM a SEMI JOIN b ON a.id = b.id"),
    "ERR-SQL-GROUPING-SETS": _sql(
        "SELECT region, SUM(x) FROM t GROUP BY ROLLUP (region)"
    ),
    "ERR-SQL-SAFE-FUNCTION": _sql("SELECT TRY_TO_NUMBER(x) FROM t", read="snowflake"),
    "ERR-SQL-DISTINCT-ON": _sql("SELECT DISTINCT ON (1) a, b FROM t ORDER BY 1"),
    "ERR-SQL-LIMIT-VARIANT": _sql("SELECT * FROM t LIMIT 10 PERCENT"),
    "ERR-ASQL-NOT-READ-BACK": _sql(
        "WITH x AS (SELECT * FROM t WHERE b = NULL) SELECT * EXCLUDE (a) FROM x"
    ),
    "ERR-SQL-ALL-SHORTHAND": _sql("SELECT * FROM t GROUP BY ALL"),
}
