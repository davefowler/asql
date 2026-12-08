"""The clauses SQL has: filters, the projection, ordering, paging, `stash`."""

from __future__ import annotations

import contextlib
import typing as t

from sqlglot import exp

from asql.core.hooks import has_aggregates
from asql.core.steps import NAME_SLOT, Stage
from asql.dialect.generator import no_spelling, null_ordering
from asql.dialect.staging import is_plain_star_projection, stage_order
from asql.stdlib.diagnostics import reverse as dx

Hooks = dict[str, t.Any]


# -- where / having / qualify ---------------------------------------------------


def condition(keyword: str) -> Hooks:
    """A clause that is its keyword and one condition, kept in the slot of
    the same name."""

    def print_(stage: Stage, node: exp.Expr, w: t.Any) -> str:
        return f"{keyword} {w.sql(node.this)}"

    def to_json(stage: Stage, node: exp.Expr, g: t.Any) -> dict[str, t.Any]:
        return {"type": keyword, "condition": g.expression(node.this)}

    def from_json(transform: dict[str, t.Any], r: t.Any) -> list[str]:
        # A clause with no condition would be left out without a word.
        written = r.expression(transform.get("condition"), "a condition")
        return [f"{keyword} {written}"]

    return {
        "slot": keyword,
        "json": keyword,
        "print": print_,
        "to_json": to_json,
        "from_json": from_json,
    }


WHERE = condition("where")
HAVING = condition("having")
QUALIFY = condition("qualify")


# -- select / distinct ----------------------------------------------------------


def column_entries(
    exprs: t.Sequence[exp.Expr], g: t.Any
) -> list[dict[str, t.Any]] | None:
    """Column entries for an explicit projection; None when it has a bare `*`."""
    columns = []
    for expr in exprs:
        if isinstance(expr, exp.Star):
            return None
        if isinstance(expr, exp.Alias):
            entry: dict[str, t.Any] = g.aliased_column(expr)
            if expr.type:
                entry["type"] = str(expr.type)
            columns.append(entry)
        elif isinstance(expr, exp.Column) and (
            isinstance(expr.this, exp.Star) or expr.name == "*"
        ):
            # orders.* keeps its table; json_to_asql pastes the expression.
            # With an EXCLUDE after it (`s.* EXCLUDE (_o)`) the text is its
            # own name, or it is read back as an expression named `*`.
            text = g.text(expr)
            columns.append(
                {"name": "*" if text.endswith("*") else text, "expression": text}
            )
        elif g.is_plain_column(expr):
            entry = {"name": g.name_part(expr.this) or expr.name}
            if table := expr.args.get("table"):
                # json_to_asql writes t.col
                entry["source"] = g.name_part(table) or table.name
            if expr.type:
                entry["type"] = str(expr.type)
            columns.append(entry)
        else:
            text = g.text(expr)
            columns.append({"name": text, "expression": text})
    return columns


def select_transform(columns: list[dict[str, t.Any]]) -> dict[str, t.Any]:
    return {
        "type": "select",
        "columns": [
            {k: v for k, v in column.items() if k in ("name", "expression", "source")}
            for column in columns
        ],
        "_columns": columns,
    }


def _select_json(stage: Stage, select: exp.Select, g: t.Any) -> dict[str, t.Any] | None:
    exprs = list(select.expressions)
    if not isinstance(exprs[0], exp.Star):
        columns = column_entries(exprs, g)
        return None if columns is None else select_transform(columns)
    # `select *, expr as alias`. Over a base table the parser would turn it
    # into `* EXCLUDE (alias), expr AS alias`; only a stage whose columns it
    # knows keeps the plain star. Anything else stays the SELECT it is.
    star, others = exprs[0], exprs[1:]
    if not all(isinstance(e, exp.Alias) for e in others):
        return None
    entries: list[dict[str, t.Any]]
    if any(star.args.get(key) for key in ("replace", "rename")):
        return None  # no ASQL keeps the column where it was: the SQL
    if star.args.get("except_"):
        # `* EXCLUDE (a)`, with what else is selected: the star as its text,
        # which is the `select` the ASQL writer writes for it.
        text = g.text(star)
        entries = [{"name": text, "expression": text}]
    else:
        source = stage.source
        if not others or not (
            isinstance(source, exp.Table)
            and not source.db
            and source.name in stage.known
        ):
            return None
        entries = [{"name": "*"}]
    entries += [g.aliased_column(alias) for alias in others]
    return {"type": "select", "columns": entries, "_columns": entries}


