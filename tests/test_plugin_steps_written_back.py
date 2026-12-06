"""Whatever a plugin's step does to a query, the query is written back as
itself or refused.

A step is a function from a query to a query: it may fill a clause, add to
one, change a node another step put there, or return another SELECT. No
record the parser keeps can list every way. The writers therefore read what
they wrote (`asql.dialect.reads_back`); this is the property that buys: for
steps that make each small change there is to a SELECT, alone and between
steps of the language, the written query compiles to what the query compiles
to, or the writer raises an error with a code. It is never another query.
"""

from __future__ import annotations

import json
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import ASQL, Plugin
from asql.errors import ASQLError
from asql.json_schema import json_to_asql

from .test_asql_output_keeps_meaning import _trees

Change = t.Callable[[exp.Select], exp.Query]


def _where_in_place(q: exp.Select) -> exp.Query:
    where = q.args.get("where")
    if where is None:
        return q.where("m = 9", copy=False)
    where.set("this", exp.and_(where.this, "m = 9"))
    return q


def _order_in_place(q: exp.Select) -> exp.Query:
    order = q.args.get("order")
    if order is None:
        return q.order_by("m DESC", copy=False)
    for ordered in order.expressions:
        ordered.set("desc", not ordered.args.get("desc"))
    return q


def _limit_in_place(q: exp.Select) -> exp.Query:
    limit = q.args.get("limit")
    if limit is None:
        return q.limit(2, copy=False)
    limit.set("expression", exp.Literal.number(2))
    return q


def _projection_in_place(q: exp.Select) -> exp.Query:
    first = q.expressions[0]
    if isinstance(first, exp.Alias):
        first.set("alias", exp.to_identifier("renamed"))
    else:
        first.replace(exp.alias_(first.copy(), "renamed"))
    return q


def _join_in_place(q: exp.Select) -> exp.Query:
    joins = q.args.get("joins")
    if not joins:
        return q.join("u", on="u.id = m", copy=False)
    joins[0].set("side", "LEFT")
    joins[0].set("kind", None)
    return q


def _group_in_place(q: exp.Select) -> exp.Query:
    group = q.args.get("group")
    if group is None:
        return q.group_by("m", copy=False)
    group.append("expressions", exp.column("m"))
    return q


def _sample(q: exp.Select) -> exp.Query:
    table = q.args["from_"].this
    table.set(
        "sample",
        exp.TableSample(method=exp.var("BERNOULLI"), percent=exp.Literal.number(10)),
    )
    return q


def _named_window(q: exp.Select) -> exp.Query:
    window = exp.Window(
        this=exp.to_identifier("w"), order=exp.Order(expressions=[exp.column("m")])
    )
    q.set("windows", [*(q.args.get("windows") or []), window])
    return q.select("SUM(m) OVER w AS running", copy=False)


# One small change to a SELECT each: every argument set, added to, changed
# on the node that is there, and replaced by another node.
CHANGES: dict[str, Change] = {
    "where_add": lambda q: q.where("m > 0", copy=False),
    "where_in_place": _where_in_place,
    "where_replace": lambda q: _set(q, "where", exp.Where(this=exp.condition("m < 5"))),
    "where_remove": lambda q: _set(q, "where", None),
    "order_add": lambda q: q.order_by("m", copy=False),
    "order_in_place": _order_in_place,
    "order_replace": lambda q: q.order_by("m DESC", append=False, copy=False),
    "order_remove": lambda q: _set(q, "order", None),
    "limit_set": lambda q: q.limit(7, copy=False),
    "limit_in_place": _limit_in_place,
    "limit_remove": lambda q: _set(q, "limit", None),
    "offset_set": lambda q: q.offset(1, copy=False),
    "distinct_set": lambda q: q.distinct(copy=False),
    "distinct_remove": lambda q: _set(q, "distinct", None),
    "group_add": lambda q: q.group_by("m", copy=False),
    "group_in_place": _group_in_place,
    "having_add": lambda q: q.having("COUNT(*) > 1", copy=False),
    "qualify_add": lambda q: q.qualify(
        "ROW_NUMBER() OVER (ORDER BY m) = 1", copy=False
    ),
    "projection_add": lambda q: q.select("m + 1 AS m1", copy=False),
    "projection_replace": lambda q: q.select("m", append=False, copy=False),
    "projection_in_place": _projection_in_place,
    "join_add": lambda q: q.join("u", on="u.id = m", copy=False),
    "join_in_place": _join_in_place,
    "join_remove": lambda q: _set(q, "joins", None),
    "with_add": lambda q: q.with_("c", "SELECT 1 AS one", copy=False),
    "with_add_and_read": lambda q: q.with_("c", "SELECT 1 AS one", copy=False).join(
        "c", join_type="cross", copy=False
    ),
    "windows_set": _named_window,
    "from_replace": lambda q: q.from_("other", copy=False),
    "from_sample": _sample,
    "wrapped": lambda q: exp.select("*").from_(q.subquery("inner_")),
    "nothing": lambda q: q,
}


def _set(q: exp.Select, arg: str, value: t.Any) -> exp.Select:
    q.set(arg, value)
    return q


def _plugin() -> Plugin:
    """Each change as two steps with no hook: `on_<change>` works on the
    SELECT it is given, `after_<change>` reads the rows before it."""
    plugin = Plugin("changes")
    for name, change in CHANGES.items():
        for prefix, reads_output in (("on", False), ("after", True)):

            def parse(p: t.Any, query: exp.Query, change: Change = change) -> exp.Query:
                assert isinstance(query, exp.Select)
                return change(query)

            plugin.step(f"{prefix}_{name}", reads_output=reads_output)(parse)
    return plugin


