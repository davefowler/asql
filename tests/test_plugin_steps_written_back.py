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


def _written(query: str, write: str) -> tuple[str | None, str | None]:
    """`query` written as `write`, as ASQL text; or (None, the code) when
    the writer refuses it with one."""
    try:
        (written,) = asql.transpile(query, write=write, plugins=[PLUGIN])
    except ASQLError as refused:
        if not refused.code:
            raise
        return None, refused.code
    if write == "visual_asql":
        return json_to_asql(json.loads(written), REGISTRY), None
    return written, None


QUERIES = [
    " ".join(part for part in ("from t", before, f"{prefix}_{{}}", after) if part)
    for before in BEFORE
    for after in AFTER
    for prefix in ("on", "after")
]


# How many of a change's queries each writer refuses, by the code it refuses
# them with: in the sample every `just test` runs, and in all of QUERIES. The
# counts of the day this was written, as ceilings: a writer that starts to
# refuse what it wrote before, or to refuse with another code, fails here,
# for the change it does it for. A change, a writer or a code that is not
# listed has a ceiling of none.
REFUSED: dict[str, dict[str, dict[str, tuple[int, int]]]] = {
    "where_add": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (3, 14)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (3, 14)},
    },
    "where_replace": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (3, 14)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (3, 14)},
    },
    "order_add": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (2, 5)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (2, 5)},
    },
    "order_in_place": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (2, 5)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (2, 5)},
    },
    "order_replace": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (2, 5)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (2, 5)},
    },
    "limit_set": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (7, 27)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (7, 27)},
    },
    "limit_in_place": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (7, 27)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (7, 27)},
    },
    "offset_set": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (7, 27)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (7, 27)},
    },
    "distinct_set": {"visual_asql": {"ERR-STEP-NOT-WRITTEN": (2, 8)}},
    "group_add": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (8, 40)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (8, 40)},
    },
    "group_in_place": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (6, 32)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (6, 32)},
    },
    "having_add": {
        "asql": {"ERR-STEP-NOT-VERIFIED": (6, 32)},
        "visual_asql": {"ERR-STEP-NOT-VERIFIED": (6, 32)},
    },
    "qualify_add": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (3, 16)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (3, 16)},
    },
    "projection_add": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (5, 24)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (3, 16)},
    },
    "projection_replace": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (5, 24)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (3, 16)},
    },
    "projection_in_place": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (5, 24)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (5, 24)},
    },
    "with_add": {"asql": {"ERR-STEP-NOT-WRITTEN": (20, 96)}},
    "with_add_and_read": {
        "asql": {"ERR-STEP-NOT-VERIFIED": (18, 84), "ERR-STEP-NOT-WRITTEN": (12, 66)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (12, 66)},
    },
    "windows_set": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (5, 24)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (36, 176)},
    },
    "from_replace": {
        "asql": {"ERR-STEP-NOT-WRITTEN": (4, 24)},
        "visual_asql": {"ERR-STEP-NOT-WRITTEN": (4, 20)},
    },
    "from_sample": {
        "asql": {"ERR-STEP-NOT-VERIFIED": (2, 12)},
        "visual_asql": {"ERR-STEP-NOT-VERIFIED": (2, 12)},
    },
}

# One query in five: every BEFORE, AFTER and place still meets every change.
SAMPLE = QUERIES[::5]
WRITES = ["asql", "visual_asql"]


def _written_as_itself_or_refused(
    change: str, write: str, queries: list[str]
) -> dict[str, int]:
    """Checks every query of `queries` with `change` in it, as `write`
    writes it; how many it refused, by code."""
    wrong: list[str] = []
    refused: dict[str, int] = {}
    for template in queries:
        query = template.format(change)
        expected = _compiled(query)
        if expected is None:
            continue  # the query itself is refused
        written, code = _written(query, write)
        if written is None:
            assert code is not None
            refused[code] = refused.get(code, 0) + 1
        elif (_compiled(written) != expected) != (query in SAME_ROWS):
            wrong.append(f"{query}\n  written: {written!r}")
    assert not wrong, (
        f"{len(wrong)} written as another query (or, of SAME_ROWS, no longer):\n"
        + "\n".join(wrong)
    )
    return refused


# Written as a query that returns the same rows and is not the same SQL.
# Strict: one that is written as itself again fails.
#
# PR 53 x PR 54. The step samples the table of a FROM that already has a
# join. The plain clauses for that (`from t TABLESAMPLE ... & u on ...`) read
# the sampled table as a stage the join reads (the step-folding contract: a
# sample is read before what follows it), and the step's text is held to the
# plain clauses, not to the SQL the step built: `FROM t TABLESAMPLE ... JOIN
# u` there, `WITH __tmp1 AS (SELECT * FROM t TABLESAMPLE ...) SELECT ... FROM
# __tmp1 JOIN u` read back. The sample is of `t` alone in both.
SAME_ROWS = frozenset(
    {
        "from t & u on u.id = t.a on_from_sample select m",
        "from t & u on u.id = t.a after_from_sample select m",
    }
)


def _within(refused: dict[str, int], change: str, write: str, whole: bool) -> None:
    ceilings = REFUSED.get(change, {}).get(write, {})
    for code, count in refused.items():
        ceiling = ceilings.get(code, (0, 0))[whole]
        assert count <= ceiling, f"{count} refused with {code}; there were {ceiling}"


def test_the_ceilings_name_changes_and_writers_that_exist() -> None:
    assert set(REFUSED) <= set(CHANGES)
    assert {write for by_write in REFUSED.values() for write in by_write} <= set(WRITES)


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("change", list(CHANGES))
def test_a_query_with_a_plugin_step_is_written_as_itself_or_refused(
    change: str, write: str
) -> None:
    refused = _written_as_itself_or_refused(change, write, SAMPLE)
    _within(refused, change, write, whole=False)


@pytest.mark.slow
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("change", list(CHANGES))
def test_every_query_with_a_plugin_step_is_written_as_itself_or_refused(
    change: str, write: str
) -> None:
    # `just test -m slow tests/test_plugin_steps_written_back.py`
    refused = _written_as_itself_or_refused(change, write, QUERIES)
    _within(refused, change, write, whole=True)


def test_a_step_that_changes_nothing_is_written_as_its_text() -> None:
    assert asql.transpile(
        "from t where a > 1 on_nothing", write="asql", plugins=[PLUGIN]
    ) == ["from t\nwhere a > 1"]
    assert asql.transpile(
        "from t on_where_add limit 3", write="asql", plugins=[PLUGIN]
    ) == ["from t\non_where_add\nlimit 3"]