def _select_print(stage: Stage, select: exp.Select, w: t.Any) -> list[str]:
    distinct = stage.get("distinct")
    dedupe = None
    keyword = ""
    if distinct is not None and distinct.args.get("on") is not None:
        stage.take("distinct")
        carried = carried_distinct_on(select, w)
        if carried is not None:
            keyword = f"{carried} "
        else:
            dedupe = distinct_on_step(select, w)
    elif distinct is not None and not stage.filled("qualify"):
        # (After a `qualify` it is a step of its own: see `Stage.pieces`.)
        stage.take("distinct")
        keyword = "distinct "
    columns = [w.sql(e) for e in select.expressions]
    # Many columns: one per line.
    separator = ",\n    " if len(columns) > 3 else ", "
    line = f"select {keyword}{separator.join(columns)}"
    if dedupe is None:
        return [line]
    return [dedupe[0], line] if dedupe[1] else [line, dedupe[0]]


def columns_text(columns: list[t.Any], r: t.Any) -> list[str]:
    """Column entries (`select`, `extend`) as ASQL.

    {"name": n}: a column name, `t.n` with {"source": t}. {"expression": e,
    "name": n}: `e as n`, except when the expression is the column itself
    (`t.n`, `t.*`, or equal to n).
    """
    written = []
    for column in columns:
        if not isinstance(column, dict):
            written.append(r.name(column, "a column"))
            continue
        expression = column.get("expression")
        name = column.get("name")
        if r.nothing(expression):
            column_name = r.name(name, "the name of a column")
            source = column.get("source")
            source = "" if r.nothing(source) else r.name(source)
            if source and column_name != "*":
                column_name = f"{source}.{column_name}"
            written.append(column_name)
            continue
        expression = r.text(expression)
        alias = "" if r.nothing(name) else r.alias(name)
        if (
            not alias
            or name == expression
            or expression.endswith("*")
            or (expression.endswith(f".{name}") and r.name(expression) == expression)
        ):
            written.append(expression)
        else:
            written.append(f"{expression} as {alias}")
    return written


def _select_text(transform: dict[str, t.Any], r: t.Any) -> list[str]:
    columns = r.items(transform.get("columns"))
    return [f"select {', '.join(columns_text(columns, r))}"] if columns else []


SELECT: Hooks = {
    "slot": "expressions",
    "json": "select",
    "print": _select_print,
    "to_json": _select_json,
    "from_json": _select_text,
}


def _distinct_print(stage: Stage, distinct: exp.Distinct, w: t.Any) -> str:
    # With a projection the `select` step wrote it; here every column is kept.
    if distinct.args.get("on") is not None:
        carried = carried_distinct_on(stage.select, w)
        return carried if carried is not None else distinct_on_step(stage.select, w)[0]
    plain = is_plain_star_projection(stage.select)
    # After a `qualify` (see `Stage.pieces`) a `select` would be a stage.
    after_qualify = stage.filled("qualify")
    return "select distinct *" if plain and not after_qualify else "distinct"


def _distinct_json(
    stage: Stage, distinct: exp.Distinct, g: t.Any
) -> dict[str, t.Any] | None:
    # DISTINCT ON is a dedupe the pipeline form has no transform for.
    return None if distinct.args.get("on") is not None else {"type": "distinct"}


