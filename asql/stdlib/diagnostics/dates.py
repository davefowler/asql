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
