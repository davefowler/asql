"""Every function the spec names is a function a database runs.

The names are read from `docs/spec.md`: each `name(` in a table row or an
`asql` block. Each has a call here that is compiled and executed on DuckDB,
so a function the spec describes and nothing implements fails the suite,
and so does one added to the spec without a call.
"""

from __future__ import annotations

import re
from pathlib import Path

import duckdb
import pytest

import asql

SPEC = Path(__file__).parents[2] / "docs" / "spec.md"

_CALL = re.compile(r"(?<![\w.`@])([A-Za-z_][A-Za-z0-9_]*)\(")


def spec_function_names() -> set[str]:
    names: set[str] = set()
    in_asql = False
    for line in SPEC.read_text().splitlines():
        if line.startswith("```"):
            in_asql = not in_asql and line.strip() in ("```asql", "```asql-play")
            continue
        if in_asql:
            names.update(_CALL.findall(line.split("--")[0]))
        elif line.lstrip().startswith("|"):
            for span in re.findall(r"`([^`]+)`", line):
                names.update(_CALL.findall(span))
    return {name.lower() for name in names}


# Names followed by `(` in the spec that are not functions to call.
NOT_FUNCTIONS = {
    "agg": "the second word of `string agg(name, sep)`, the spaced `string_agg`",
    "unit": "a placeholder: `unit(col)` stands for `month(col)`, ...",
    "unit_since": "a placeholder for `days_since`, ...",
    "unit_until": "a placeholder for `days_until`, ...",
    "regexp_matches": "the SQL `matches` compiles to, in a table of equivalents",
    "guarantee": "planned, and marked so in its section",
    "strpos": "the SQL a text match compiles to, in the same table",
    "units": "a placeholder: `units(end - start)` stands for `days(...)`, ...",
    "rollup": "planned, and marked so in its section",
    "cube": "planned, and marked so in its section",
    "date_spine": "planned, in the table of what is not implemented",
    "series": "planned, in the same table",
    "union": "planned, in the same table",
    "safe_divide": "a `def` of the example that shows definitions",
    "tenure_years": "a `def` of an example",
}

_UNITS = ("second", "minute", "hour", "day", "week", "month", "quarter", "year")

# name → a query that calls it. `t` is the table below.
CALLS: dict[str, str] = {
    "arg_max": "from t group by g (arg_max(s, a) as v)",
    "arg_min": "from t group by g (arg_min(s, a) as v)",
    "average": "from t group by g (average(a) as v)",
    "ceil": "from t select ceil(a / 3.0)::INT as v",
    "avg": "from t group by g (avg(a) as v)",
    "coalesce": "from t select coalesce(b, a) as v",
    "first_value": (
        "from t select first_value(a) over (partition by g order by id) as v"
    ),
    "nullif": "from t select nullif(a, 5) as v",
    "concat": "from t select concat(s, '-', g) as v",
    "count": "from t group by g (count(b) as v, count(distinct a) as u)",
    "day_of_month": "from t select day_of_month(d) as v",
    "day_of_week": "from t select day_of_week(d) as v",
    "day_of_year": "from t select day_of_year(d) as v",
    "extract": "from t select extract(year from d) as v",
    "floor": "from t select floor(a / 3.0)::INT as v",
    "first": "from t group by g (first(s order by -a) as v)",
    "greatest": "from t select greatest(a, b) as v",
    "key": "from t select key(g, s) as v",
    "lag": "from t order by id select lag(a) over (order by id) as v",
    "last": "from t group by g (last(s order by a) as v)",
    "lead": "from t order by id select lead(a) over (order by id) as v",
    "length": "from t select length(s) as v",
    "lower": "from t select lower(s) as v",
    "max": "from t select max(a, b) as row_max, max(a) over () as v",
    "min": "from t select min(a, b) as row_min, min(a) over () as v",
    "month_of_year": "from t select month_of_year(d) as v",
    "next": "from t order by id select next(a) as v",
    "now": "from t where ts < now() select id",
    "prior": "from t order by id select prior(a) as v, prior(a, 2) as w",
    "quarter_of_year": "from t select quarter_of_year(d) as v",
    "replace": "from t select replace(s, 'a', 'b') as v",
    "rolling_avg": "from t order by id select rolling_avg(a, 2) as v",
    "rolling_sum": "from t order by id select rolling_sum(a, 2) as v",
    "round": "from t select round(a / 3.0, 2) as v",
    "running_avg": "from t order by id select running_avg(a) as v",
    "running_count": "from t order by id select running_count(a) as v",
    "running_sum": "from t order by id select running_sum(a) as v",
    "spine": "from t group by spine(month(d)) (sum(a) as v)",
    "split": "from t select split(s, 'a') as v",
    "string_agg": "from t group by g (string_agg(s, ', ') as v)",
    "substring": "from t select substring(s, 1, 2) as v",
    "sum": "from t group by g (sum(a) as v)",
    "total": "from t group by g (total(a) as v)",
    "trim": "from t select trim(s) as v",
    "trunc": "from t select trunc(a / 3.0)::INT as v",
    "uniq": "from t group by g (uniq(a) as v)",
    "upper": "from t select upper(s) as v",
    "week_monday": "from t select week_monday(d) as v",
    "week_of_year": "from t select week_of_year(d) as v",
    "week_sunday": "from t select week_sunday(d) as v",
    **{unit: f"from t select {unit}(ts) as v" for unit in _UNITS},
    **{f"{unit}s": f"from t select {unit}s(e - d) as v" for unit in _UNITS},
    **{
        f"{unit}s_{word}": f"from t select {unit}s_{word}(ts) as v"
        for unit in _UNITS
        for word in ("since", "until")
    },
    **{
        f"{unit}s_between": f"from t select {unit}s_between(e, d) as v"
        for unit in _UNITS
    },
}


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE t (id INT, g VARCHAR, a INT, b INT, s VARCHAR, d DATE, "
        "e DATE, ts TIMESTAMP)"
    )
    con.execute(
        "INSERT INTO t VALUES "
        "(1, 'x', 5, 9, 'banana', '2024-01-31', '2024-03-01', '2024-01-31 10:00:00'),"
        "(2, 'x', 7, NULL, ' pad ', '2024-02-29', '2025-02-28', '2024-02-29 23:59:59'),"
        "(3, 'y', NULL, 2, 'Cab', '2024-12-30', '2024-12-31', '2024-12-30 00:00:00')"
    )
    return con


def test_every_function_the_spec_names_has_a_call() -> None:
    named = spec_function_names()
    assert len(named) > 60, "the spec's functions were not found"
    missing = named - set(CALLS) - set(NOT_FUNCTIONS)
    assert not missing, f"named in docs/spec.md, with no call here: {sorted(missing)}"


def test_no_exemption_outlives_the_spec() -> None:
    assert set(NOT_FUNCTIONS) <= spec_function_names()


@pytest.mark.parametrize("name", sorted(CALLS))
def test_the_call_runs_on_duckdb(con: duckdb.DuckDBPyConnection, name: str) -> None:
    sql = asql.transpile(CALLS[name], write="duckdb")[0]
    rows = con.execute(sql).fetchall()
    assert rows, sql