DISTINCT: Hooks = {
    "slot": "distinct",
    "json": "distinct",
    "print": _distinct_print,
    "to_json": _distinct_json,
    "from_json": lambda transform, r: "distinct",
}


def carried_distinct_on(select: exp.Select, w: t.Any) -> str | None:
    """`distinct on (keys)` of a SELECT that reads its stage in order and
    has no ORDER BY of its own; None for any other. The row kept is the
    first in the order of the stage it reads, which the compiler writes
    (`carried_order`): `distinct on` as it was written."""
    distinct = select.args.get("distinct")
    on = distinct.args.get("on") if isinstance(distinct, exp.Distinct) else None
    if on is None or select.args.get("order") or not stage_order(select):
        return None
    keys = list(on.expressions) if isinstance(on, exp.Tuple) else [on]
    return f"distinct on ({', '.join(w.sql(key) for key in keys)})"


def distinct_on_step(select: exp.Select, w: t.Any) -> tuple[str, bool]:
    """`SELECT DISTINCT ON (keys) ... ORDER BY keys, tie_breaks` as a step.

    Returns the step and whether it goes before the projection. The row
    kept per key is the first by the ORDER BY keys that follow the DISTINCT
    ON keys: `per keys first by tie_break`, or the ROW_NUMBER filter that
    is short for when `per` cannot hold the keys.
    """
    on = select.args["distinct"].args["on"]
    keys: list[exp.Expr] = list(on.expressions) if isinstance(on, exp.Tuple) else [on]
    order = select.args.get("order")
    tie_breaks: list[exp.Expr] = list(order.expressions) if order else []
    while tie_breaks and tie_breaks[0].this in keys:
        tie_breaks.pop(0)
    if any(node.is_int for node in (*keys, *(o.this for o in tie_breaks))):
        raise no_spelling(
            "DISTINCT ON with a column position",
            "Name the columns instead.",
            dx.SQL_DISTINCT_ON,
            select,
        )
    if select.args.get("qualify"):
        raise no_spelling(
            "DISTINCT ON together with QUALIFY",
            "Write the dedupe as a ROW_NUMBER() filter in a later step.",
            dx.SQL_DISTINCT_ON,
            select,
        )

    # Which rows does it read? Source columns → dedupe, then project.
    # Columns of the projection only → project, then dedupe.
    outputs = {p.alias_or_name.lower(): p for p in select.expressions}
    computed = {name for name, p in outputs.items() if not isinstance(p, exp.Column)}
    read = [
        column for node in (*keys, *tie_breaks) for column in node.find_all(exp.Column)
    ]
    plain = not (
        select.args.get("group")
        or select.args.get("having")
        or any(p.find(exp.Window) or has_aggregates(p) for p in select.expressions)
    )
    if plain and not any(
        not column.table and column.name.lower() in computed for column in read
    ):
        before_select = True
    elif not select.is_star and all(
        not column.table and column.name.lower() in outputs for column in read
    ):
        before_select = False
    else:
        raise no_spelling(
            "this DISTINCT ON",
            "Its keys and ORDER BY mix source columns with computed ones; "
            "select the columns it needs in a subquery first.",
            dx.SQL_DISTINCT_ON,
            select,
        )

    # An arbitrary row per key when nothing orders the rows within one.
    ordering = tie_breaks or keys
    if (
        len(ordering) == 1
        and all(isinstance(key, exp.Column) for key in keys)
        and not (isinstance(ordering[0], exp.Ordered) and null_ordering(ordering[0]))
    ):
        step = (
            f"per {', '.join(w.sql(key) for key in keys)} first by {w.sql(ordering[0])}"
        )
    else:
        step = (
            "qualify ROW_NUMBER() OVER ("
            f"PARTITION BY {', '.join(w.sql(key) for key in keys)} "
            f"ORDER BY {', '.join(w.sql(o) for o in ordering)}) = 1"
        )
    return step, before_select


# -- order by -------------------------------------------------------------------


