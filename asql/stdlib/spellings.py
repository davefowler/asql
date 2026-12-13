"""How ASQL prints sqlglot nodes back as ASQL, where the default would mislead.

ASQL's `month(x)` truncates, so sqlglot's extraction nodes must not print as
`MONTH(x)`, and a truncation prints as the unit function that was written.
The printers themselves are in `asql/dialect/generator.py`.
"""

from __future__ import annotations

from sqlglot import exp

from asql.core import Plugin
from asql.dialect.generator import (
    EXTRACTION_SPELLINGS,
    extraction_sql,
    paren_sql,
    trunc_sql,
)

plugin = Plugin("asql.spellings")

# `month of year d`, or EXTRACT(MONTH FROM ...) for anything but a column.
for _node in EXTRACTION_SPELLINGS:
    plugin.spelling(_node)(extraction_sql)

# `month(d)`, `week_monday(d)`, ... for DATE_TRUNC.
plugin.spelling(exp.DateTrunc)(trunc_sql)
plugin.spelling(exp.TimestampTrunc)(trunc_sql)

# A Sunday-start week is a parenthesized shift; it prints as the function.
plugin.spelling(exp.Paren)(paren_sql)
