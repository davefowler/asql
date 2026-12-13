"""Two renames of one `rename` to the same name.

`rename a as c, b as c` returns two columns `c`. Whether two names are one
is the target's rule for identifiers, as sqlglot has it: PostgreSQL lowers
a name that is not quoted and keeps a quoted one as written, Snowflake
raises the unquoted one, DuckDB, SQLite and BigQuery ignore case, quoted or
not. So the names are compared here, once the target is known, in a
projection the `rename` step wrote and that is written back as one.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.mysql import MySQL

from asql.core.provenance import PROJECTION_STEP_META, StepOrigin
from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics.steps import RENAME_NAME_TAKEN
from asql.stdlib.writing.columns import column_ops


def _one_column(target: str | None) -> t.Callable[[exp.Identifier], str]:
    """What makes two names one column on `target`, as a key to compare by.
    A target sqlglot does not know has no rule of ours: as written."""
    try:
        dialect = Dialect.get_or_raise(target or "duckdb")
    except ValueError:
        return lambda name: str(name.name)
    if isinstance(dialect, MySQL):
        # sqlglot's rule for MySQL is the one for its table names; its
        # column names ignore case.
        return lambda name: str(name.name).lower()
    normalize = dialect.normalize_identifier
    return lambda name: str(normalize(name.copy()).name)


def reject_renames_to_one_name(ast: exp.Expr, target: str | None) -> None:
    """Refuse a `rename` that gives two columns one name on `target`. Only
    a projection the step wrote, and that reads as a `rename` (a list the
    user wrote in a `select` is theirs)."""
    key = _one_column(target)
    for select in ast.find_all(exp.Select):
        origin = select.meta.get(PROJECTION_STEP_META)
        if not isinstance(origin, StepOrigin) or origin.keyword != "RENAME":
            continue
        given: set[str] = set()
        for kind, entries in column_ops(select) or ():
            for old, alias in entries if kind == "rename" else ():
                new = alias.args["alias"]
                if key(new) in given:
                    raise ASQLCompilationError.from_code(
                        RENAME_NAME_TAKEN,
                        old=old.sql(dialect="asql"),
                        new=new.name,
                    )
                given.add(key(new))