def _order_keys(select: exp.Select, order: exp.Order) -> list[exp.Expr]:
    """The keys of an ORDER BY; DuckDB's `ORDER BY ALL` is spelled out."""
    keys: list[exp.Expr] = []
    for key in order.expressions:
        if not (isinstance(key.this, exp.Var) and key.name.upper() == "ALL"):
            keys.append(key)
            continue
        # ORDER BY ALL: every output column, left to right.
        for projection in select.expressions:
            name = projection.output_name
            if projection.is_star or not name:
                raise no_spelling(
                    "ORDER BY ALL over `*` or an unnamed column",
                    "List the columns to order by.",
                    dx.SQL_ALL_SHORTHAND,
                    projection,
                )
            column = exp.column(name, quoted=projection.find(exp.Identifier).quoted)
            each = key.copy()
            each.set("this", column)
            keys.append(each)
    return keys


def _order_print(stage: Stage, order: exp.Order, w: t.Any) -> str:
    if order.args.get("siblings"):
        raise no_spelling("ORDER SIBLINGS BY", "Keep this query in SQL.")
    keys = ", ".join(w.sql(key) for key in _order_keys(stage.select, order))
    return f"order by {keys}"


def _order_json(stage: Stage, order: exp.Order, g: t.Any) -> dict[str, t.Any]:
    keys = []
    for ordered in order.expressions:
        if not isinstance(ordered, exp.Ordered):
            keys.append(g.raw(ordered))
            continue
        key = ordered.this
        desc = bool(ordered.args.get("desc"))
        entry: dict[str, t.Any]
        if g.is_plain_column(key):
            entry = {"column": g.column_name(key)}
        else:
            entry = {"expression": g.text(key)}
        entry["direction"] = "desc" if desc else "asc"
        # `-col` reads back as nulls last and plain `col` as nulls first;
        # only spell out the other combinations.
        nulls_first = ordered.args.get("nulls_first")
        if desc and nulls_first is True:
            entry["nulls"] = "first"
        elif not desc and nulls_first is False:
            entry["nulls"] = "last"
        if ordered.args.get("explicit") or ordered.args.get("with_fill"):
            entry = g.raw(ordered)
        keys.append(entry)
    return {"type": "order_by", "expressions": keys}


def _one_of(value: t.Any, words: tuple[str, ...], r: t.Any) -> str:
    """A field that holds one of `words` (the first when it is absent)."""
    if r.nothing(value):
        return words[0]
    expected = " or ".join(f"`{word}`" for word in words if word)
    word = str(r.text(value, expected)).lower()
    if word not in words:
        raise r.wrong(value, expected)
    return word


def _not_a_prefix(key: str) -> str:
    """A key whose own text starts with a minus, in parentheses: a leading
    `-` is how ASQL writes descending."""
    return f"({key})" if key.startswith("-") else str(key)


def ordered_text(key: dict[str, t.Any], r: t.Any) -> str:
    """One ORDER BY key with ASQL's - prefix for descending."""
    key = r.node(key, "an ordering key object")
    if key.get("type") == "raw":
        return str(r.text(key.get("asql"), "ASQL text", needed=True))
    expression = key.get("expression")
    if r.nothing(expression):
        written = r.name(key.get("column"), "a column to order by")
    else:
        written = r.text(expression)
    nulls = _one_of(key.get("nulls"), ("", "first", "last"), r)
    if _one_of(key.get("direction"), ("asc", "desc"), r) == "desc":
        # `-key` reads back as NULLS LAST; spell out NULLS FIRST explicitly.
        if nulls == "first":
            return f"{_not_a_prefix(written)} DESC NULLS FIRST"
        # `--x` would start a comment
        return f"-({written})" if written.startswith("-") else f"-{written}"
    written = _not_a_prefix(written)
    return f"{written} NULLS LAST" if nulls == "last" else written


def _order_text(transform: dict[str, t.Any], r: t.Any) -> list[str]:
    keys = [ordered_text(key, r) for key in r.items(transform.get("expressions"))]
    return [f"order by {', '.join(keys)}"] if keys else []


