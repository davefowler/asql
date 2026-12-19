"""Dates and times."""

from asql.stdlib.diagnostics import plugin

RELATIVE_DATE_TYPE_UNKNOWN = plugin.diagnostic(
    "WARN-RELATIVE-DATE-TYPE-UNKNOWN",
    title="Relative date compared with a column of unknown type on BigQuery",
    message=(
        "{column} is compared with a relative date compiled as a TIMESTAMP, and "
        "the type of {column} is not known; BigQuery rejects the query if "
        "{column} is a DATE or DATETIME"
    ),
    fix=(
        "Pass a schema that gives the type of {column}, cast it "
        "({column}::date), or write `SET relative_date_type = date;` before "
        "the query."
    ),
    doc=(
        "`7 days ago` compiles to CURRENT_TIMESTAMP minus an interval. Most "
        "databases compare that with a DATE column; BigQuery does not compare "
        "a DATE or DATETIME with a TIMESTAMP. When ASQL knows the column's "
        "type it counts from CURRENT_DATE or CURRENT_DATETIME instead. Without "
        "a type it assumes TIMESTAMP, which is right for TIMESTAMP columns and "
        "fails in BigQuery, with a type error, for the others."
    ),
)

DATEDIFF_TWO_UNITS = plugin.diagnostic(
    "ERR-DATEDIFF-TWO-UNITS",
    title="A date difference whose first and last arguments both name a unit",
    message=("`{written}` is ambiguous: both `{first}` and `{last}` name a unit"),
    fix=(
        "Write the unit as a string, last (`datediff(end, start, 'day')`) or "
        "first (`datediff('day', start, end)`), and qualify a column that is "
        "named like a unit with its table (`t.day`)."
    ),
    doc=(
        "`datediff` takes its unit last (`datediff(end, start, day)`) or "
        "first, as DuckDB and Snowflake write it (`datediff('day', start, "
        "end)`). With columns named `day` and `quarter`, `datediff(day, a, "
        "quarter)` could be either, and the two readings give different "
        "numbers. A string is always the unit and a qualified name always a "
        "column."
    ),
)

DATEDIFF_NO_UNIT = plugin.diagnostic(
    "ERR-DATEDIFF-NO-UNIT",
    title="A three-argument date difference that names no unit",
    message="`{written}` names no unit{abbreviation}",
    fix=(
        "Write the unit last (`datediff(end, start, day)`) or first "
        "(`datediff('day', start, end)`): second, minute, hour, day, week, "
        "month, quarter or year for the whole units elapsed; decade, century, "
        "millennium, millisecond, microsecond and nanosecond are left to the "
        "database."
    ),
    doc=(
        "A `datediff` with three arguments has two values and a unit. A bare "
        "word is the unit by its full name or plural (`day`, `months`); any "
        "other bare word is a column, also one that abbreviates a unit: "
        "`datediff(a, b, c)` is not a difference in centuries and "
        "`datediff(x, y, d)` not one in days, because tables do have columns "
        "called `c` and `d`. A string is a unit in any spelling the databases "
        "use (`'d'`, `'dd'`, `'days'`). `datediff(end, start)` with no unit "
        "is days."
    ),
)

QUARTERS_NOT_WHOLE_MONTHS = plugin.diagnostic(
    "ERR-QUARTERS-NOT-WHOLE-MONTHS",
    title="A number of quarters that is not a whole number of months",
    message=(
        "{number} quarters is {months} months, and a part of a month is not "
        "the same length of time on every database"
    ),
    fix=(
        "Write a number of quarters that comes to whole months (`2 quarters "
        "ago`), or the days you mean (`135 days ago`)."
    ),
    doc=(
        "`2 quarters ago` is written as an interval of 6 months, which every "
        "database has. `1.5 quarters` would be 4.5 months: PostgreSQL reads "
        "the half as 15 days, DuckDB drops it, and Trino and Oracle reject "
        "the interval. A whole number of months is the same date everywhere."
    ),
)