PLUGIN = _plugin()
REGISTRY = ASQL.with_plugins([PLUGIN]).REGISTRY

# Steps of the language around the plugin's: none, plain clauses, and ones
# written by a spelling.
BEFORE = (
    "",
    "where a > 1",
    "order by a",
    "order by -a limit 5",
    "select a, b, m",
    "extend a + 1 as c",
    "group by a (sum(m) as m)",
    "& u on u.id = t.a",
    "sample 5",
    "per a first by -b",
    "except b",
)
AFTER = (
    "",
    "where b > 2",
    "order by b",
    "limit 3",
    "select m",
    "extend m * 2 as d",
    "sample 4",
    "rename m as n",
)


def _compiled(query: str) -> list[exp.Expr] | None:
    try:
        trees = _trees(asql.transpile(query, plugins=[PLUGIN]))
    except (ASQLError, sqlglot.errors.SqlglotError):
        return None
    for tree in trees:
        for ordered in tree.find_all(exp.Ordered):
            if isinstance(ordered.this, exp.Rand):
                # Where NULLs sort in a random order says nothing: `sample 4`
                # after a join is written as the `order by rand() limit`.
                ordered.set("nulls_first", None)
    return trees


def _written(query: str, write: str) -> str | None:
    """`query` written as `write`, as ASQL text; None when the writer
    refuses it with a code."""
    try:
        (written,) = asql.transpile(query, write=write, plugins=[PLUGIN])
    except ASQLError as refused:
        if not refused.code:
            raise
        return None
    if write == "visual_asql":
        return json_to_asql(json.loads(written), REGISTRY)
    return written


QUERIES = [
    " ".join(part for part in ("from t", before, f"{prefix}_{{}}", after) if part)
    for before in BEFORE
    for after in AFTER
    for prefix in ("on", "after")
]


# How many of a change's queries the writers refuse, the two writers
# together: in the sample every `just test` runs, and in all of QUERIES. The
# counts of the day this was written, as ceilings: a writer that starts to
# refuse what it wrote before fails here, for the change it does it for.
REFUSED: dict[str, tuple[int, int]] = {
    "where_add": (6, 28),
    "where_in_place": (0, 0),
    "where_replace": (6, 28),
    "where_remove": (0, 0),
    "order_add": (14, 52),
    "order_in_place": (8, 26),
    "order_replace": (14, 52),
    "order_remove": (0, 0),
    "limit_set": (13, 51),
    "limit_in_place": (13, 51),
    "limit_remove": (0, 0),
    "offset_set": (21, 92),
    "distinct_set": (8, 31),
    "distinct_remove": (0, 0),
    "group_add": (14, 74),
    "group_in_place": (10, 58),
    "having_add": (0, 0),
    "qualify_add": (6, 32),
    "projection_add": (8, 40),
    "projection_replace": (8, 40),
    "projection_in_place": (10, 48),
    "join_add": (0, 0),
    "join_in_place": (0, 0),
    "join_remove": (0, 0),
    "with_add": (34, 162),
    "with_add_and_read": (60, 300),
    "windows_set": (41, 200),
    "from_replace": (0, 0),
    "from_sample": (0, 0),
    "wrapped": (0, 0),
    "nothing": (0, 0),
}

# One query in five: every BEFORE, AFTER and place still meets every change.
SAMPLE = QUERIES[::5]


def _written_as_itself_or_refused(change: str, queries: list[str]) -> int:
    """Checks every query of `queries` with `change` in it, as both writers
    write it; the number they refused."""
    wrong: list[str] = []
    refused = 0
    for template in queries:
        query = template.format(change)
        expected = _compiled(query)
        if expected is None:
            continue  # the query itself is refused
        for write in ("asql", "visual_asql"):
            written = _written(query, write)
            if written is None:
                refused += 1
            elif _compiled(written) != expected:
                wrong.append(f"{query}\n  written as {write}: {written!r}")
    assert not wrong, f"{len(wrong)} written as another query:\n" + "\n".join(wrong)
    return refused


def test_every_change_has_its_ceiling() -> None:
    assert set(REFUSED) == set(CHANGES)


@pytest.mark.parametrize("change", list(CHANGES))
def test_a_query_with_a_plugin_step_is_written_as_itself_or_refused(
    change: str,
) -> None:
    refused = _written_as_itself_or_refused(change, SAMPLE)
    assert refused <= REFUSED[change][0], "more queries are refused than were"


@pytest.mark.slow
@pytest.mark.parametrize("change", list(CHANGES))
def test_every_query_with_a_plugin_step_is_written_as_itself_or_refused(
    change: str,
) -> None:
    # `just test -m slow tests/test_plugin_steps_written_back.py`
    refused = _written_as_itself_or_refused(change, QUERIES)
    assert refused <= REFUSED[change][1], "more queries are refused than were"


def test_a_step_that_changes_nothing_is_written_as_its_text() -> None:
    assert asql.transpile(
        "from t where a > 1 on_nothing", write="asql", plugins=[PLUGIN]
    ) == ["from t\nwhere a > 1"]
    assert asql.transpile(
        "from t on_where_add limit 3", write="asql", plugins=[PLUGIN]
    ) == ["from t\non_where_add\nlimit 3"]