ORDER_BY: Hooks = {
    "slot": "order",
    "json": "order_by",
    "print": _order_print,
    "to_json": _order_json,
    "from_json": _order_text,
}


# -- limit / offset -------------------------------------------------------------


def _limit_count(limit: exp.Expr, w: t.Any) -> str:
    options = limit.args.get("limit_options")
    if options and options.args.get("percent"):
        raise no_spelling(
            "LIMIT ... PERCENT",
            "Use `sample` or a row count.",
            dx.SQL_LIMIT_VARIANT,
            limit,
        )
    if options and options.args.get("with_ties"):
        raise no_spelling(
            "FETCH ... WITH TIES",
            "Use `rank by` and filter on the rank.",
            dx.SQL_LIMIT_VARIANT,
            limit,
        )
    if isinstance(limit, exp.Fetch):
        return w.sql(limit, "count") or "1"  # FETCH FIRST ROW ONLY
    if limit.args.get("expressions"):
        raise no_spelling(
            "LIMIT ... BY",
            "Use `per ... number by` and filter.",
            dx.SQL_LIMIT_VARIANT,
            limit,
        )
    return str(w.sql(limit, "expression"))


def count(keyword: str, default: int) -> Hooks:
    """`limit` and `offset`: the keyword and a row count."""

    def print_(stage: Stage, node: exp.Expr, w: t.Any) -> str:
        if keyword == "limit":  # FETCH FIRST n ROWS ONLY is the same thing
            return f"limit {_limit_count(node, w)}"
        return f"offset {w.sql(node.expression)}"

    def to_json(stage: Stage, node: exp.Expr, g: t.Any) -> dict[str, t.Any] | None:
        """A non-integer count keeps its expression. None when the clause
        is more than a count (`FETCH FIRST n ROWS WITH TIES`, `LIMIT n BY
        k`): the pipeline has no step for it."""
        if not isinstance(node, (exp.Limit, exp.Offset)):
            return None  # exp.Fetch sits in the `limit` slot too
        percent = False
        for name, value in node.args.items():
            if name in ("expression", "this") or not value:
                continue
            if name != "limit_options" or keyword != "limit":
                return None
            if value.args.get("rows") or value.args.get("with_ties"):
                return None
            percent = bool(value.args.get("percent"))
        if node.expression is None:
            return None
        transform: dict[str, t.Any] = {"type": keyword, "count": None}
        value = node.expression
        if isinstance(value, exp.Literal) and value.is_number:
            with contextlib.suppress(ValueError):
                transform["count"] = int(value.this)
        if transform["count"] is None:
            transform["expression"] = g.text(value)
        if percent:
            transform["percent"] = True  # `limit 10 percent`
        return transform

    def from_json(transform: dict[str, t.Any], r: t.Any) -> str:
        expression = transform.get("expression")
        if not r.nothing(expression):
            written = r.text(expression)
        else:
            given = transform.get("count")
            given = default if given is None else given
            written = r.text(given, "a number of rows", needed=True)
        percent = keyword == "limit" and r.flag(transform.get("percent"))
        return f"{keyword} {written}{' percent' if percent else ''}"

    return {
        "slot": keyword,
        "json": keyword,
        "print": print_,
        "to_json": to_json,
        "from_json": from_json,
    }


LIMIT = count("limit", 10)
OFFSET = count("offset", 0)


# -- stash ----------------------------------------------------------------------


def _stash_print(stage: Stage | None, cte: exp.CTE, w: t.Any) -> str:
    name = w.sql(cte.args["alias"], "this") if cte.alias else ""
    return f"stash as {name}"


STASH: Hooks = {
    "slot": NAME_SLOT,
    "json": "stash",
    "print": _stash_print,
    "from_json": lambda transform, r: (
        f"stash as {r.alias(transform.get('name', 'cte'), 'a name')}"
    ),
}
