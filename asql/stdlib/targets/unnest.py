"""Dialect-specific spellings of UNNEST."""

from __future__ import annotations

from sqlglot import exp


def transform_unnest_column_alias(stmt: exp.Expr) -> exp.Expr:
    """BigQuery: `UNNEST(tags) AS tag` names the element, not a table.

    `explode tags as tag` (and a written `unnest(tags) as tag`) carries the
    name as a table alias, which is the column's name on the other targets.
    sqlglot prints only an alias's column list for BigQuery, so without this
    the alias is dropped and `tag` names nothing.
    """
    for unnest in stmt.find_all(exp.Unnest):
        alias = unnest.args.get("alias")
        if isinstance(alias, exp.TableAlias) and alias.this and not alias.columns:
            alias.set("columns", [alias.this.copy()])
    return stmt
