"""The folding contract: a step reads the rows of the step before it.

The compiler does not print one query per step. It folds consecutive steps
into one SELECT and closes a stage (`WITH __tmp1 AS ...`) only where a step
cannot be merged. Whether it folded soundly is checked here for every ordered
pair of pipeline steps, and for a sample of triples: the query is compiled as
written, and again with a stage forced between the steps (`stash as`), both
are run on DuckDB over the same rows, and the results have to be the same.

The steps come from the registry, so a new step is covered when it is
registered. It needs one or more concrete spellings in `INSTANCES`; a step
that has none fails `test_every_step_has_an_instance`. `VARIANTS` holds the
other forms a step is written in (`select distinct on`, a join to a
subquery, `per ... last by`), and `DEFS` step definitions (`def`), which
stand for the step in their body.

A third form is compared too: the steps but the last inside a query in
parentheses (`from (from t <step>) <step>`), which is a stage as well.

The tables that say where the forms are not expected to agree, each entry
with its reason: `BOUND` (a step that completes the one before it has no
staged form of its own), `DECLINES` (the compiler refuses to fold, with a
code), `BY_DESIGN` (the language defines the folded pair as one construct:
both forms run and return different rows), `COMPLETES` (the same, where the
folded form is an error of the query's) and `XFAIL` (known compiler bugs,
strict).

A form the database rejects is a failure unless the rejection is the
query's own error: a step that reads a column the rows it is given do not
have (`select grp where val > 25`), which is checked against those rows.
"""

from __future__ import annotations

import functools
import hashlib
import itertools
import json
import re
import typing as t
from dataclasses import dataclass

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.dialect import ASQL
from asql.errors import ASQLError
from asql.schema import Schema

# =============================================================================
# The rows
# =============================================================================
# `id` is unique, so an ordering by it has no ties; `val` is unique where it
# is not NULL. `grp`, `val`, `w` and `tags` have NULLs. `u.g` is unique: a
# join on it never repeats a row of `t`.
# `_o` is the name the compiler gives an ordering key it carries through a
# stage: the tables having one of their own must not confuse it, nor a
# column of the same name on both sides of a join.

_SETUP = """
create table t as select *, (id * 7) % 5 as "_o" from (values
  (1,  NULL, 'a',  10,   date '2024-01-01', 'x', 5,    [1],              1, 2, 3, 4, 5, 6, 0, 0, 0),
  (2,  1,    'a',  30,   date '2024-01-02', 'y', NULL, [2],              2, 3, 4, 5, 6, 7, 0, 0, 0),
  (3,  1,    'b',  20,   date '2024-01-03', 'x', 7,    []::integer[],    3, 4, 5, 6, 7, 8, 0, 0, 0),
  (4,  2,    'b',  NULL, date '2024-01-04', 'y', 1,    NULL,             4, 5, 6, 7, 8, 9, 0, 0, 0),
  (5,  2,    'c',  50,   date '2024-01-05', 'x', 2,    [5],              5, 6, 7, 8, 9, 1, 0, 0, 0),
  (6,  3,    NULL, 40,   date '2024-01-06', 'y', 9,    [6],              6, 7, 8, 9, 1, 2, 0, 0, 0),
  (7,  3,    'a',  70,   date '2024-01-08', 'x', NULL, [7],              7, 8, 9, 1, 2, 3, 0, 0, 0),
  (8,  4,    'b',  60,   date '2024-01-09', 'y', 4,    []::integer[],    8, 9, 1, 2, 3, 4, 0, 0, 0),
  (9,  5,    'c',  90,   date '2024-01-10', 'x', 3,    [9],              9, 1, 2, 3, 4, 5, 0, 0, 0),
  (10, 6,    'd',  80,   date '2024-01-11', 'y', 6,    [10],             1, 3, 5, 7, 9, 2, 0, 0, 0),
  (11, 7,    'a',  5,    date '2024-01-12', 'x', 8,    [11],             2, 4, 6, 8, 1, 3, 0, 0, 0),
  (12, 8,    NULL, 15,   date '2024-01-13', 'y', 10,   [12],             3, 5, 7, 9, 2, 4, 0, 0, 0)
) v(id, parent_id, grp, val, d, kind, w, tags, p1, q1, p2, q2, p3, q3, e1, e2, e3);
create table u as select * from (values
  ('a', 'A', 1), ('b', 'B', 2), ('z', 'Z', 3)
) v(g, label, "_o");
create table one as select 1 as k;
"""


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    # One thread: a `limit` with no ordering before it keeps the same rows
    # in both forms.
    con.sql("set threads = 1")
    con.sql(_SETUP)
    return con


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    return connect()


# =============================================================================
# A plugin step, covered like the others
# =============================================================================

top = asql.Plugin("top")


def _top(p: t.Any, query: exp.Select) -> exp.Select:  # top 2 by id
    n = p.expect(p._parse_number(), "a number", after=p._prev.text)
    p.expect_word("by", after=f"{n.name}")
    key = p.expect(p._parse_column(), "a column", after="by")
    return query.order_by(exp.Ordered(this=key, desc=True), copy=False).limit(
        n, copy=False
    )


# The same step three times: saying nothing of what it does, saying it in
# the older flag, and declaring what it writes.
top.step("top")(_top)
top.step("highest", reads_output=False)(_top)
top.step("best", writes=("order", "limit"))(_top)


# A step that returns a new SELECT: the distinct rows of the query it is
# given, read as a subquery; and one that returns rows it did not read.
@top.step("dwrap")
def _dwrap(p: t.Any, query: exp.Select) -> exp.Select:
    return exp.select("*").from_(query.subquery("w")).distinct()


@top.step("one")
def _one(p: t.Any, query: exp.Select) -> exp.Select:
    return exp.select(exp.alias_(exp.Literal.number(1), "one"))


# A step that returns no SELECT: the rows it is given, as a UNION ALL with
# none (a set operation has no ORDER BY of its branches').
@top.step("uall")
def _uall(p: t.Any, query: exp.Select) -> exp.Expr:
    none = query.copy()
    none.set("with_", None)
    return exp.union(query, none.where("1 = 0", copy=False), distinct=False)


PLUGINS = (top,)
REGISTRY = ASQL.with_plugins(PLUGINS).REGISTRY

# =============================================================================
# One or more spellings of every step
# =============================================================================
# `{n}` is the step's position in the query, for names that may not repeat.
# A spelling that ends in `|` is always followed by the pipe: the next step's
# word would be read as more of it (`select * replace ...` and `sample 10 per
# ...` are syntax of their own).
# The spellings read and write `id`, `grp` and `val`, so that a step sees
# what the one before it did to them.

_JOIN = "u as u{n} on grp = u{n}.g"

INSTANCES: dict[str, tuple[str, ...]] = {
    "WHERE": ("where val > 25", "where grp = 'a' or id > 6"),
    "DISTINCT": ("distinct",),
    "SELECT": (
        "select id, grp, val",
        "select grp",
        "select id, grp, 100 - val as val",
        "select * |",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ),
    "GROUP BY": (
        "group by grp (sum(val) as val, min(id) as id)",
        "group by grp",
    ),
    "HAVING": ("having val > 25",),
    "QUALIFY": ("qualify row_number() over (partition by grp order by -val, id) = 1",),
    "ORDER BY": ("order by id", "order by -val, id"),
    "LIMIT": ("limit 3",),
    "OFFSET": ("offset 2",),
    "JOIN": (f"join {_JOIN}",),
    "LEFT": (f"left join {_JOIN}",),
    "RIGHT": (f"right join {_JOIN}",),
    "FULL": (f"full join {_JOIN}",),
    "CROSS": ("cross join one as o{n}",),
    "ASQL_INNER_JOIN": (f"& {_JOIN}",),
    "ASQL_QMARK_JOIN": (f"&? {_JOIN}", f"?& {_JOIN}"),
    "ASQL_FULL_JOIN": (f"?&? {_JOIN}",),
    "ASQL_CROSS_JOIN": ("* one as o{n}",),
    "STASH": ("stash as s{n}",),
    "EXTEND": ("extend val * 2 as x{n}", "extend id + 100 as id{n}"),
    "EXPLODE": ("explode tags as tag{n}",),
    "PIVOT": ("pivot sum(w) by kind values ('x', 'y')",),
    "UNPIVOT": ("unpivot p{n}, q{n} into name{n}, value{n}",),
    "EXCEPT": ("except e{n}",),
    "RENAME": ("rename e{n} as r{n}",),
    "REPLACE": ("replace val with 100 - val",),
    # More rows than there are: which rows a smaller sample keeps is random.
    "SAMPLE": ("sample 1000 |", "sample 100%", "sample 1000 per grp"),
    "PER": ("per grp first by -id", "per grp number by id as n{n}"),
    "NUMBER": ("number by -val, id as rn{n}",),
    "RANK": ("rank by id as rk{n}",),
    "DENSE": ("dense rank by -id as dr{n}",),
    "DEDUPLICATE": ("deduplicate by grp order by -val, -id",),
    "RECURSE": ("recurse(parent_id)",),
    "SPINE": ("spine by d (sum(val) as val, min(id) as id, min(grp) as grp)",),
    "TOP": ("top 2 by id",),
    "HIGHEST": ("highest 2 by id",),
    "BEST": ("best 2 by id",),
    "DWRAP": ("dwrap",),
    "ONE": ("one",),
    "UALL": ("uall",),
}

# The other forms the steps are written in. A variant is paired with every
# spelling of INSTANCES, in both orders, and with itself; not with the other
# variants (triples mix them all).
_UNNAMED = "select abs(val), id, grp, val order by 1 desc, 2"
_SUB = "(from u where label != 'Z' order by g limit 2) as u{n} on grp = u{n}.g"
VARIANTS: dict[str, tuple[str, ...]] = {
    "DISTINCT": ("distinct on (grp)",),
    # A stash read by its name: `s1.id` is a column of the FROM.
    "STASH": ("stash as s{n} where s{n}.id > 0",),  # _STASH_READ
    "SELECT": (
        "select distinct grp",
        "select distinct on (grp) grp, id, val",
        "select id, grp, val, sum(val) over (partition by grp) as tot{n}",
    ),
    "GROUP BY": (
        "group by grp, kind (sum(val) as val, min(id) as id, # as n{n})",
        "group by month(d) as m{n} (sum val, first(id order by -id) as id, ##grp)",
    ),
    "ORDER BY": (
        "order by val desc nulls last, id",
        "order by -abs(val), id",
        # By position: the second column of the rows it sorts (`parent_id`
        # of `t`'s), then the first.
        "order by 2 desc, 1",
        # By position, on a column auto-alias names (`abs_val`).
        _UNNAMED,
    ),
    "LIMIT": ("limit 50%",),
    "LEFT": (f"left outer join {_JOIN}", f"left join {_SUB}"),
    "JOIN": (
        f"join {_SUB}",
        "join (from u pivot count(*) by label values ('A', 'B') group by g) "
        "as u{n} on grp = u{n}.g",
    ),
    "EXTEND": (
        "extend val * 2 as x{n}, id + 1 as y{n}",
        "extend sum(val) over (partition by grp) as tot{n}",
        "extend running_sum(val) over (order by id) as rs{n}",
        "extend row_number() over (order by -val, id) as rw{n}",
    ),
    "PIVOT": (
        "pivot sum(w) by kind values ('x', 'y') group by grp",
        "pivot (sum(w) for kind in ('x', 'y'))",
    ),
    "UNPIVOT": ("unpivot (value{n} for name{n} in (p{n}, q{n}))",),
    "EXCEPT": ("except (e{n})",),
    "REPLACE": (
        "replace val with 100 - val, w with w + 1",
        "replace val with sum(val) over (partition by grp)",
        "replace val with running_sum(val) over (order by id)",
    ),
    "SAMPLE": ("sample 100 %",),
    "PER": (
        "per grp, kind first by -val, -id",
        "per grp last by id",
        "per grp rank by -id as pr{n}",
        "per grp dense rank by -id as pd{n}",
    ),
    "DEDUPLICATE": ("deduplicate by grp, kind order by -val, -id",),
    "RECURSE": ("recurse(parent_id, 2)",),
    "SPINE": ("spine by d, grp (sum(val) as val, min(id) as id)",),
}

# Every column of `t`, with `id` computed anew under its own name.
_RESELECT = (
    "select 100 - id as id, parent_id, grp, val, d, kind, w, tags, "
    "p1, q1, p2, q2, p3, q3, e1, e2, e3, _o"
)

T_COLUMNS = ("id", *(name.strip() for name in _RESELECT.split(",")[1:]))

# Step definitions: the call → (the step's keyword, the body it stands for).
# A call is the body spliced in, so it is held to everything the tables
# below say of the body.
DEFS: dict[str, tuple[str, str]] = {
    "first3()": ("LIMIT", "limit 3"),
    # The first three rows in an order the steps after keep, or end.
    "sorted3()": ("LIMIT", "order by id limit 3"),
    "skip2()": ("OFFSET", "offset 2"),
    "big()": ("WHERE", "where val > 25"),
    "by_id()": ("ORDER BY", "order by id"),
    # The rows kept in the order of a key the steps then shadow or rename:
    # what comes after has to keep that order without the key by its name.
    "shadowed3()": ("LIMIT", "order by id replace id with 100 - id limit 3"),
    "renamed3()": ("LIMIT", "order by id rename id as id0 limit 3"),
    "reselected3()": ("LIMIT", f"order by id {_RESELECT} limit 3"),
}
_PRELUDE = "".join(f"def {call} = {body}\n" for call, (_, body) in DEFS.items())

# A step that completes an earlier one and has no staged form of its own:
# keyword → (the steps it completes, its own word, the word it is spelled
# with over a stage). `having` filters the groups of the `group by` before
# it; with a stage right after that `group by` the same filter is a `where`.
# A stage anywhere else between the two is not a query (see `spell`).
BOUND: dict[str, tuple[frozenset[str], str, str]] = {
    "HAVING": (frozenset({"GROUP BY", "SPINE"}), "having", "where"),
}

# Steps after which `limit` / `offset` pick rows in an order no one chose:
# a sample, and the join a spine is (a `group by` alone comes back from
# DuckDB in one order in both forms; the join does not).
RANDOM_ORDER = frozenset({"SAMPLE", "SPINE"})
# This spine has a row for each day and group, most with no row of `t`
# behind them: `val` and `id` are NULL there, and those rows tie in every
# ordering used here, like the rows of `REPEATS_ROWS`.
FILLS_GAPS = frozenset({"spine by d, grp (sum(val) as val, min(id) as id)"})
PAGING = frozenset({"LIMIT", "OFFSET"})
# `recurse` with no `where` before it starts from every row and returns a
# row once for each ancestor it has: rows alike but for `_level`, which tie
# in every ordering used here. `unpivot` returns each row once a column. A step after it that depends on the order of
# rows (numbering, keeping one per group, paging) may differ between forms.
REPEATS_ROWS = frozenset({"RECURSE", "UNPIVOT"})
ORDER_SENSITIVE = frozenset(
    {
        "PER",
        "NUMBER",
        "RANK",
        "DENSE",
        "DEDUPLICATE",
        "QUALIFY",
        "LIMIT",
        "OFFSET",
        "TOP",
        "HIGHEST",
        "BEST",
    }
)
# ... and a spelling of any other step that numbers the rows, accumulates
# over them or keeps one of several: a projection of one row at a time, or
# a window over a whole partition, gives the same rows whatever the ties.
_READS_ROWS_IN_ORDER = re.compile(
    r"row_number\(\)|running_\w+\(|over \(order by|distinct on|first\("
)


def order_sensitive(step: Step) -> bool:
    return step.keyword in ORDER_SENSITIVE or bool(
        _READS_ROWS_IN_ORDER.search(step.known_as)
    )


# `distinct on (k)` keeps one row for each `k`, and which one is not said:
# it is whichever the database meets first, in the order of an ORDER BY of
# the same SELECT when there is one. The forms then have the same columns
# and, where it is the last step, as many rows; which rows is not compared.
PICKS_ANY = frozenset({"distinct on (grp)", "select distinct on (grp) grp, id, val"})

# The spellings that order the rows, and the columns they order by. A result
# whose last step is one of these is compared in order, on those columns:
# rows that tie on them (two NULL-extended rows of an outer join) may come
# either way.
ORDERING: dict[str, tuple[str, ...]] = {
    "order by id": ("id",),
    "order by -val, id": ("val", "id"),
    "order by val desc nulls last, id": ("val", "id"),
    "order by -abs(val), id": ("val", "id"),
    "top 2 by id": ("id",),
    "highest 2 by id": ("id",),
    "best 2 by id": ("id",),
    "order by 2 desc, 1": ("parent_id", "id"),
    _UNNAMED: ("abs_val", "id"),
    DEFS["sorted3()"][1]: ("id",),
    DEFS["shadowed3()"][1]: ("id",),
    DEFS["renamed3()"][1]: ("id0",),
    DEFS["reselected3()"][1]: ("id",),
}


# The same spellings, and whether each key they sort by is descending.
DIRECTIONS: dict[str, tuple[bool, ...]] = {
    "order by id": (False,),
    "order by -val, id": (True, False),
    "order by val desc nulls last, id": (True, False),
    "order by -abs(val), id": (True, False),
    "top 2 by id": (True,),
    "highest 2 by id": (True,),
    "best 2 by id": (True,),
    "order by 2 desc, 1": (True, False),
    _UNNAMED: (True, False),
    **{
        DEFS[call][1]: (False,)
        for call in ("sorted3()", "shadowed3()", "renamed3()", "reselected3()")
    },
}
# The steps after which the rows have no order (asql.dialect.staging
# `ENDS_ORDER`, as the language has it: groups, a reshaped FROM, a sample,
# a walk), and the one spelling of another step that is a grouping.
ENDS_ORDER = frozenset(
    # `one` returns rows it did not read: they have no order to keep.
    # `uall` returns a UNION, whose rows have no order either.
    {"GROUP BY", "SPINE", "PIVOT", "UNPIVOT", "SAMPLE", "RECURSE", "ONE", "UALL"}
)
ENDS_ORDER_SPELLINGS = frozenset(
    {"select sum(val) as val, min(id) as id, max(grp) as grp"}
)
# Distinct rows keep their order when they still have the keys, which
# depends on the columns the steps before left: not said either way here.
MAY_END_ORDER = frozenset({"distinct", "select distinct grp"})


@dataclass(frozen=True)
class Step:
    keyword: str
    text: str
    # What the tables know the step as: the body, for a step definition.
    body: str = ""
    variant: bool = False

    @property
    def known_as(self) -> str:
        return self.body or self.text


Steps = tuple[Step, ...]


def all_steps(
    registry: t.Any = REGISTRY,
    instances: t.Mapping[str, tuple[str, ...]] = INSTANCES,
    variants: bool = True,
) -> list[Step]:
    steps = [
        Step(keyword, text)
        for keyword in sorted(registry.steps)
        for text in instances.get(keyword, ())
    ]
    if variants:
        steps += [
            Step(keyword, text, variant=True)
            for keyword in sorted(VARIANTS)
            for text in VARIANTS[keyword]
        ]
        steps += [
            Step(keyword, call, body, variant=True)
            for call, (keyword, body) in DEFS.items()
        ]
    return steps


def missing_instances(
    registry: t.Any, instances: t.Mapping[str, tuple[str, ...]]
) -> list[str]:
    return sorted(keyword for keyword in registry.steps if not instances.get(keyword))


# A form of a query: where a stage is forced (1 is between the first step
# and the second), and how many of the first steps are put in a query in
# parentheses (`from (from t <steps>) <steps>`; 0 for none).
@dataclass(frozen=True)
class Form:
    cuts: tuple[int, ...] = ()
    nested: int = 0

    @property
    def boundaries(self) -> tuple[int, ...]:
        """Where the rows are handed over as a stage, of either kind."""
        return (*self.cuts, *((self.nested,) if self.nested else ()))

    @property
    def name(self) -> str:
        if self.nested:
            return "nested"
        return "staged" if self.cuts else "folded"


FOLDED = Form()


def spell(steps: Steps, form: Form | t.Collection[int] = FOLDED) -> str | None:
    """The query for `steps` in `form` (or with a stage forced before each
    of the positions given).

    None when a boundary separates a bound step from the step it completes
    and anything but bound steps of its kind is between them: there is no
    such query.
    """
    if not isinstance(form, Form):
        form = Form(tuple(form))
    boundaries = form.boundaries
    parts = ["from t"]
    for position, step in enumerate(steps):
        text = step.text
        if position and position == form.nested:
            parts = ["from (" + " ".join(parts).removesuffix(" |") + ")"]
        if position in form.cuts:
            parts.append(f"stash as stage{position}")
        if step.keyword in BOUND:
            completes, written, staged = BOUND[step.keyword]
            owner = max(
                (i for i in range(position) if steps[i].keyword in completes),
                default=None,
            )
            if owner is not None and any(owner < cut <= position for cut in boundaries):
                between = steps[owner + 1 : position]
                if any(other.keyword != step.keyword for other in between):
                    return None
                text = staged + text.removeprefix(written)
        # A symbol (`& u`, `* one`) after an expression would be read as its
        # operator; the pipe says a step starts.
        parts.append(("" if text[0].isalpha() else "| ") + text)
        parts[-1] = parts[-1].replace("{n}", str(position + 1))
    query = " ".join(parts).replace("| |", "|").removesuffix(" |")
    return (_PRELUDE if any(step.body for step in steps) else "") + query


# =============================================================================
# Running one form
# =============================================================================


@dataclass(frozen=True)
class Outcome:
    """What a query did: `rows`, or why there are none.

    - "refused": ASQL raised an error of its own.
    - "rejected": DuckDB refused the SQL for what it means (a missing
      column, a HAVING without a GROUP BY).
    - "invalid": DuckDB could not parse the SQL. The compiler printed it, so
      this one is a bug whatever the other form did.
    - "crashed": anything else raised while compiling.
    """

    kind: str
    query: str
    sql: str = ""
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[t.Any, ...], ...] = ()
    detail: str = ""

    @property
    def ran(self) -> bool:
        return self.kind == "rows"

    @property
    def declined(self) -> bool:
        return self.kind in ("refused", "rejected")

    @property
    def code(self) -> str:
        """The code of ASQL's refusal, or ""."""
        return self.detail.partition(":")[0] if self.kind == "refused" else ""


def compile_(query: str, dialect: str = "duckdb") -> tuple[str, str, str]:
    """(kind, sql, detail): "sql", "refused" or "crashed"."""
    try:
        # The last statement: the ones before it are step definitions.
        return "sql", asql.transpile(query, write=dialect, plugins=PLUGINS)[-1], ""
    except ASQLError as error:
        if error.code is None:
            return "crashed", "", f"an error without a code: {error}"
        return "refused", "", f"{error.code}: {error}"
    except Exception as error:  # noqa: BLE001 (a crash is what is looked for)
        return "crashed", "", f"{type(error).__name__}: {error}"


def run(con: duckdb.DuckDBPyConnection, query: str) -> Outcome:
    kind, sql, detail = compile_(query)
    if kind != "sql":
        return Outcome(kind, query, detail=detail)
    try:
        relation = con.sql(sql)
        columns = tuple(relation.columns)
        rows = tuple(
            tuple(_plain(value) for value in row) for row in relation.fetchall()
        )
    except duckdb.ParserException as error:
        return Outcome("invalid", query, sql, detail=str(error))
    except duckdb.Error as error:
        return Outcome("rejected", query, sql, detail=str(error))
    return Outcome("rows", query, sql, columns, rows)


def _plain(value: t.Any) -> t.Any:
    return tuple(value) if isinstance(value, list) else value


def _multiset(rows: t.Iterable[tuple[t.Any, ...]]) -> list[str]:
    return sorted(repr(row) for row in rows)


def _names(columns: tuple[str, ...]) -> tuple[str, ...]:
    """Column names without the suffix DuckDB gives a repeated name when it
    leaves a CTE (`k`, `k_1`): the two forms have different CTEs."""
    seen: set[str] = set()
    names = []
    for column in columns:
        base = re.sub(r"(_\d+|:\d+)$", "", column)
        names.append(base if base in seen else column)
        seen.add(names[-1])
    return tuple(names)


def _order_keys(steps: Steps, outcome: Outcome) -> list[tuple[t.Any, ...]] | None:
    """The values of the ordering columns, row by row, when the last step
    orders the rows; else None."""
    keys = ORDERING.get(steps[-1].known_as)
    if keys is None:
        return None
    if not set(keys) <= set(outcome.columns):
        return list(outcome.rows)  # ordered by a column the result does not have
    at = [outcome.columns.index(key) for key in keys]
    return [tuple(row[index] for index in at) for row in outcome.rows]


def picks_any(steps: Steps, cuts: t.Collection[int] = ()) -> bool:
    """Whether a `distinct on` in `steps` keeps a row no one chose. Right
    after a step that sorts the rows (by keys with no ties: all of ORDERING
    end in `id`) it keeps the first of each, in every form that carries the
    order to it; not in the form that puts the sort in parentheses, whose
    rows have no order outside them."""
    nested = Form(nested=len(steps) - 1).boundaries if len(steps) > 1 else ()
    for position, step in enumerate(steps):
        if step.known_as not in PICKS_ANY:
            continue
        sorted_first = position > 0 and steps[position - 1].known_as in ORDERING
        if not sorted_first or tuple(cuts) == tuple(nested) and cuts:
            return True
    return False


def sorted_by(steps: Steps) -> Step | None:
    """The step whose ordering the result of `steps` has, read off the steps
    alone: the last step that sorts, when no step after it ends the order.
    None when the result has no order, or the steps do not say
    (`MAY_END_ORDER`)."""
    sorting = None
    for step in steps:
        if step.known_as in DIRECTIONS:
            sorting = step
        elif (
            step.keyword in ENDS_ORDER
            or step.known_as in ENDS_ORDER_SPELLINGS
            or step.known_as in MAY_END_ORDER
        ):
            sorting = None
    return sorting


def ordered_by(steps: Steps) -> tuple[bool, ...] | None:
    """The directions of the keys the result of `steps` is sorted by."""
    sorting = sorted_by(steps)
    return DIRECTIONS[sorting.known_as] if sorting is not None else None


# The names the compiler gives a column it adds to carry a key (`_o`, `_o2`,
# `__o`), and the relations of the pipeline itself: the table, the stages
# of the compiler's and of the steps (`stash as stage1`, `s1`), a walk, and
# the name given to a pivot or a query in parentheses.
# `_o`, `__o` carry a key through a stage; `_dk` out of a PostgreSQL
# DISTINCT ON (`distinct_on_order`).
_HELPER = re.compile(r"_{1,2}o\d*|_dk\d*")
_OF_THE_PIPELINE = re.compile(r"t|w|__tmp\d+|stage\d+|s\d+|_recurse_t|_ordered")


def _helpers(tree: exp.Expr) -> dict[str, exp.Expr]:
    """What each column the compiler added to carry a key holds."""
    return {
        alias.alias: alias.this
        for alias in tree.find_all(exp.Alias)
        if _HELPER.fullmatch(alias.alias)
    }


def _plain_key(key: exp.Expr, helpers: dict[str, exp.Expr]) -> str | None:
    """`key` read back to the columns of the rows the steps sorted: through
    the columns added to carry it, without the relations of the pipeline.
    None when it reads a column of another relation (a joined table)."""
    key = key.copy()
    for _ in range(5):
        columns = list(key.find_all(exp.Column))
        if any(c.table and not _OF_THE_PIPELINE.fullmatch(c.table) for c in columns):
            return None
        carried = [c for c in columns if c.name in helpers]
        for column in columns:
            column.set("table", None)
        if not carried:
            break
        for column in carried:
            replaced = helpers[column.name].copy()
            if column is key:
                key = replaced
            else:
                column.replace(replaced)
    return key.sql("duckdb")


@functools.cache
def _wanted_keys(body: str, dialect: str) -> tuple[tuple[str | None, bool], ...]:
    """The keys `from t <body>` sorts by, alone (as DuckDB has them where
    the body alone needs a schema on `dialect`, and the case gives its
    columns: `rename` after `select id, ...`)."""
    try:
        sql = asql.transpile(f"from t {body}", write=dialect, plugins=PLUGINS)[-1]
    except ASQLError:
        dialect = "duckdb"
        sql = asql.transpile(f"from t {body}", write=dialect, plugins=PLUGINS)[-1]
    # A position (`order by 2`) is the column of `t` there.
    return tuple(
        (T_COLUMNS[int(key) - 1] if key is not None and key.isdigit() else key, desc)
        for key, desc in _keys_of(sqlglot.parse_one(sql, read=dialect))
    )


def _keys_of(tree: exp.Expr) -> tuple[tuple[str | None, bool], ...]:
    order = tree.args.get("order")
    helpers = _helpers(tree)
    return tuple(
        (_plain_key(key.this, helpers), bool(key.args.get("desc")))
        for key in (order.expressions if order is not None else ())
    )


def _by_output_name(
    keys: tuple[tuple[str | None, bool], ...], tree: exp.Expr
) -> tuple[tuple[str | None, bool], ...]:
    """`keys` with what an output of the statement computes written as its
    name: `order by -abs(val)` after `select sum(val) as val` sorts by
    `ABS(SUM(val))`, which is the step's `abs(val)`."""
    outputs = {
        _plain_key(projection.this, {}): projection.alias
        for projection in tree.expressions
        if isinstance(projection, exp.Alias)
        and not (
            isinstance(projection.this, exp.Column)
            and projection.this.name == projection.alias
        )
    }

    def named(node: exp.Expr) -> exp.Expr:
        name = outputs.get(_plain_key(node.unnest(), {}))
        return exp.column(name) if name else node

    return tuple(
        (
            sqlglot.parse_one(key, read="duckdb").transform(named).sql("duckdb")
            if key is not None
            else None,
            desc,
        )
        for key, desc in keys
    )


def _by_position(
    keys: tuple[tuple[str | None, bool], ...], columns: t.Sequence[str]
) -> tuple[tuple[str | None, bool], ...]:
    """`keys` with a position (`ORDER BY 2`) written as the column of
    `columns` there."""
    return tuple(
        (
            columns[int(key) - 1]
            if key is not None and key.isdigit() and int(key) <= len(columns)
            else key,
            desc,
        )
        for key, desc in keys
    )


def _keys_of_body(step: Step) -> tuple[tuple[str | None, bool], ...]:
    """The keys of `from t <step>`, a position left as its number."""
    sql = asql.transpile(f"from t {step.known_as}", write="duckdb", plugins=PLUGINS)
    return _keys_of(sqlglot.parse_one(sql[-1], read="duckdb"))


@functools.cache
def _columns_given(steps: Steps) -> tuple[str, ...]:
    """The columns of the rows `steps` return, run on a connection of
    their own (the forms agree on them, or the case fails elsewhere)."""
    query = spell(steps)
    if query is None:
        return ()
    outcome = run(_own_connection(), query)
    return outcome.columns if outcome.ran else ()


@functools.cache
def _own_connection() -> duckdb.DuckDBPyConnection:
    return connect()


def order_problem(
    steps: Steps, sql: str, dialect: str, columns: t.Sequence[str] = ()
) -> str | None:
    """Why `sql` does not return its rows in the order `steps` ask for, or
    None. It is read off the SQL, not the rows: the statement's own SELECT
    has to have the ORDER BY, key for key. One inside a CTE or a subquery
    is no ordering of the result, though DuckDB returns the rows that way.
    `columns` are those the statement returned, when it ran.
    """
    sorting = sorted_by(steps)
    if sorting is None:
        return None
    tree = sqlglot.parse_one(sql, read=dialect)
    order = tree.args.get("order")
    if order is None:
        return f"{dialect}: the steps sort the result and the SQL has no ORDER BY of its own"
    # The keys themselves, read back through the columns that carry them
    # to the rows the step sorted, and not only their directions.
    got = _keys_of(tree)
    wanted = _wanted_keys(sorting.known_as, dialect)
    if any(
        key is not None and key.isdigit() for key, _ in (*got, *_keys_of_body(sorting))
    ):
        # A position counts the columns of the rows the sort was given, and
        # one of the statement its columns. Where those rows do not run on
        # DuckDB the query is its own error, which is checked there.
        given = _columns_given(steps[: steps.index(sorting) + 1])
        returned = tuple(columns) or _columns_given(steps)
        if not given or not returned:
            return None
        wanted = _by_position(_keys_of_body(sorting), given)
        got = _by_position(got, returned)
    if wanted not in (got, _by_output_name(got, tree)):
        return (
            f"{dialect}: sorted by {order.sql(dialect)}, read back as {got}, and "
            f"`{sorting.known_as}` sorts by {wanted}"
        )
    return None


def arbitrary_pick(steps: Steps, cuts: t.Collection[int] = ()) -> bool:
    """A `limit` or `offset` reads rows whose order is not defined, so which
    rows it keeps is not either, and the two forms need only both run:

    - after a `sample`, which leaves them in a random order;
    - in a staged form, when the stage boundary is between the `order by`
      and the step before the `limit`. A stage has no order. DuckDB reads a
      stage back in the order it was written when nothing but the `limit`
      is done to it, and that much is relied on here; a window step in
      between (`order by x | stage | rank by y | limit 3`) returns its rows
      in the window's order.

    The same holds for a step that depends on the order of rows after one
    that returns rows that tie (`REPEATS_ROWS`).
    """
    shuffled = False
    ordered_at: int | None = None
    repeated = False
    for position, step in enumerate(steps):
        if repeated and order_sensitive(step):
            return True
        repeated = (
            repeated or step.keyword in REPEATS_ROWS or step.known_as in FILLS_GAPS
        )
        if step.keyword in RANDOM_ORDER:
            shuffled = True
        elif step.known_as in ORDERING:
            shuffled = False
            ordered_at = position
        elif step.keyword in PAGING:
            if shuffled:
                return True
            if ordered_at is not None and any(
                ordered_at < cut < position for cut in cuts
            ):
                return True
    return False


# DuckDB's words for a column the rows do not have; the name is the last
# thing quoted, or the word after "column".
_NO_SUCH_COLUMN = (
    re.compile(r'Referenced column "(?P<name>[^"]+)" not found in FROM clause'),
    re.compile(r"Referenced column (?P<name>\w+) not found in FROM clause"),
    re.compile(r'Column "(?P<name>[^"]+)" in EXCLUDE list not found'),
    re.compile(r'Column "(?P<name>[^"]+)" referenced in UNPIVOT but no matching'),
    re.compile(r'Values list "[^"]+" does not have a column named "(?P<name>[^"]+)"'),
    re.compile(r'Table "[^"]+" does not have a column named "(?P<name>[^"]+)"'),
    re.compile(r'Column "(?P<name>[^"]+)" referenced that exists in the SELECT clause'),
    re.compile(r'Referenced column "(?P<name>[^"]+)" was not found because the FROM'),
)
# ... and for a position in an `order by` past the columns the rows have.
_NO_SUCH_POSITION = re.compile(
    r"ORDER term out of range - should be between 1 and (\d+)"
)
# ... and for a column that is no key of the GROUP BY a step completes.
# DuckDB names the first one it meets, which may be one the query reads
# through a `*`.
_NOT_A_KEY = re.compile(r'column "?(?P<name>\w+)"? must appear in the GROUP BY clause')


def rows_read(con: duckdb.DuckDBPyConnection, steps: Steps) -> Outcome | None:
    """The rows the step that cannot run is given: those of the longest
    run of the first steps that does run, each step reading a stage."""
    for count in range(len(steps) - 1, -1, -1):
        query = spell(steps[:count], Form(tuple(range(1, count))))
        if query is None:
            continue
        outcome = run(con, query)
        if outcome.ran:
            return outcome
    return None


def _names_a_column(outcome: Outcome) -> bool:
    first = outcome.detail.splitlines()[0] if outcome.detail else ""
    return any(pattern.search(first) for pattern in (*_NO_SUCH_COLUMN, _NOT_A_KEY))


def own_error(
    con: duckdb.DuckDBPyConnection, steps: Steps, outcome: Outcome
) -> str | None:
    """Why a rejection by the database is the query's own error, or None
    when it is not: the SQL is wrong for a query that is right."""
    first = outcome.detail.splitlines()[0] if outcome.detail else ""
    if _NO_SUCH_POSITION.search(first):
        # `order by 2` after a step that leaves one column: the query asks
        # for a column the rows it is given do not have.
        given = rows_read(con, steps)
        positions = [int(n) for n in re.findall(r"order by (\d+)", outcome.query)]
        if given is not None and positions and max(positions) > len(given.columns):
            return "a step sorts by a position past the columns it is given"
        return None
    found = _NOT_A_KEY.search(first)
    if found:
        name = found["name"].lower()
        given = rows_read(con, steps)
        if given is not None and name not in {c.lower() for c in given.columns}:
            return f"a step reads `{name}`, which the rows it is given do not have"
        if any(_key(steps[i : i + 2]) in COMPLETES for i in range(len(steps) - 1)):
            # The step completes the grouping before it (COMPLETES): it
            # reads the rows that were grouped, where `name` is no key.
            return f"a step that completes a grouping reads `{name}`, no key of it"
        return None
    for pattern in _NO_SUCH_COLUMN:
        found = pattern.search(first)
        if not found:
            continue
        given = rows_read(con, steps)
        name = found["name"].lower()
        # A name the query does not have in it is the compiler's (`_o`,
        # `_level`): reading that wrongly is no error of the query's.
        written = re.search(rf"\b{re.escape(name)}\b", outcome.query.lower())
        if (
            written
            and given is not None
            and name not in {c.lower() for c in given.columns}
        ):
            return f"a step reads `{name}`, which the rows it is given do not have"
    return None


@dataclass(frozen=True)
class Problem:
    """`kind`: "crashed" or "invalid" (no SQL, or SQL that does not parse),
    "rejected" (SQL the database refuses for a query that is right),
    "refused" (a code DECLINES does not expect of the steps),
    "one-sided" (one form is an error and the other runs), or "columns",
    "rows", "order" (both run, and return something else)."""

    kind: str
    report: str
    form: str = ""  # of a broken form: its name

    @property
    def both_ran(self) -> bool:
        return self.kind in ("columns", "rows", "order")


def difference(
    steps: Steps, folded: Outcome, staged: Outcome, cuts: t.Collection[int] = ()
) -> Problem | None:
    """How two forms that are each a query or an error of the query's own
    disagree, or None. Both being an error is agreement."""

    def problem(kind: str, what: str) -> Problem:
        return Problem(kind, _report(what, folded, staged))

    if folded.declined and staged.declined:
        return None
    if folded.code in DECLINES or staged.code in DECLINES:
        return None
    if folded.declined != staged.declined:
        declined, other = (folded, staged) if folded.declined else (staged, folded)
        which = "first" if declined is folded else "second"
        return problem(
            "one-sided",
            f"the {which} form is {declined.kind} ({declined.detail.splitlines()[0]}) "
            f"and the other returns {len(other.rows)} rows",
        )
    if _names(folded.columns) != _names(staged.columns):
        return problem("columns", "different columns")
    if picks_any(steps, cuts):
        if steps[-1].known_as in PICKS_ANY and len(folded.rows) != len(staged.rows):
            return problem("rows", "a different number of rows")
        return None
    if arbitrary_pick(steps, cuts):
        return None
    if _multiset(folded.rows) != _multiset(staged.rows):
        return problem("rows", "different rows")
    if _order_keys(steps, folded) != _order_keys(steps, staged):
        return problem("order", "different order")
    return None


def _report(what: str, *outcomes: Outcome) -> str:
    lines = [what]
    for outcome in outcomes:
        lines += [f"  {outcome.query}", f"    sql:  {outcome.sql}"]
        if outcome.ran:
            lines.append(f"    cols: {outcome.columns}")
            lines += [f"    {row}" for row in outcome.rows]
        else:
            lines.append(f"    {outcome.kind}: {outcome.detail}")
    return "\n".join(lines)


def forms(count: int) -> list[Form]:
    """The folded form, every way to force one or more stages between
    `count` steps, and the steps but the last in parentheses."""
    positions = range(1, count)
    staged = [
        Form(cuts)
        for size in range(1, count)
        for cuts in itertools.combinations(positions, size)
    ]
    return [FOLDED, *staged, *([Form(nested=count - 1)] if count > 1 else [])]


def stagings(count: int) -> list[Form]:
    return forms(count)[1:]


@dataclass(frozen=True)
class Verdict:
    """What the forms of one case did.

    `broken`: forms that are no query though the steps are (a crash, SQL
    that does not parse, SQL the database refuses). `differs`: the first
    disagreement between the folded form and another. `nothing_ran`: why,
    when no form returned rows (the codes ASQL refused with, or the
    query's own error); None when one did.
    """

    broken: tuple[Problem, ...]
    differs: Problem | None
    nothing_ran: str | None
    ran: frozenset[str] = frozenset()  # the names of the forms that ran
    folded: Outcome | None = None
    outcomes: tuple[Outcome, ...] = ()  # of every form

    @property
    def one_sided(self) -> bool:
        """The folded form runs and no other does, or the other way round;
        and the side that does not is the query's own error: no crash, and
        no SQL the database refuses for a query that is right."""
        return not self.broken and ("folded" in self.ran) != bool(self.ran - {"folded"})

    @property
    def problem(self) -> Problem | None:
        return self.broken[0] if self.broken else self.differs


def check(con: duckdb.DuckDBPyConnection, steps: Steps) -> Verdict:
    outcomes: list[tuple[Form, Outcome]] = []
    for form in forms(len(steps)):
        query = spell(steps, form)
        if query is not None:
            outcomes.append((form, run(con, query)))
    broken = []
    whys = set()
    for form, outcome in outcomes:
        if outcome.kind in ("invalid", "crashed"):
            report = _report(f"{form.name} form: {outcome.kind}", outcome)
            broken.append(Problem(outcome.kind, report, form.name))
        elif outcome.kind == "rejected":
            if own_error(con, steps, outcome) is None:
                what = (
                    f"{form.name} form: the database rejects the SQL, and the "
                    "column it names is one the step is given"
                    if _names_a_column(outcome)
                    else f"{form.name} form: the database rejects the SQL"
                )
                broken.append(Problem("rejected", _report(what, outcome), form.name))
            else:
                whys.add("a step reads a column the rows it is given do not have")
        elif outcome.kind == "refused":
            unexpected = unexpected_refusal(steps, outcome, form.name)
            if unexpected:
                report = _report(f"{form.name} form: {unexpected}", outcome)
                broken.append(Problem("refused", report, form.name))
            whys.add(outcome.code)
    folded = outcomes[0][1]
    differs = None
    for form, outcome in outcomes[1:]:
        if {folded.kind, outcome.kind} & {"invalid", "crashed"}:
            continue
        differs = difference(steps, folded, outcome, form.boundaries)
        if differs:
            break
    ran = frozenset(form.name for form, outcome in outcomes if outcome.ran)
    nothing_ran = None if ran else "; ".join(sorted(whys))
    every = tuple(outcome for _, outcome in outcomes)
    return Verdict(tuple(broken), differs, nothing_ran, ran, folded, every)


# =============================================================================
# Where the two forms are not expected to agree
# =============================================================================

Key = tuple[str, ...]  # the step texts, `{n}` unfilled

# Where the compiler declines to fold and says so. Each code is expected
# for the shapes listed with it and no others: a refusal with a code in a
# case that has none of its shapes is a failure (`unexpected_refusal`). A
# shape is a sequence of kinds of step that the steps of the case have in
# that order (`Shape.adjacent`: one right after the other). The form that is
# refused has no rows to compare; the other forms of the same steps are
# still compared.

_JOIN_KEYWORDS = frozenset(
    {
        "JOIN",
        "LEFT",
        "RIGHT",
        "FULL",
        "CROSS",
        "ASQL_INNER_JOIN",
        "ASQL_QMARK_JOIN",
        "ASQL_FULL_JOIN",
        "ASQL_CROSS_JOIN",
    }
)
_SHADOWING_SORTS = frozenset(
    DEFS[call][1] for call in ("shadowed3()", "renamed3()", "reselected3()")
)


@dataclass(frozen=True)
class Kind:
    """A kind of step: by keyword, or by spelling (what the tables know the
    step as), or any but some."""

    keywords: frozenset[str] = frozenset()
    spellings: frozenset[str] = frozenset()
    but: bool = False  # any step that is none of these

    def __call__(self, step: Step) -> bool:
        named = step.keyword in self.keywords or step.known_as in self.spellings
        return named != self.but


ANY = Kind(but=True)
JOINS = Kind(_JOIN_KEYWORDS)
JOINS_OR_EXPLODE = Kind(_JOIN_KEYWORDS | {"EXPLODE"})
# Steps that name a column of the rows they are given in a `*` they write.
BY_NAME_IN_A_STAR = Kind(
    frozenset({"EXCEPT", "RENAME", "REPLACE"}),
    frozenset({DEFS["shadowed3()"][1], DEFS["renamed3()"][1]}),
)
SHADOWING_SORTS = Kind(spellings=_SHADOWING_SORTS)
# Steps that give the rows other columns than the `*` they read.
OTHER_COLUMNS = Kind(
    frozenset({"SELECT", "EXCEPT", "RENAME", "REPLACE"}), _SHADOWING_SORTS
)
RECURSE = Kind(frozenset({"RECURSE"}))
NOT_A_WHERE = Kind(frozenset({"WHERE"}), but=True)
PIVOTS = Kind(frozenset({"PIVOT", "UNPIVOT"}))
GROUPS = Kind(frozenset({"GROUP BY", "SPINE"}))
HAVING = Kind(frozenset({"HAVING"}))
NOT_A_GROUPING = Kind(frozenset({"GROUP BY", "SPINE"}), but=True)
BARE_GROUP = Kind(spellings=frozenset({"group by grp"}))
POSITIONAL = Kind(spellings=frozenset({"order by 2 desc, 1", _UNNAMED}))
# A position on a column auto-alias names when the query is compiled: while
# the steps are read it has no name yet.
UNNAMED = Kind(spellings=frozenset({_UNNAMED}))
_STASH_READ = "stash as s{n} where s{n}.id > 0"
FILTERS = Kind(frozenset({"WHERE"}), frozenset({_STASH_READ}))
DWRAP = Kind(frozenset({"DWRAP"}))
DISTINCT_GRP = Kind(spellings=frozenset({"select distinct grp"}))
# Sorts by a key `select distinct grp` does not have.
SORTS_BY_OTHER = Kind(
    spellings=frozenset(
        spelling for spelling, keys in ORDERING.items() if set(keys) != {"grp"}
    )
)
SORTS_BY_VAL = Kind(spellings=frozenset(s for s, k in ORDERING.items() if "val" in k))
REPLACES_VAL = Kind(
    spellings=frozenset(
        {
            "replace val with 100 - val",
            "replace val with 100 - val, w with w + 1",
            "replace val with sum(val) over (partition by grp)",
            "replace val with running_sum(val) over (order by id)",
        }
    )
)


@dataclass(frozen=True)
class Shape:
    kinds: tuple[Kind, ...]
    adjacent: bool = False
    # Also when it starts the query (`having` with nothing before it).
    or_first: bool = False
    # Only in these forms (`Form.name`); every form when empty.
    forms: frozenset[str] = frozenset()

    def found_in(self, steps: Steps, form: str = "folded") -> bool:
        if self.forms and form not in self.forms:
            return False
        if self.or_first and self.kinds[-1](steps[0]):
            return True
        if self.adjacent:
            width = len(self.kinds)
            return any(
                all(
                    kind(step)
                    for kind, step in zip(self.kinds, steps[i : i + width], strict=True)
                )
                for i in range(len(steps) - width + 1)
            )
        at = 0
        for step in steps:
            if at < len(self.kinds) and self.kinds[at](step):
                at += 1
        return at == len(self.kinds)


DECLINES: dict[str, tuple[str, tuple[Shape, ...]]] = {
    "ERR-RECURSE-AFTER-STEP": (
        "`recurse` walks a table, not the rows of a step",
        (Shape((NOT_A_WHERE, RECURSE)),),
    ),
    "ERR-RECURSE-NEEDS-TABLE": (
        "`recurse` walks a table, not the rows of a step",
        (
            Shape((NOT_A_WHERE, RECURSE)),
            # `from (from t where ...) recurse(...)`: the rows of a query in
            # parentheses.
            Shape((ANY, RECURSE), forms=frozenset({"nested"})),
        ),
    ),
    "ERR-RECURSE-OVER-RECURSE": (
        "the rows of a `recurse` have a `_level` already",
        (Shape((RECURSE, RECURSE)),),
    ),
    "ERR-STAR-COLUMN-NEEDS-TABLE": (
        "`except`, `rename` and `replace` after a join ask which table the column is in",
        (Shape((JOINS, BY_NAME_IN_A_STAR)),),
    ),
    "ERR-ORDER-KEY-NEEDS-TABLE": (
        "an `order by` before a `select` that reuses the name, over a join",
        (
            Shape((JOINS_OR_EXPLODE, SHADOWING_SORTS)),
            Shape((SORTS_BY_VAL, JOINS, REPLACES_VAL)),
        ),
    ),
    "ERR-ORDER-NOT-KEPT": (
        "rows read back in an order they cannot be sorted by",
        (
            # A position in columns the stage does not know by name, read
            # by a step that gives the rows others.
            Shape((POSITIONAL, OTHER_COLUMNS)),
            # Distinct rows of a plugin's step, sorted by a key they lack.
            Shape((SHADOWING_SORTS, DWRAP)),
            # ... or by one that has no name yet.
            Shape((UNNAMED, DWRAP)),
            # Distinct rows sorted by a key they lack, read back in order.
            Shape((DISTINCT_GRP, SORTS_BY_OTHER)),
        ),
    ),
    "ERR-STEP-AFTER-BARE-GROUP": (
        "a `group by` without a block awaits its `select`",
        (Shape((BARE_GROUP, ANY), adjacent=True),),
    ),
    "ERR-HAVING-WITHOUT-GROUP": (
        "`having` belongs to the `group by` before it: a stage of the user's "
        "between the two takes it away, and is refused",
        (
            Shape((NOT_A_GROUPING, HAVING), adjacent=True, or_first=True),
            Shape((GROUPS, ANY, HAVING)),
        ),
    ),
    "ERR-PIVOT-GROUP-WITH-AGGREGATES": (
        "`pivot ... group by` takes keys only",
        (Shape((PIVOTS, GROUPS), adjacent=True),),
    ),
    "ERR-PIVOT-GROUP-KEY-NOT-COLUMN": (
        "`pivot ... group by` takes columns only",
        (Shape((PIVOTS, GROUPS), adjacent=True),),
    ),
    "ERR-JOIN-OUTER-AFTER-WHERE": (
        "a right or full join after a join and a `where`: the filter cannot "
        "be kept on the left side alone",
        (
            Shape((JOINS, Kind(frozenset({"WHERE"})), JOINS)),
            # A `where` and then two joins, the second outer: refused too,
            # with the same message (which says the joins came first).
            Shape((FILTERS, JOINS, JOINS)),
        ),
    ),
}


def unexpected_refusal(
    steps: Steps, outcome: Outcome, form: str = "folded"
) -> str | None:
    """Why the refusal `outcome`, of `steps` in the form named `form`, is
    not one DECLINES expects, or None when it is."""
    if outcome.kind != "refused":
        return None
    entry = DECLINES.get(outcome.code)
    if entry is None:
        return f"{outcome.code} is not a code the steps are expected to be refused with"
    if not any(shape.found_in(steps, form) for shape in entry[1]):
        return (
            f"{outcome.code} is not expected of these steps (DECLINES lists its shapes)"
        )
    return None


# The language defines the folded pair as one construct. Both forms have
# to run and return something else, so an entry that starts to agree, or to
# fail, has to be removed from here.
_PAGING_PAIR = "`limit N offset M` is SQL's pair: skip M rows, then keep N"
_RECURSE_START = (
    "`where ... recurse(...)`: the `where` picks the rows the walk starts "
    "from, and the walk reads the whole table"
)
_ORDER_COMPLETES = (
    "`order by` completes the SELECT it follows, as in SQL: it may name a "
    "column the `select` before it dropped"
)
_QUALIFY_COMPLETES = (
    "`qualify` completes the SELECT it follows, as in SQL: its windows read "
    "the columns that SELECT read, not the ones it made"
)
_QUALIFY = "qualify row_number() over (partition by grp order by -val, id) = 1"
_GROUP = "group by grp (sum(val) as val, min(id) as id)"
_AGGREGATES = "select sum(val) as val, min(id) as id, max(grp) as grp"
_SPINE = "spine by d (sum(val) as val, min(id) as id, min(grp) as grp)"
_GROUP_SELECT = (
    "`group by k select ...` is one construct: the `select` is the "
    "projection of the grouping"
)
_PIVOT_KEYS = "`pivot ... group by keys` is one construct: the keys of the pivot"

_REPLACES = (
    "replace val with 100 - val",
    "replace val with 100 - val, w with w + 1",
    "replace val with sum(val) over (partition by grp)",
    "replace val with running_sum(val) over (order by id)",
    "select id, grp, 100 - val as val",
)
_STARTS = ("where val > 25", "where grp = 'a' or id > 6")
_WALKS = ("recurse(parent_id)", "recurse(parent_id, 2)")
_PIVOTS = (
    "pivot sum(w) by kind values ('x', 'y')",
    "pivot (sum(w) for kind in ('x', 'y'))",
)

BY_DESIGN: dict[Key, str] = {
    ("limit 3", "offset 2"): _PAGING_PAIR,
    **{
        (DEFS[call][1], "offset 2"): _PAGING_PAIR
        for call in ("sorted3()", "shadowed3()", "renamed3()", "reselected3()")
    },
    **{(start, walk): _RECURSE_START for start in _STARTS for walk in _WALKS},
    **{(replace, _QUALIFY): _QUALIFY_COMPLETES for replace in _REPLACES},
    **{(pivot, "group by grp"): _PIVOT_KEYS for pivot in _PIVOTS},
}

# The same, where one of the two readings is an error of the query's own
# that the database reports, and the other runs: `select grp order by id`
# sorts by a column a stage would not have; a QUALIFY after a `group by`
# block reads the columns that SELECT read, which are not grouped. Checked
# to be exactly that: one side runs, the other is rejected, nothing crashes.
_DROPS = ("select grp", "select distinct grp")
_SORTS = (
    "order by id",
    "order by -val, id",
    "order by val desc nulls last, id",
    "order by -abs(val), id",
    # A plugin's step that sorts, and says it completes the SELECT.
    "highest 2 by id",
    "best 2 by id",
)
_GROUPED = (
    _GROUP,
    "group by grp, kind (sum(val) as val, min(id) as id, # as n{n})",
    _AGGREGATES,
    _SPINE,
    "spine by d, grp (sum(val) as val, min(id) as id)",
)

COMPLETES: dict[Key, str] = {
    **{
        (drop, sort): _ORDER_COMPLETES
        for drop in _DROPS
        for sort in _SORTS
        # `highest` declares nothing it writes: after a DISTINCT it reads a stage.
        if (drop, sort) != ("select distinct grp", "highest 2 by id")
    },
    ("select grp", DEFS["sorted3()"][1]): _ORDER_COMPLETES,
    ("select grp", _QUALIFY): _QUALIFY_COMPLETES,
    **{(grouped, _QUALIFY): _QUALIFY_COMPLETES for grouped in _GROUPED},
    ("group by grp", _AGGREGATES): _GROUP_SELECT,
    ("group by grp", "select * |"): _GROUP_SELECT
    + "; `select *` of one is SQL's own error",
}

# Compiler bugs that are known and open. Strict: a fix has to remove the entry.
XFAIL: dict[Key, str] = {
    # <known>
    # </known>
}


def _key(steps: Steps) -> Key:
    """What the tables know the steps as: a step definition is its body."""
    return tuple(step.known_as for step in steps)


def _texts(steps: Steps) -> Key:
    return tuple(step.text for step in steps)


def _id(steps: Steps) -> str:
    return " | ".join(step.text for step in steps)


def _pairs() -> list[Steps]:
    """Every pair of the spellings in INSTANCES; a variant with each of
    those, in both orders, and with itself."""
    steps = all_steps()
    return [
        (first, second)
        for first in steps
        for second in steps
        if not (first.variant and second.variant) or first == second
    ]


PAIRS: list[Steps] = _pairs()

# Triples: one in this many, chosen by a hash of the triple's own text, so
# that a new step or spelling adds triples and moves none.
_ONE_TRIPLE_IN = 300


def _sampled(steps: Steps) -> bool:
    digest = hashlib.sha256(_id(steps).encode()).digest()
    return int.from_bytes(digest[:8], "big") % _ONE_TRIPLE_IN == 0


def _triples(steps: t.Sequence[Step] | None = None) -> list[Steps]:
    return [
        triple
        for triple in itertools.product(steps or all_steps(), repeat=3)
        if _sampled(triple)
    ]


TRIPLES: list[Steps] = _triples()

# `just test` runs one case in this many, chosen by the same hash, and
# `just slow` (its own CI job) the rest: the whole matrix takes minutes.
_ONE_QUICK_IN = 8


def _quick(steps: Steps) -> bool:
    digest = hashlib.sha256(_id(steps).encode()).digest()
    return int.from_bytes(digest[8:16], "big") % _ONE_QUICK_IN == 0


def _params(cases: list[Steps]) -> list[t.Any]:
    params = []
    for steps in cases:
        marks = [] if _quick(steps) else [pytest.mark.slow]
        if _texts(steps) in XFAIL:
            marks.append(pytest.mark.xfail(reason=XFAIL[_texts(steps)], strict=True))
        params.append(pytest.param(steps, id=_id(steps), marks=marks))
    return params


def _construct_inside(steps: Steps) -> bool:
    """A triple with a pair in it that the language reads as one construct:
    its forms are not expected to agree."""
    return len(steps) > 2 and any(
        _key(steps[i : i + 2]) in BY_DESIGN or _key(steps[i : i + 2]) in COMPLETES
        for i in range(len(steps) - 1)
    )


# A column the compiler added to carry a key, by a name the tables do not
# have (they have `_o`): never returned.
_ADDED = re.compile(r"__o\d*|_o\d+")


def _assert_contract(con: duckdb.DuckDBPyConnection, steps: Steps) -> None:
    verdict = check(con, steps)
    key = _key(steps)
    if verdict.folded is not None and verdict.folded.ran:
        unordered = order_problem(
            steps, verdict.folded.sql, "duckdb", verdict.folded.columns
        )
        assert unordered is None, _report(unordered, verdict.folded)
    for outcome in verdict.outcomes:
        added = [name for name in outcome.columns if _ADDED.fullmatch(name)]
        assert not added, _report(f"returns the compiler's {added}", outcome)
    if _construct_inside(steps):
        # Nothing to compare, and a form may be the query's own error; it
        # may still not crash, nor print SQL the database does not take.
        assert not verdict.broken, verdict.broken[0].report
        return
    if key in BY_DESIGN:
        assert not verdict.broken, verdict.broken[0].report
        assert verdict.differs is not None and verdict.differs.both_ran, (
            f"`{_id(steps)}` is listed in BY_DESIGN ({BY_DESIGN[key]}), which is "
            "for forms that both run and return something else; these "
            + ("agree" if verdict.differs is None else verdict.differs.report)
        )
        return
    if key in COMPLETES:
        assert verdict.one_sided, (
            f"`{_id(steps)}` is listed in COMPLETES ({COMPLETES[key]}), which is "
            "for a folded form that runs beside staged ones the database "
            f"rejects, or the reverse; the forms that ran: {sorted(verdict.ran)}"
            + "".join("\n" + p.report for p in verdict.broken)
        )
        return
    problem = verdict.problem
    assert problem is None, problem.report
    if verdict.nothing_ran is not None:
        pytest.skip(f"no form is a query: {verdict.nothing_ran}")


class TestFoldingContract:
    def test_every_step_has_an_instance(self) -> None:
        missing = missing_instances(REGISTRY, INSTANCES)
        assert not missing, (
            f"no spelling in INSTANCES for the step(s) {missing}: add one or more "
            "to tests/execution/test_step_folding.py, so the folding contract "
            "covers them"
        )

    def test_a_step_without_an_instance_is_reported(self) -> None:
        extra = asql.Plugin("extra")
        extra.step("shuffle")(lambda p, query: query)
        registry = ASQL.with_plugins([*PLUGINS, extra]).REGISTRY
        assert missing_instances(registry, INSTANCES) == ["SHUFFLE"]

    def test_the_tables_name_spellings_that_exist(self) -> None:
        steps = all_steps()
        known = {step.known_as for step in steps}
        for table in (BY_DESIGN, COMPLETES):
            for key in table:
                assert set(key) <= known, key
        for key in XFAIL:
            assert set(key) <= {step.text for step in steps}, key
        assert set(ORDERING) | PICKS_ANY | FILLS_GAPS <= known
        assert set(VARIANTS) <= set(REGISTRY.steps)
        assert {keyword for keyword, _ in DEFS.values()} <= set(REGISTRY.steps)
        assert {body for _, body in DEFS.values()} <= known

    def test_the_decline_codes_exist(self) -> None:
        assert set(DECLINES) <= set(REGISTRY.diagnostics)

    def test_a_refusal_is_expected_only_of_its_shapes(self) -> None:
        by = {step.text: step for step in all_steps()}
        refused = Outcome("refused", "", detail="ERR-ORDER-NOT-KEPT: ...")
        # A position, then a step that gives the rows other columns.
        positional = (by["order by 2 desc, 1"], by["select grp"])
        assert unexpected_refusal(positional, refused) is None
        # The same code for any other pair is a failure, as is a code no
        # shape lists.
        assert unexpected_refusal((by["limit 3"], by["where val > 25"]), refused)
        other = Outcome("refused", "", detail="ERR-SOMETHING: ...")
        assert unexpected_refusal((by["limit 3"], by["where val > 25"]), other)

    @pytest.mark.parametrize("step", all_steps(), ids=lambda step: step.text)
    def test_every_spelling_runs_alone(
        self, con: duckdb.DuckDBPyConnection, step: Step
    ) -> None:
        if step.keyword in BOUND:
            pytest.skip("completes another step")
        query = spell((step,))
        assert query is not None
        outcome = run(con, query)
        assert outcome.ran, _report("not a query on its own", outcome)

    def test_a_new_spelling_moves_no_triple(self) -> None:
        # Without one spelling, the triples are the same ones less those
        # that had it: the sample is a property of each triple, not of its
        # place in the list.
        gone = "limit 3"
        fewer = _triples([step for step in all_steps() if step.text != gone])
        assert fewer == [
            triple for triple in TRIPLES if all(step.text != gone for step in triple)
        ]
        assert len(fewer) < len(TRIPLES)

    def test_the_quick_cases_are_a_share_of_the_matrix(self) -> None:
        cases = [*PAIRS, *TRIPLES]
        quick = sum(map(_quick, cases))
        assert 0.08 * len(cases) < quick < 0.18 * len(cases)

    def test_an_ordering_left_inside_a_stage_is_seen(self) -> None:
        by = {step.text: step for step in all_steps()}
        steps = (by["order by id"], by["limit 3"], by["where val > 25"])
        inside = (
            "WITH __tmp1 AS (SELECT * FROM t ORDER BY id LIMIT 3) "
            "SELECT * FROM __tmp1 WHERE val > 25"
        )
        assert order_problem(steps, inside, "duckdb") is not None
        assert order_problem(steps, inside + " ORDER BY id", "duckdb") is None
        assert order_problem(steps, inside + " ORDER BY id DESC", "duckdb") is not None
        # No ordering is asked of groups, nor of rows sorted by nothing.
        assert ordered_by((by["order by id"], by["group by grp"])) is None
        assert ordered_by((by["limit 3"], by["where val > 25"])) is None
        assert ordered_by((by["order by -val, id"], by["limit 3"])) == (True, False)

    def test_a_rejection_that_names_the_compiler_s_column_is_no_error_of_the_query(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        by = {step.text: step for step in all_steps()}
        steps = (by["select grp"], by["where val > 25"])
        outcome = run(con, t.cast(str, spell(steps)))
        invented = Outcome(
            "rejected",
            outcome.query,
            outcome.sql,
            detail='Binder Error: Referenced column "_zz" not found in FROM clause!',
        )
        assert own_error(con, steps, outcome) is not None
        assert own_error(con, steps, invented) is None

    def test_a_rejection_is_the_query_s_own_error_only_for_a_missing_column(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        by = {step.text: step for step in all_steps()}
        dropped = (by["select grp"], by["where val > 25"])
        outcome = run(con, t.cast(str, spell(dropped)))
        assert outcome.kind == "rejected"
        assert own_error(con, dropped, outcome) is not None
        # The same words from the database, for a column the rows do have.
        kept = (by["select id, grp, val"], by["where val > 25"])
        assert own_error(con, kept, outcome) is None

    @pytest.mark.parametrize("steps", _params(PAIRS))
    def test_pair(self, con: duckdb.DuckDBPyConnection, steps: Steps) -> None:
        _assert_contract(con, steps)

    @pytest.mark.parametrize("steps", _params(TRIPLES))
    def test_triple(self, con: duckdb.DuckDBPyConnection, steps: Steps) -> None:
        _assert_contract(con, steps)


# =============================================================================
# What the contract found, on rows that show it
# =============================================================================
# `t` has no two rows alike, so some wrong foldings return the right rows
# there. `dup` has: (1, 'a') twice and (2, 'a'), (3, 'b') once.


@pytest.fixture(scope="module")
def dup() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.sql(
        "create table dup as select * from (values (1, 'a'), (1, 'a'), (2, 'a'), "
        "(3, 'b')) v(x, g); create table names as select * from (values "
        "('a', 'A'), ('a', 'A')) v(g, name);"
        "create table a as select * from range(1, 6) v(x);"
        "create table b as select * from range(11, 16) v(x);"
    )
    return con


def _rows(con: duckdb.DuckDBPyConnection, query: str, **kw: t.Any) -> list[t.Any]:
    return sorted(con.sql(asql.transpile(query, **kw)[0]).fetchall(), key=repr)


class TestDistinctRowsAreReadByTheNextStep:
    """`distinct` used to stay on the SELECT a later step was merged into,
    where SQL applies it last: `distinct select g` was `SELECT DISTINCT g`."""

    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            # three distinct rows, their `g`
            ("distinct select g", [("a",), ("a",), ("b",)]),
            ("distinct group by g (count(*) as n)", [("a", 2), ("b", 1)]),
            ("distinct number by x as n", [(1, "a", 1), (2, "a", 2), (3, "b", 3)]),
            ("distinct extend x * 2 as y", [(1, "a", 2), (2, "a", 4), (3, "b", 6)]),
            ("distinct except x", [("a",), ("a",), ("b",)]),
            # each distinct row of `a` meets both rows of `names`
            (
                "distinct join names on dup.g = names.g select x",
                [(1,), (1,), (2,), (2,)],
            ),
        ],
    )
    def test_reads_the_distinct_rows(
        self, dup: duckdb.DuckDBPyConnection, steps: str, expected: list[t.Any]
    ) -> None:
        assert _rows(dup, f"from dup {steps}") == expected

    def test_distinct_still_completes_the_select_before_it(self) -> None:
        assert asql.transpile("from dup select g distinct order by g") == [
            "SELECT DISTINCT g FROM dup ORDER BY g NULLS FIRST"
        ]


class TestOrderByIsNotCarriedIntoALaterStep:
    def test_a_second_order_by_sorts_again(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        # Was ORDER BY g, x DESC: the second key only broke ties of the first.
        sql = asql.transpile("from dup select x, g distinct order by g order by -x")[0]
        assert dup.sql(sql).fetchall() == [(3, "b"), (2, "a"), (1, "a")]

    def test_group_by_after_order_by(self, dup: duckdb.DuckDBPyConnection) -> None:
        # Was GROUP BY g ORDER BY x, which no database takes.
        assert _rows(dup, "from dup order by x group by g (count(*) as n)") == [
            ("a", 3),
            ("b", 1),
        ]

    def test_the_groups_are_not_sorted_by_an_alias_of_the_block(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        sql = asql.transpile("from dup order by x group by g (min(x) as x)")[0]
        grouped = sqlglot.parse_one(sql, read="duckdb")
        assert grouped.args.get("group") and not grouped.args.get("order")
        assert _rows(dup, "from dup order by x group by g (min(x) as x)") == [
            ("a", 1),
            ("b", 3),
        ]


class TestASecondQualifyReadsTheRowsTheFirstKept:
    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            # The dedupe keeps (2, a) and (3, b); the first of those by x.
            # Was one QUALIFY with both conditions: no row.
            (
                "per g first by -x qualify row_number() over (order by x) = 1",
                [(2, "a")],
            ),
        ],
    )
    def test_a_window_in_qualify(
        self, dup: duckdb.DuckDBPyConnection, steps: str, expected: list[t.Any]
    ) -> None:
        assert _rows(dup, f"from dup {steps}") == expected

    def test_qualify_after_distinct_reads_a_stage(self) -> None:
        sql = asql.transpile("from dup distinct qualify row_number() over () = 1")[0]
        assert sql.startswith("WITH __tmp1 AS (SELECT DISTINCT * FROM dup)")

    def test_qualify_completes_the_select_it_follows(self) -> None:
        # As in SQL: the window reads `x`, which the select leaves out.
        assert asql.transpile(
            "from dup select g qualify row_number() over (partition by g order by x) = 1"
        ) == [
            "SELECT g FROM dup QUALIFY ROW_NUMBER() OVER "
            "(PARTITION BY g ORDER BY x NULLS FIRST) = 1"
        ]


class TestSelectOfAllTheRows:
    """A `select` may follow a `limit` or an `order by` on the same SELECT
    when it computes each output row from one row. With an aggregate or a
    window function it reads all the rows so far."""

    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            # Was SELECT COUNT(*) FROM a LIMIT 3: five.
            ("limit 3 select count(*) as n", [(3,)]),
            ("offset 3 select count(*) as n", [(2,)]),
            # Was numbered over the five rows, then cut: 5, 4, 3.
            (
                "limit 3 select x, row_number() over (order by -x) as r",
                [(1, 3), (2, 2), (3, 1)],
            ),
            # Was SELECT SUM(x) FROM a ORDER BY x, which no database takes.
            ("order by x select sum(x) as s", [(15,)]),
            ("limit 3 select distinct x * 0 as z", [(0,)]),
        ],
    )
    def test_reads_the_rows_so_far(
        self, dup: duckdb.DuckDBPyConnection, steps: str, expected: list[t.Any]
    ) -> None:
        assert _rows(dup, f"from a {steps}") == expected

    def test_a_row_wise_select_still_folds(self) -> None:
        assert asql.transpile("from a order by x limit 3 select x * 2 as y") == [
            "SELECT x * 2 AS y FROM a ORDER BY x NULLS FIRST LIMIT 3"
        ]

    def test_the_select_of_a_group_by_is_its_projection(self) -> None:
        assert asql.transpile("from dup group by g select g, count(*) as n") == [
            "SELECT g, COUNT(*) AS n FROM dup GROUP BY g"
        ]


class TestSelectDistinctOn:
    def test_keeps_its_on(self, dup: duckdb.DuckDBPyConnection) -> None:
        # Was SELECT DISTINCT (g) AS g, x: a row for each (g, x).
        query = "from dup select distinct on (g) g, x"
        assert asql.transpile(query) == ["SELECT DISTINCT ON (g) g, x FROM dup"]
        assert [g for g, _ in _rows(dup, query)] == ["a", "b"]


class TestAPivotInsideAJoinedSubquery:
    """`join b pivot ...` leaves the pivot to be the next step. A query in
    parentheses in the joined source is a query of its own: its pivots are
    its own."""

    ON = "as bb on dup.g = bb.g select dup.x, bb.g"

    @pytest.mark.parametrize(
        "source",
        [
            "(from names pivot count(*) by name values ('A') group by g)",
            "(select * from names pivot (count(*) for name in ('A')))",
        ],
    )
    def test_is_that_subquery_s(
        self, dup: duckdb.DuckDBPyConnection, source: str
    ) -> None:
        # Was ERR-SYNTAX: Expecting ).
        rows = _rows(dup, f"from dup & {source} {self.ON}")
        assert rows == [(1, "a"), (1, "a"), (2, "a")]

    def test_after_the_subquery_it_is_the_next_step(self) -> None:
        (sql,) = asql.transpile(
            "from dup & (from names) as bb on dup.g = bb.g "
            "pivot count(*) by name values ('A')"
        )
        tree = sqlglot.parse_one(sql, read="duckdb")
        assert not any(join.this.args.get("pivots") for join in tree.find_all(exp.Join))


class TestSelectDistinctAfterALimit:
    def test_reads_the_rows_kept(self, dup: duckdb.DuckDBPyConnection) -> None:
        # Was SELECT DISTINCT g FROM dup ORDER BY x LIMIT 2: the distinct
        # `g` of every row, two of them (and no query at all on PostgreSQL).
        query = "from dup order by x limit 2 select distinct g"
        assert _rows(dup, query) == [("a",)]

    def test_distinct_on(self, dup: duckdb.DuckDBPyConnection) -> None:
        query = "from dup order by -x limit 1 select distinct on (g) g, x"
        assert _rows(dup, query) == [("b", 3)]

    def test_without_a_limit_it_is_one_select(self) -> None:
        assert asql.transpile("from dup where x > 1 select distinct g") == [
            "SELECT DISTINCT g FROM dup WHERE x > 1"
        ]


class TestReplaceWithAWindowFunction:
    """`replace` sets output columns, each from one row, so it may follow a
    `limit` on the same SELECT. With a window function it reads all the
    rows so far, as `extend` and `select` do."""

    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            # Was SUM(x) OVER () ... LIMIT 2: the sum of the five rows.
            ("order by x limit 2 replace x with sum(x) over ()", [(3,), (3,)]),
            ("order by x offset 3 replace x with sum(x) over ()", [(9,), (9,)]),
            ("order by x limit 2 replace x with running_sum(x)", [(1,), (3,)]),
            ("distinct replace x with count(*) over ()", [(5,)] * 5),
        ],
    )
    def test_reads_the_rows_so_far(
        self, dup: duckdb.DuckDBPyConnection, steps: str, expected: list[t.Any]
    ) -> None:
        assert _rows(dup, f"from a {steps}") == expected

    def test_a_row_wise_replace_still_folds(self) -> None:
        assert asql.transpile("from a order by x limit 2 replace x with x * 2") == [
            "SELECT * EXCLUDE (x), x * 2 AS x FROM a ORDER BY a.x NULLS FIRST LIMIT 2"
        ]


class TestAGroupByWithNoBlockNearAPivot:
    """`pivot ... group by keys` is the pivot's own construct. A `group by`
    with no block that is not that one is the distinct keys, as anywhere."""

    @pytest.mark.parametrize(
        "steps",
        [
            # Was SELECT * FROM t UNPIVOT(...) GROUP BY grp: an unpivot was
            # taken for a pivot, and the `*` left for a pass that skips it.
            "unpivot p1, q1 into name, value group by grp",
            # The pivot is in the stage the second `group by` reads.
            "pivot sum(w) by kind values ('x', 'y') group by grp group by grp",
            "pivot sum(w) by kind values ('x', 'y') stash as s group by grp",
            "join (from u pivot count(*) by label values ('A') group by g) as uu "
            "on grp = uu.g group by grp",
        ],
    )
    def test_is_the_distinct_keys(
        self, con: duckdb.DuckDBPyConnection, steps: str
    ) -> None:
        relation = con.sql(asql.transpile(f"from t {steps}")[0])
        assert relation.columns == ["grp"]
        assert len(relation.fetchall()) in (2, 5)  # 2 after the inner join

    def test_a_pivot_after_an_unpivot_reads_its_rows(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        # Both were read with the table, FROM t UNPIVOT(...) PIVOT(...), and
        # the `group by` of the pivot was left as GROUP BY id over a `*`.
        query = (
            "from t unpivot p1, q1 into name, value "
            "pivot sum(value) by name values ('p1', 'q1') group by id order by id"
        )
        rows = con.sql(asql.transpile(query)[0]).fetchall()
        assert rows[:2] == [(1, 1, 2), (2, 2, 3)]
        assert len(rows) == 12


class TestHavingBelongsToItsGroupBy:
    @pytest.mark.parametrize(
        "query",
        [
            # Was applied to the groups of the `group by` after it.
            "from dup having x > 1 group by g (sum(x) as x)",
            "from dup having x > 1",
            "from dup where x > 0 having x > 1",
            # The limit closed the grouped query.
            "from dup group by g (sum(x) as x) limit 1 having x > 1",
        ],
    )
    def test_a_having_with_no_group_by_is_refused(self, query: str) -> None:
        with pytest.raises(ASQLError) as refused:
            asql.transpile(query)
        assert refused.value.code == "ERR-HAVING-WITHOUT-GROUP"

    def test_after_its_group_by(self, dup: duckdb.DuckDBPyConnection) -> None:
        query = "from dup group by g (sum(x) as x) order by g having x > 3"
        assert _rows(dup, query) == [("a", 4)]


class TestStarAfterAJoinHasEverySource:
    """`*` over a join is written `a.*, b.*`. A source that is not a plain
    table was left out of that list, and its columns out of the result."""

    def test_a_subquery_source(self, dup: duckdb.DuckDBPyConnection) -> None:
        # The `where` before a right join makes the left side a subquery.
        # Was SELECT names.*, n2.*: no `x`.
        query = (
            "from dup where x > 1 right join names on dup.g = names.g "
            "join names as n2 on names.g = n2.g select x"
        )
        assert _rows(dup, query) == [(2,)] * 4
        star = query.removesuffix(" select x")
        assert dup.sql(asql.transpile(star)[0]).columns[:2] == ["x", "g"]

    def test_an_exploded_column(self, dup: duckdb.DuckDBPyConnection) -> None:
        dup.sql("create or replace table lists as select 'a' as g, [1, 2] as xs")
        query = "from lists join names on lists.g = names.g explode xs as x"
        relation = dup.sql(asql.transpile(query)[0])
        assert relation.columns == ["g", "xs", "g", "name", "x"]
        assert len(relation.fetchall()) == 4
        # Straight after `from`, where the UNNEST is read with the table.
        query = "from lists explode xs as x join names on lists.g = names.g"
        assert dup.sql(asql.transpile(query)[0]).columns == [
            "g",
            "xs",
            "x",
            "g",
            "name",
        ]


class TestAPluginStepReadsTheRowsSoFar:
    """A step from a plugin wrote onto the SELECT whatever was there."""

    @pytest.mark.parametrize("step", ["top", "highest", "best"])
    def test_after_an_order_by(self, dup: duckdb.DuckDBPyConnection, step: str) -> None:
        # Was ORDER BY g, x DESC LIMIT 2: the two lowest of `g`.
        query = f"from dup order by g, x {step} 2 by x select x"
        assert _rows(dup, query, plugins=PLUGINS) == [(2,), (3,)]

    @pytest.mark.parametrize("step", ["top", "highest", "best"])
    def test_an_offset_after_it_skips_rows_it_kept(
        self, dup: duckdb.DuckDBPyConnection, step: str
    ) -> None:
        # Was LIMIT 2 OFFSET 1: two rows, from the second on.
        query = f"from dup select distinct x {step} 2 by x offset 1"
        assert _rows(dup, query, plugins=PLUGINS) == [(2,)]

    @pytest.mark.parametrize("step", ["top", "best"])
    def test_after_a_limit(self, dup: duckdb.DuckDBPyConnection, step: str) -> None:
        # `query.limit()` would replace the limit that was there.
        query = f"from dup select distinct x order by x limit 2 {step} 5 by x"
        assert _rows(dup, query, plugins=PLUGINS) == [(1,), (2,)]

    def test_limit_and_offset_pair_only_side_by_side(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        # Was SELECT x ... LIMIT 2 OFFSET 1: two rows.
        query = "from dup select distinct x order by x limit 2 select x offset 1"
        assert _rows(dup, query) == [(2,)]
        pair = "from dup select distinct x order by x limit 2 offset 1"
        assert _rows(dup, pair) == [(2,), (3,)]

    @pytest.mark.parametrize(
        "query",
        [
            "def skip() = offset 1\nfrom a order by x limit 3 skip()",
            "def page() = limit 3\nfrom a order by x page() offset 1",
            "def page() = limit 3\ndef skip() = offset 1\n"
            "from a order by x page() skip()",
        ],
    )
    def test_a_step_definition_is_the_steps_it_stands_for(
        self, dup: duckdb.DuckDBPyConnection, query: str
    ) -> None:
        # `limit 3 skip()` is `limit 3 offset 1`, the pair. The call was
        # taken for a step between the two: two rows, from a stage.
        sql = asql.transpile(query)[-1]
        assert sql == "SELECT * FROM a ORDER BY x NULLS FIRST LIMIT 3 OFFSET 1"
        assert dup.sql(sql).fetchall() == [(2,), (3,), (4,)]

    def test_a_step_that_declares_nothing_reads_a_stage(self) -> None:
        (sql,) = asql.transpile("from dup select x, g top 2 by x", plugins=PLUGINS)
        assert sql == (
            "WITH __tmp1 AS (SELECT x, g FROM dup) "
            "SELECT * FROM __tmp1 ORDER BY x DESC LIMIT 2"
        )
        (sql,) = asql.transpile("from dup select x, g best 2 by x", plugins=PLUGINS)
        assert sql == "SELECT x, g FROM dup ORDER BY x DESC LIMIT 2"

    @pytest.mark.parametrize("step", ["top", "highest", "best"])
    def test_after_a_join_or_a_filter_it_reads_the_tables(self, step: str) -> None:
        # A join and a `where` leave the rows what they were: a row of the
        # tables, which `names.g` still names. (Staged, it was
        # ERR-CLOSED-STAGE-REFERENCE.)
        query = (
            f"from dup & names on dup.g = names.g where dup.x > 1 {step} 2 by names.g"
        )
        (sql,) = asql.transpile(query, plugins=PLUGINS)
        assert sql == (
            "SELECT dup.*, names.* FROM dup INNER JOIN names ON dup.g = names.g "
            "WHERE dup.x > 1 ORDER BY names.g DESC LIMIT 2"
        )

    def test_a_step_that_declares_nothing_is_staged_after_a_sampled_from(self) -> None:
        (sql,) = asql.transpile("from dup sample 2 top 2 by x", plugins=PLUGINS)
        assert sql.startswith("WITH __tmp1 AS (")


class TestALimitAfterAUnion:
    """`a` has x = 1 to 5 and `b` has x = 11 to 15."""

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "open: the last `limit` is the whole union's, as in SQL, so the "
            "query is (SELECT * FROM a ... LIMIT 1) UNION ALL SELECT * FROM b "
            "... LIMIT 1 and returns one row. ERR-STEP-AFTER-LIMIT documents "
            "that reading (`from a union all from b limit 2`), and the "
            "baseline case `union_order_limit` records it; giving the limit "
            "to the last branch, as every other step of it is, changes both."
        ),
    )
    def test_a_limit_on_each_side(self, dup: duckdb.DuckDBPyConnection) -> None:
        query = "from a order by x limit 1 union all from b order by -x limit 1"
        assert _rows(dup, query) == [(1,), (15,)]

    def test_an_order_by_alone_sorts_the_union(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        sql = asql.transpile("from b union all from a order by x")[0]
        rows = [x for (x,) in dup.sql(sql).fetchall()]
        assert rows == [*range(1, 6), *range(11, 16)]

    def test_sql_first_keeps_sql_s_reading(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        query = "select x from a union all select x from b order by x limit 1"
        assert _rows(dup, query) == [(1,)]


# Steps a plugin registers and says nothing about: a filter, and one that
# completes the SELECT with a QUALIFY (`reads_output=False`).
order_plugin = asql.Plugin("order")


@order_plugin.step("keep")
def _keep(p: t.Any, query: exp.Select) -> exp.Select:  # keep x > 1
    return query.where(p.parse_step_expression(), copy=False)


@order_plugin.step("fin", reads_output=False)
def _fin(p: t.Any, query: exp.Select) -> exp.Select:  # fin x
    key = p.parse_step_expression()
    window = exp.Window(this=exp.RowNumber(), partition_by=[key])
    return query.qualify(
        exp.EQ(this=window, expression=exp.Literal.number(1)), copy=False
    )


def _outer_order(query: str, write: str = "duckdb") -> str:
    """The ORDER BY of the statement's own SELECT, as text; "" with none."""
    # A target without QUALIFY lists the columns of a `*` beside its row
    # number, which takes the schema.
    schema = None if write == "duckdb" else {"tables": {"dup": {"columns": ["x", "g"]}}}
    (sql,) = asql.transpile(
        query, write=write, plugins=[*PLUGINS, order_plugin], schema=schema
    )
    tree = sqlglot.parse_one(sql, read=write)
    order = tree.args.get("order")
    return order.sql(write).removeprefix("ORDER BY ") if order is not None else ""


class TestAStageKeepsTheOrderOfItsRows:
    """A stage has no order: an ORDER BY inside `WITH __tmp1 AS (...)` is
    not the result's. When the query so far is closed into a stage, the
    query that reads it is given the ordering again, until a step that sorts
    or that has no rows in an order (a grouping) takes its place."""

    @pytest.mark.parametrize(
        ("steps", "order"),
        [
            # a plugin's step that declares nothing (was: no ORDER BY at all)
            ("order by x keep x > 1", "__tmp1.x NULLS FIRST"),
            ("order by x fin g", "__tmp1.x NULLS FIRST"),
            ("order by x limit 3 keep x > 1", "__tmp1.x NULLS FIRST"),
            # the stages the built-in steps close; the key is read from the
            # stage by its name there
            ("order by x limit 3 where x > 1", "__tmp1.x NULLS FIRST"),
            (
                "order by x limit 3 select x, sum(x) over () as s",
                "__tmp1.x NULLS FIRST",
            ),
            ("order by x distinct select x", "__tmp1.x NULLS FIRST"),
            ("order by -x extend x * 2 as d", "__tmp1.x DESC"),
            ("order by -x extend x * 2 as d where d > 2 limit 2", "__tmp1.x DESC"),
            (
                "order by x per g first by -x extend 1 as one limit 2",
                "__tmp2.x NULLS FIRST",
            ),
            ("order by x stash as s where x > 1", "s.x NULLS FIRST"),
            # a key the stage's rows do not have under its name is carried
            (
                "order by x select x * 2 as y limit 3 where y > 2",
                "__tmp1._o NULLS FIRST",
            ),
            ("order by x select -x as x limit 3 where x < 0", "__tmp1._o NULLS FIRST"),
        ],
    )
    def test_the_reading_query_is_given_the_order(self, steps: str, order: str) -> None:
        assert _outer_order(f"from dup {steps}") == order
        assert _outer_order(f"from dup {steps}", "postgres")

    @pytest.mark.parametrize(
        ("steps", "order"),
        [
            # a later ordering takes its place
            ("order by x limit 3 order by g", "g NULLS FIRST"),
            ("order by x limit 3 top 2 by g", "g DESC"),
            ("order by x limit 3 best 2 by g", "g DESC"),
            ("order by x limit 3 where x > 1 order by g", "g NULLS FIRST"),
            # groups, a pivot and a sample have no order of their rows
            ("order by x limit 3 group by g (count(*) as n)", ""),
            ("order by x limit 3 where x > 1 select count(*) as n", ""),
            ("order by x limit 3 pivot count(*) by g values ('a')", ""),
            ("order by x limit 3 where x > 0 sample 50%", ""),
        ],
    )
    def test_until_a_step_that_ends_it(self, steps: str, order: str) -> None:
        assert _outer_order(f"from dup {steps}") == order

    def test_a_step_that_ends_it_adds_no_stage(self) -> None:
        (sql,) = asql.transpile("from dup order by x limit 3 where x > 1 order by g")
        assert sql == (
            "WITH __tmp1 AS (SELECT * FROM dup ORDER BY x NULLS FIRST LIMIT 3) "
            "SELECT * FROM __tmp1 WHERE x > 1 ORDER BY g NULLS FIRST"
        )

    def test_the_rows_come_in_it(self, dup: duckdb.DuckDBPyConnection) -> None:
        dup.sql("set preserve_insertion_order = false")
        try:
            query = "from dup order by -x limit 3 where x > 0 select x"
            sql = asql.transpile(query)[0]
            assert dup.sql(sql).fetchall() == [(3,), (2,), (1,)]
        finally:
            dup.sql("set preserve_insertion_order = true")


@pytest.mark.parametrize(
    "query",
    [
        "from t order by -id extend val * 2 as d limit 2",
        "from t order by id per grp first by -val extend 1 as one limit 2",
    ],
)
def test_a_limit_reads_a_stage_in_the_order_it_had(query: str) -> None:
    tree = sqlglot.parse_one(asql.transpile(query)[0], read="duckdb")
    assert tree.args.get("limit") is not None
    unordered = [
        cte.alias
        for cte in tree.find_all(exp.CTE)
        if cte.this.args.get("order") and not cte.this.args.get("limit")
    ]
    assert tree.args.get("order") is not None or not unordered


def test_a_group_by_without_a_block_closed_into_a_stage_has_its_keys(
    dup: duckdb.DuckDBPyConnection,
) -> None:
    # Was WITH s AS (SELECT * FROM dup GROUP BY g), which no database takes.
    assert _rows(dup, "from dup group by g stash as s") == [("a",), ("b",)]
    staged = "from dup group by g stash as s where g = 'b'"
    assert _rows(dup, staged) == [("b",)]


# =============================================================================
# The same queries on the other targets: SQL, or a coded refusal
# =============================================================================

TARGETS = ("postgres", "bigquery", "snowflake", "mysql")

# Target → why it has cases that crash. Strict, like XFAIL.
CRASHES: dict[str, str] = {}


def test_recurse_then_explode_compiles_for_bigquery() -> None:
    # Was an AttributeError in sqlglot's BigQuery generator: the columns of
    # the recursive half named their table with a str, not an identifier.
    (sql,) = asql.transpile(
        "from t recurse(parent_id) explode tags as tag", write="bigquery"
    )
    assert "UNNEST" in sql


def _compiled_elsewhere(dialect: str, cases: t.Iterable[Steps]) -> None:
    crashed = []
    unordered = []
    for steps in cases:
        # The staged forms of the triples are the pairs' queries over again,
        # and those of a variant differ from its folded form in the stage
        # only: the staged and nested forms are compiled for the pairs of
        # INSTANCES.
        plain = len(steps) == 2 and not any(step.variant for step in steps)
        for form in [FOLDED, *(stagings(2) if plain else ())]:
            query = spell(steps, form)
            if query is None:
                continue
            kind, sql, detail = compile_(query, dialect)
            if kind == "crashed":
                crashed.append(f"{query}\n    {detail}")
            elif kind == "sql" and form is FOLDED and dialect == "postgres":
                # The order of the result, on a target that keeps none of
                # a CTE's: read off the SQL (see `order_problem`).
                problem = order_problem(steps, sql, dialect)
                if problem:
                    unordered.append(f"{query}\n    {problem}\n    {sql}")
    assert not crashed, f"{len(crashed)} on {dialect}:\n" + "\n".join(crashed[:40])
    assert not unordered, f"{len(unordered)}:\n" + "\n".join(unordered[:40])


def _targets() -> list[t.Any]:
    return [
        pytest.param(
            target,
            marks=[pytest.mark.xfail(reason=CRASHES[target], strict=True)]
            if target in CRASHES
            else [],
        )
        for target in TARGETS
    ]


@pytest.mark.parametrize("dialect", _targets())
def test_the_quick_cases_compile_or_are_refused(dialect: str) -> None:
    _compiled_elsewhere(dialect, filter(_quick, [*PAIRS, *TRIPLES]))


@pytest.mark.slow
@pytest.mark.parametrize("dialect", _targets())
def test_every_case_compiles_or_is_refused(dialect: str) -> None:
    _compiled_elsewhere(dialect, [*PAIRS, *TRIPLES])


# The third check: a case's folded form, printed back as ASQL text and as
# Visual ASQL JSON (read back through json_to_asql), compiles to the same
# SQL. The row contract cannot see a writer that loses a step; this can.
# (`tests/test_visual_roundtrip.py` is the writers' own contract.)


@dataclass(frozen=True)
class ReadBack:
    """A query printed back by one writer that did not compile to its SQL."""

    kind: str  # "text" or "visual"
    back: str  # what the writer printed
    want: str
    got: str = ""  # empty when `back` did not compile
    error: str = ""


def read_back(query: str, kind: str) -> ReadBack | None:
    """None when `query` printed back by the `kind` writer compiles to the
    same SQL (as tests/test_visual_roundtrip.py compares it)."""
    from asql.json_schema import json_to_asql
    from tests.test_visual_roundtrip import _normalize

    want = asql.transpile(query, write="duckdb", plugins=PLUGINS)[-1]
    back = ""
    try:
        if kind == "text":
            back = "\n".join(asql.transpile(query, write="asql", plugins=PLUGINS))
        else:
            dialect = ASQL.with_plugins(PLUGINS)
            visual = asql.VisualASQL.with_plugins(PLUGINS)
            documents = sqlglot.transpile(query, read=dialect, write=visual)
            back = "\n".join(
                json_to_asql(json.loads(each), REGISTRY) for each in documents
            )
        got = asql.transpile(back, write="duckdb", plugins=PLUGINS)[-1]
    except (ASQLError, sqlglot.errors.SqlglotError) as error:
        return ReadBack(kind, back, want, error=str(error).splitlines()[0])
    if _normalize(got, "duckdb") == _normalize(want, "duckdb"):
        return None
    return ReadBack(kind, back, want, got)


def _names_a_stage_twice(trip: ReadBack) -> bool:
    if not trip.got:
        return False
    names = [cte.alias for cte in sqlglot.parse_one(trip.got).find_all(exp.CTE)]
    return len(names) != len(set(names))


@dataclass(frozen=True)
class KnownWriterBug:
    """A writer failure that was there before the folding contract: listed
    so the check can run, and strict (each has to still be seen)."""

    kind: str
    reason: str
    seen_in: t.Callable[[Steps, ReadBack], bool]


def _has_step(
    *spellings: str, symptom: t.Callable[[ReadBack], bool]
) -> t.Callable[[Steps, ReadBack], bool]:
    """A case with one of the steps, whose read-back shows the symptom: not
    any failure of a case that happens to have the step."""
    return lambda steps, trip: (
        any(step.known_as in spellings for step in steps) and symptom(trip)
    )


def _window_nulls(trip: ReadBack) -> bool:
    """A window's `ORDER BY k ASC` (NULLS LAST on DuckDB) comes back as
    `ORDER BY k NULLS FIRST`."""
    over = r"OVER \((?:PARTITION BY [^)]*?)?ORDER BY [^)]*"
    return (
        re.search(over + r" ASC\)", trip.want) is not None
        and re.search(over + r" NULLS FIRST\)", trip.got) is not None
    )


def _refuses_a_plugin_step(steps: Steps, trip: ReadBack) -> bool:
    """The writer says it cannot write one of the case's plugin steps
    back (`ERR-STEP-NOT-WRITTEN`): a refusal by name, not another query."""
    return "ERR-STEP-NOT-WRITTEN" in trip.error and any(
        f"the step `{step.keyword.lower()}` back" in trip.error
        for step in steps
        if step.keyword in _NO_HOOK
    )


# The plugin's steps (`top` above). None has a `print` or a `to_json`: the
# writers write one by the text it was written with where that reads back
# as the query, and refuse where it does not (`asql.dialect.reads_back`).
_NO_HOOK = frozenset({"TOP", "HIGHEST", "BEST", "DWRAP", "ONE", "UALL"})

KNOWN_WRITER_BUGS: dict[str, KnownWriterBug] = {
    "a plugin step, as text": KnownWriterBug(
        "text",
        "a plugin's step with no hook, whose text alone does not say what it "
        "did where it stands (it returned another query, or a later step "
        "read what it wrote), is refused by name",
        _refuses_a_plugin_step,
    ),
    "a plugin step, as JSON": KnownWriterBug(
        "visual", "the same, in the JSON", _refuses_a_plugin_step
    ),
    "window nulls": KnownWriterBug(
        "text",
        "`number by` / `rank by` sort NULLS LAST inside OVER; the text drops it",
        _has_step(
            "number by -val, id as rn{n}",
            "per grp number by id as n{n}",
            "rank by id as rk{n}",
            symptom=_window_nulls,
        ),
    ),
    "sample": KnownWriterBug(
        "text",
        "`sample` is printed as `order by RAND()`, which reads back with NULLS FIRST",
        _has_step(
            "sample 1000 |",
            "sample 1000 per grp",
            symptom=lambda trip: "RANDOM() NULLS FIRST" in trip.got,
        ),
    ),
    "distinct on": KnownWriterBug(
        "text",
        "DISTINCT ON is printed as `per ... first by`, a QUALIFY",
        _has_step(
            "distinct on (grp)",
            "select distinct on (grp) grp, id, val",
            symptom=lambda trip: (
                "first by" in trip.back or "ERR-SQL-DISTINCT-ON" in trip.error
            ),
        ),
    ),
    "running_sum": KnownWriterBug(
        "text",
        "`running_sum(x) over (order by k)` is printed with two OVERs",
        _has_step(
            "extend running_sum(val) over (order by id) as rs{n}",
            "replace val with running_sum(val) over (order by id)",
            # Beside a plugin's step with no hook, the writer checks the
            # plain clauses first and says they do not parse.
            symptom=lambda trip: (
                ") ?? 0 OVER (" in trip.back
                or (
                    "ERR-STEP-NOT-VERIFIED" in trip.error
                    and "does not parse" in trip.error
                )
            ),
        ),
    ),
    "first()": KnownWriterBug(
        "text",
        "`first(x order by k)` is printed as ARG_MAX, read back as a window",
        _has_step(
            "group by month(d) as m{n} (sum val, first(id order by -id) as id, ##grp)",
            symptom=lambda trip: "ARG_MAX(" in trip.back and "FIRST_VALUE(" in trip.got,
        ),
    ),
    "limit percent": KnownWriterBug(
        "text",
        "`limit 50%` has no ASQL spelling in the writer (ERR-SQL-LIMIT-VARIANT)",
        _has_step(
            "limit 50%",
            symptom=lambda trip: "ERR-SQL-LIMIT-VARIANT" in trip.error,
        ),
    ),
}


def _inlined(steps: Steps) -> Steps:
    """`steps` with each step definition written as its body: the writers
    print a query, not its definitions."""
    return tuple(Step(s.keyword, s.known_as, variant=s.variant) for s in steps)


def _read_back_quickly(steps: Steps) -> bool:
    """The quick cases, and every case that stashes rows it sorted: a
    `stash as` that names a stage read in order is the writers' hard case."""
    stashes = any(step.keyword == "STASH" for step in steps)
    return _quick(steps) or (stashes and any(s.known_as in ORDERING for s in steps))


# A minute of `just test` on its own: it runs with the matrix (`just slow`).
@pytest.mark.slow
def test_the_quick_cases_read_back_as_the_same_sql(
    con: duckdb.DuckDBPyConnection,
) -> None:
    unknown: list[str] = []
    seen: set[str] = set()
    for steps in filter(_read_back_quickly, [*PAIRS, *TRIPLES]):
        query = spell(_inlined(steps))
        if query is None or not run(con, query).ran:
            continue  # refused, or the query's own error: nothing to print
        for kind in ("text", "visual"):
            trip = read_back(query, kind)
            if trip is None:
                continue
            known = [
                name
                for name, bug in KNOWN_WRITER_BUGS.items()
                if bug.kind == kind and bug.seen_in(steps, trip)
            ]
            seen.update(known)
            if not known:
                unknown.append(
                    f"{kind}: {query}\n    back: {trip.back!r}\n    "
                    f"{trip.error or 'got:  ' + trip.got}\n    want: {trip.want}"
                )
    assert not unknown, f"{len(unknown)}:\n" + "\n".join(unknown[:20])
    gone = sorted(set(KNOWN_WRITER_BUGS) - seen)
    assert not gone, f"KNOWN_WRITER_BUGS lists {gone}, no longer seen: remove them"


# =============================================================================
# On PostgreSQL, where a server is reachable (ASQL_TEST_POSTGRES_URL)
# =============================================================================


@pytest.fixture(scope="module")
def pg(con: duckdb.DuckDBPyConnection) -> t.Iterator[t.Any]:
    """The tables of `_SETUP` in a PostgreSQL schema of their own."""
    import os

    from asql.testing.executors.postgres_executor import ENV_VAR, PostgresExecutor

    if not os.environ.get(ENV_VAR):
        pytest.skip(f"{ENV_VAR} is not set")
    executor = PostgresExecutor()
    executor.setup()
    for table in ("t", "u", "one"):
        relation = con.table(table)
        columns = {
            f'"{name}"': str(kind)
            for name, kind in zip(relation.columns, relation.types, strict=True)
        }
        executor.create_table(table, columns, relation.fetchall())
    yield executor
    executor.teardown()


def _comparable(
    rows: t.Iterable[t.Sequence[t.Any]], keep_order: bool = False
) -> list[tuple[t.Any, ...]]:
    """Rows as a sorted list (in their order with `keep_order`), values as
    both databases give them alike."""
    import decimal

    def value(each: t.Any) -> t.Any:
        if isinstance(each, (list, tuple)):
            return tuple(value(item) for item in each)
        if isinstance(each, decimal.Decimal):
            return float(each)
        return each

    alike = [tuple(value(each) for each in row) for row in rows]
    return alike if keep_order else sorted(alike, key=repr)


# PostgreSQL rejects SQL the compiler writes for it, before the folding
# contract as after (the base compiles these the same, or refuses them): the
# error → why, and the steps that give it. A case is excused only when the
# message and its steps match. Strict over every case: each has to still be
# seen.
@dataclass(frozen=True)
class KnownPostgresBug:
    reason: str
    seen_in: t.Callable[[Steps], bool]


def _with(*spellings: str) -> t.Callable[[Step], bool]:
    return lambda step: step.known_as in spellings


def _count(steps: Steps, which: t.Callable[[Step], bool]) -> int:
    return sum(1 for step in steps if which(step))


_JOINS = lambda step: step.known_as.startswith(  # noqa: E731
    ("&", "?&", "* ", "join", "left ", "right ", "full ", "cross ")
)
_QUALIFY_EMULATED = _with(
    "deduplicate by grp order by -val, -id",
    "deduplicate by grp, kind order by -val, -id",
    "per grp first by -id",
    "per grp, kind first by -val, -id",
    "per grp last by id",
    "qualify row_number() over (partition by grp order by -val, id) = 1",
    "sample 1000 per grp",
)
_DISTINCT = _with("distinct", "dwrap", "select distinct grp")
_SORTS = lambda step: step.keyword == "ORDER BY" or step.known_as == "best 2 by id"  # noqa: E731
_READS_O = lambda step: step.known_as.endswith(", _o limit 3")  # noqa: E731

KNOWN_POSTGRES_BUGS: dict[str, KnownPostgresBug] = {
    "TABLESAMPLE clause can only be applied to tables": KnownPostgresBug(
        "`sample N%` of a stage is TABLESAMPLE on a CTE",
        lambda steps: _count(steps, _with("sample 100%", "sample 100 %")) > 0,
    ),
    'syntax error at or near "PERCENT"': KnownPostgresBug(
        "`limit 50%` is LIMIT ... PERCENT",
        lambda steps: _count(steps, _with("limit 50%")) > 0,
    ),
    'column reference "_w" is ambiguous': KnownPostgresBug(
        "a QUALIFY emulated twice names both row numbers `_w`",
        lambda steps: _count(steps, _QUALIFY_EMULATED) > 1,
    ),
    "for SELECT DISTINCT, ORDER BY expressions must appear in select list": (
        KnownPostgresBug(
            "an `order by` written on a `distinct` (or a plugin's DISTINCT) by a "
            "key it does not return",
            lambda steps: _count(steps, _DISTINCT) > 0 and _count(steps, _SORTS) > 0,
        )
    ),
    'column reference "_o" is ambiguous': KnownPostgresBug(
        "the query reads `_o` from a join of two tables that both have one",
        lambda steps: _count(steps, _READS_O) > 0 and _count(steps, _JOINS) > 0,
    ),
    # `ORDER BY "_o" is ambiguous` is gone: a `*` beside the row number of
    # an emulated QUALIFY, over a join and without a schema, is refused
    # (ERR-TARGET-STAR-NEEDS-SCHEMA) and not compiled.
}


def test_the_quick_cases_run_on_postgres(
    con: duckdb.DuckDBPyConnection, pg: t.Any
) -> None:
    _run_on_postgres(con, pg, filter(_quick, [*PAIRS, *TRIPLES]), every=False)


@pytest.mark.slow
def test_every_case_runs_on_postgres(con: duckdb.DuckDBPyConnection, pg: t.Any) -> None:
    _run_on_postgres(con, pg, [*PAIRS, *TRIPLES])


def _run_on_postgres(
    con: duckdb.DuckDBPyConnection,
    pg: t.Any,
    cases: t.Iterable[Steps],
    every: bool = True,
) -> None:
    """The folded form of each case, compiled for PostgreSQL, runs there;
    where no step depends on an order of rows no one chose, it returns
    DuckDB's rows. Run on `every` case, each known bug has to be seen."""
    import psycopg

    problems: list[str] = []
    seen: set[str] = set()
    for steps in cases:
        query = spell(steps)
        if query is None:
            continue
        duck = run(con, query)
        kind, sql, _ = compile_(query, "postgres")
        if not duck.ran or kind != "sql":
            continue
        try:
            got = pg.execute(sql)
        except psycopg.Error as error:
            message = str(error).splitlines()[0]
            known = [
                each
                for each, bug in KNOWN_POSTGRES_BUGS.items()
                if each in message and bug.seen_in(steps)
            ]
            seen.update(known)
            if not known:
                problems.append(f"{query}\n    {sql}\n    {message}")
            continue
        if any(order_sensitive(step) or step.keyword == "SAMPLE" for step in steps):
            continue
        if _comparable(got) != _comparable(duck.rows):
            problems.append(f"{query}\n    {sql}\n    rows differ")
    assert not problems, f"{len(problems)}:\n" + "\n".join(problems[:20])
    if not every:
        return
    gone = sorted(set(KNOWN_POSTGRES_BUGS) - seen)
    assert not gone, f"KNOWN_POSTGRES_BUGS lists {gone}, no longer seen: remove them"


# Seen only with the query inside another, where the visual JSON carries it
# as SQL text. Strict too.
KNOWN_WRAPPED_BUGS: dict[str, KnownWriterBug] = {
    "first() in SQL text": KnownWriterBug(
        "visual",
        "the same, in the SQL text the JSON carries for a subquery",
        _has_step(
            "group by month(d) as m{n} (sum val, first(id order by -id) as id, ##grp)",
            symptom=lambda trip: "ARG_MAX(" in trip.back and "FIRST_VALUE(" in trip.got,
        ),
    ),
}


def wrapped(query: str) -> tuple[str, str]:
    """`query` inside another: as a scalar subquery, and as a FROM
    subquery. The writers print a query there as SQL text, not as a
    pipeline that goes on from a stage."""
    return (
        f"from t as t0 select id, ({query} limit 1) as v",
        f"from ({query}) as w",
    )


# A minute of `just test` on its own: it runs with the matrix (`just slow`).
@pytest.mark.slow
def test_the_quick_cases_read_back_inside_another_query(
    con: duckdb.DuckDBPyConnection,
) -> None:
    unknown: list[str] = []
    seen: set[str] = set()
    for steps in filter(_quick, [*PAIRS, *TRIPLES]):
        query = spell(_inlined(steps))
        if query is None or not run(con, query).ran:
            continue
        for outer in wrapped(query):
            for dialect in ("duckdb", "postgres"):
                kind, _, detail = compile_(outer, dialect)
                if kind == "crashed":
                    unknown.append(f"{dialect}: {outer}\n    {detail}")
            for writer in ("text", "visual"):
                trip = read_back(outer, writer)
                if trip is None:
                    continue
                known = [
                    name
                    for name, bug in {**KNOWN_WRITER_BUGS, **KNOWN_WRAPPED_BUGS}.items()
                    if bug.kind == writer and bug.seen_in(steps, trip)
                ]
                seen.update(known)
                if known:
                    continue
                unknown.append(
                    f"{writer}: {outer}\n    back: {trip.back!r}\n    "
                    f"{trip.error or 'got:  ' + trip.got}\n    want: {trip.want}"
                )
    assert not unknown, f"{len(unknown)}:\n" + "\n".join(unknown[:20])
    gone = sorted(set(KNOWN_WRAPPED_BUGS) - seen)
    assert not gone, f"KNOWN_WRAPPED_BUGS lists {gone}, no longer seen: remove them"


# `recurse` followed by every ordering and every step: the stage the walk
# is sorted in is printed by the writers in SQL's shape (`with recursive`),
# where the order has to be written out, with any column the key needs.
RECURSE_THEN = [
    (ordering, step)
    for ordering in ORDERING
    for step in all_steps(variants=False)
    if step.keyword not in ("RECURSE", "HAVING")
]


@pytest.mark.parametrize(
    ("ordering", "step"),
    [
        pytest.param(
            ordering,
            step,
            id=f"{ordering} | {step.text}",
            marks=[] if _quick((step,)) else [pytest.mark.slow],
        )
        for ordering, step in RECURSE_THEN
    ],
)
def test_a_walk_read_in_order_reads_back(ordering: str, step: Step) -> None:
    query = f"from t recurse(parent_id) {ordering} {step.text.format(n=2)}"
    if compile_(query)[0] != "sql":
        return  # refused (`recurse` takes the table), or the step's own error
    steps = (Step("RECURSE", "recurse(parent_id)"), Step("ORDER BY", ordering), step)
    for writer in ("text", "visual"):
        trip = read_back(query, writer)
        assert trip is None or any(
            bug.kind == writer and bug.seen_in(steps, trip)
            for bug in KNOWN_WRITER_BUGS.values()
        ), (
            f"{writer}: {query}\n  back: {trip.back}\n  {trip.error or trip.got}\n  want: {trip.want}"
        )


class TestRecurseOverARecurse:
    """The rows of a `recurse` have a `_level`; a second walk over them would
    write another beside it (DuckDB: duplicate column name)."""

    @pytest.mark.parametrize(
        "steps",
        [
            "recurse(parent_id) recurse(parent_id)",
            "recurse(parent_id) stash as s recurse(parent_id)",
        ],
    )
    def test_is_refused(self, steps: str) -> None:
        with pytest.raises(ASQLError) as error:
            asql.transpile(f"from t {steps}")
        assert error.value.code == "ERR-RECURSE-OVER-RECURSE"

    def test_runs_once_the_first_level_has_another_name(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        query = (
            "from t recurse(parent_id) rename _level as depth stash as walked "
            "recurse(parent_id)"
        )
        relation = con.sql(asql.transpile(query)[0])
        assert {"depth", "_level"} <= set(relation.columns)


class TestAPercentLimitBesideAnOffset:
    """`limit 50%` is half of the rows it is given. SQL's LIMIT 50% OFFSET 2
    is half of the whole table, counted from the third row, whichever of the
    two was written first."""

    def test_offset_then_half_of_what_is_left(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        sql = asql.transpile("from t order by id offset 2 limit 50% select id")[0]
        assert [row[0] for row in con.sql(sql).fetchall()] == [3, 4, 5, 6, 7]

    def test_half_then_offset(self, con: duckdb.DuckDBPyConnection) -> None:
        sql = asql.transpile("from t order by id limit 50% offset 2 select id")[0]
        assert [row[0] for row in con.sql(sql).fetchall()] == [3, 4, 5, 6]

    def test_a_row_count_still_pairs_with_an_offset(self) -> None:
        sql = asql.transpile("from t order by id offset 2 limit 5")[0]
        assert "WITH" not in sql


class TestADistinctAfterADistinctOn:
    """`distinct on (k)` keeps a row for each `k`. A `distinct` after it
    reads those rows; it replaced the `on`, and every row came back."""

    @pytest.mark.parametrize(
        "steps",
        [
            "distinct on (grp) distinct",
            "distinct on (grp) select distinct *",
            "select distinct on (grp) * distinct",
        ],
    )
    def test_reads_the_rows_it_kept(
        self, con: duckdb.DuckDBPyConnection, steps: str
    ) -> None:
        groups = len(con.sql("select distinct grp from t").fetchall())
        assert len(con.sql(asql.transpile(f"from t {steps}")[0]).fetchall()) == groups

    def test_a_second_on_is_a_stage_too(self) -> None:
        (sql,) = asql.transpile("from t distinct on (grp) distinct on (val)")
        inner = sqlglot.parse_one(sql, read="duckdb").find(exp.CTE)
        assert inner is not None and inner.this.args["distinct"].args.get("on")

    def test_a_plain_distinct_twice_is_one(self) -> None:
        assert asql.transpile("from t distinct distinct on (grp)") == [
            "SELECT DISTINCT ON (grp) * FROM t"
        ]


class TestAnOrderKeyComputedFromAColumnTheSelectRenamed:
    """`select 100 - val as val order by -abs(val)` sorts the rows of the
    select: by the new `val`. DuckDB reads a name inside an ORDER BY
    expression as the table's column first (other targets were given the
    expression already), so the two disagreed, and a grouped query failed."""

    def test_sorts_by_the_new_value(self, con: duckdb.DuckDBPyConnection) -> None:
        query = "from t select id, 100 - val as val order by -abs(val), id limit 3"
        staged = "from t select id, 100 - val as val stash as s order by -abs(val), id limit 3"
        assert _rows_in_order(con, query) == _rows_in_order(con, staged)

    def test_after_a_group_by(self, con: duckdb.DuckDBPyConnection) -> None:
        # Was: column "val" must appear in the GROUP BY clause.
        query = "from t group by grp (sum(val) as val) order by -abs(val), grp"
        values = [value for _, value in _rows_in_order(con, query)]
        assert values == sorted(values, reverse=True)

    def test_an_alias_of_an_alias(self, con: duckdb.DuckDBPyConnection) -> None:
        query = (
            "from t select id, 100 - val as val, val * 2 as twice "
            "order by -abs(twice), id limit 3"
        )
        staged = query.replace(" order by", " stash as s order by")
        assert _rows_in_order(con, query) == _rows_in_order(con, staged)

    def test_a_key_that_is_the_alias_alone_is_left(self) -> None:
        (sql,) = asql.transpile("from t select id, val + 1 as v2 order by -v2")
        assert sql == "SELECT id, val + 1 AS v2 FROM t ORDER BY v2 DESC"


def _rows_in_order(
    con: duckdb.DuckDBPyConnection, query: str
) -> list[tuple[t.Any, ...]]:
    return con.sql(asql.transpile(query)[0]).fetchall()


class TestASpineOverAQueryWithASpine:
    def test_in_parentheses_is_the_same_as_after_it(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        # Was ERR-SPINE-OUTSIDE-GROUP-BY: the outer spine was built first,
        # around a copy of the inner one nothing went back for.
        inner = "spine by d, grp (sum(val) as val)"
        outer = "spine by d (sum(val) as val) order by d"
        nested = _rows_in_order(con, f"from (from t {inner}) {outer}")
        assert nested == _rows_in_order(con, f"from t {inner} {outer}")
        assert nested


class TestAFilterAfterADistinctOn:
    def test_reads_the_row_kept_for_each_key(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        # Was SELECT DISTINCT ON (g) * ... WHERE x > 1: the filter first,
        # then a row of what was left, (2, 'a') for `a`.
        query = "from dup order by g, x distinct on (g) where x > 1"
        assert _rows(dup, query) == [(3, "b")]

    def test_a_plain_distinct_still_takes_the_filter(self) -> None:
        assert asql.transpile("from dup distinct where x > 1") == [
            "SELECT DISTINCT * FROM dup WHERE x > 1"
        ]


class TestDistinctRowsWithoutTheKeyTheyWereSortedBy:
    """`order by x select distinct g`: the distinct rows have no `x`, so
    they have no order by it (and PostgreSQL does not take `SELECT DISTINCT
    g ... ORDER BY x`). The ordering stays where it was written, in the
    stage the `distinct` reads."""

    @pytest.mark.parametrize(
        "steps",
        [
            "order by x select distinct g",
            "order by x + 1 select distinct x",
            "order by x select distinct -x as x",
            "order by x limit 3 select distinct g",
            "order by x limit 3 where x > 0 select distinct g",
            "order by x select g distinct",
        ],
    )
    def test_are_not_sorted_by_it(self, steps: str) -> None:
        for write in ("duckdb", "postgres"):
            (sql,) = asql.transpile(f"from dup {steps}", write=write)
            tree = sqlglot.parse_one(sql, read=write)
            assert tree.args.get("distinct") is not None, sql
            assert tree.args.get("order") is None, sql

    @pytest.mark.parametrize(
        ("steps", "order"),
        [
            ("order by g select distinct g", "g NULLS FIRST"),
            ("order by -x distinct", "x DESC"),
            ("order by x limit 3 select distinct x, g", "__tmp1.x NULLS FIRST"),
        ],
    )
    def test_with_the_key_they_are(self, steps: str, order: str) -> None:
        assert _outer_order(f"from dup {steps}") == order

    def test_the_rows(self, dup: duckdb.DuckDBPyConnection) -> None:
        assert _rows(dup, "from dup order by x limit 3 select distinct g") == [("a",)]


class TestAnOrderingCarriedOnTheSideOfAUnion:
    def test_is_not_written_before_the_union(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        # ORDER BY before UNION is no SQL; a union's rows have no order.
        query = "from a order by x limit 3 where x > 1 union all from b where x > 14"
        assert _rows(dup, query) == [(15,), (2,), (3,)]


class TestACarriedKeyUnderAStar:
    QUERY = (
        "from dup & names on dup.g = names.g order by -dup.x limit 3 where name = 'A'"
    )

    def test_is_left_out_of_the_star(self, dup: duckdb.DuckDBPyConnection) -> None:
        relation = dup.sql(asql.transpile(self.QUERY)[0])
        assert [column for column in relation.columns if column.startswith("_")] == []
        assert [row[0] for row in relation.fetchall()] == [2, 2, 1]

    def test_needs_the_columns_where_the_target_has_no_such_star(self) -> None:
        with pytest.raises(ASQLError) as refused:
            asql.transpile(self.QUERY, write="postgres")
        assert refused.value.code == "ERR-TARGET-ORDER-KEY-NEEDS-SCHEMA"
        assert "dup.x" in str(refused.value)


class TestAStashOfRowsSortedByAKeyTheyDoNotHave:
    """`order by x select -x as x stash as s`: `s` has the column the user
    gave it and no other, and the pipeline that goes on is still in the
    order of the old `x`."""

    QUERY = "from dup order by x select -x as x, g stash as s"

    def test_the_pipeline_goes_on_in_order(self) -> None:
        assert _outer_order(self.QUERY) == "s._o NULLS FIRST"
        assert _outer_order(self.QUERY + " where g = 'a'") == "s._o NULLS FIRST"

    def test_the_stage_has_the_user_s_columns(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        sql = asql.transpile(self.QUERY + "\nfrom s where x < -1")[-1]
        relation = dup.sql(sql)
        assert relation.columns == ["x", "g"]
        assert sorted(relation.fetchall()) == [(-3, "b"), (-2, "a")]

    def test_a_stage_named_as_the_compiler_names_its_own(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        # What `order by x select -x as x limit 3 limit 2` prints back as.
        query = self.QUERY.replace("stash as s", "stash as __tmp1")
        relation = dup.sql(asql.transpile(query + "\nfrom __tmp1 limit 2")[-1])
        assert relation.columns == ["x", "g"]

    def test_its_rows(self, dup: duckdb.DuckDBPyConnection) -> None:
        relation = dup.sql(asql.transpile(self.QUERY)[0])
        assert relation.columns == ["x", "g"]
        assert [x for x, _ in relation.fetchall()] == [-1, -1, -2, -3]


# =============================================================================
# The order a stage carries, and the steps after it
# =============================================================================
# `o` and `p` share `x`, the key the rows are sorted by.


@pytest.fixture(scope="module")
def shop() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.sql(
        "create table o as select * from (values (1, 'a', [1, 2]), "
        "(2, 'b', [3]), (3, 'a', [4]), (4, 'c', [5])) v(x, g, arr);"
        "create table p as select * from (values (10, 'a', 'A'), (20, 'b', 'B'), "
        "(30, 'c', 'C')) v(x, pg, name);"
    )
    return con


SHOP = Schema.from_dict(
    {
        "tables": {
            "o": {"columns": ["x", "g", "arr"]},
            "p": {"columns": ["x", "pg", "name"]},
        }
    }
)

# A plugin step that declares nothing and returns a new SELECT reading the
# one it was given, and one that returns rows it did not read.
wrapping = asql.Plugin("wrapping")


@wrapping.step("wrap")
def _wrap(p: t.Any, query: exp.Select) -> exp.Select:
    return exp.select("*").from_(query.subquery("w"))


@wrapping.step("swap")
def _swap(p: t.Any, query: exp.Select) -> exp.Select:
    return exp.select("*").from_("p")


# ... one that returns the distinct rows of the one it was given, and one
# that reads it, but not as its FROM.
@wrapping.step("dwrap")
def _dwrap(p: t.Any, query: exp.Select) -> exp.Select:
    return exp.select("*").from_(query.subquery("w")).distinct()


@wrapping.step("beside")
def _beside(p: t.Any, query: exp.Select) -> exp.Select:
    return (
        exp.select("p.*")
        .from_("p")
        .join(query.subquery("w"), on="p.pg = w.g", join_type="left")
    )


def _result(
    con: duckdb.DuckDBPyConnection, query: str, **kw: t.Any
) -> tuple[list[str], list[t.Any]]:
    """The columns and the rows, in the order they come."""
    relation = con.sql(asql.transpile(query, **kw)[-1])
    return list(relation.columns), relation.fetchall()


class TestACarriedOrderLeavesTheStepsAfterItAlone:
    """The order a stage carries is written on the finished tree (the
    `carried_order` pass), not on the SELECT the next steps write onto:
    they see the columns the user's steps made, and nothing else. `-x as
    x` sorts by the `x` it replaces, which only a column added to the
    stage still has."""

    SHADOWED = "from o order by x select -x as x, g, arr limit 3"

    @pytest.mark.parametrize(
        ("steps", "columns", "first"),
        [
            ("& p on p.pg = g", ["x", "g", "arr", "x", "pg", "name"], [-1, -2, -3]),
            ("&? p on p.pg = g", ["x", "g", "arr", "x", "pg", "name"], [-1, -2, -3]),
            ("explode arr as e", ["x", "g", "arr", "e"], [-1, -1, -2, -3]),
            ("except g", ["x", "arr"], [-1, -2, -3]),
            # (`rename` and `replace` put the column last, as they do
            # with no order before them.)
            ("rename g as h", ["x", "arr", "h"], [-1, -2, -3]),
            ("replace g with upper(g)", ["x", "arr", "g"], [-1, -2, -3]),
            ("where g != 'z'", ["x", "g", "arr"], [-1, -2, -3]),
            ("extend x * 10 as y", ["x", "g", "arr", "y"], [-1, -2, -3]),
        ],
    )
    def test_the_columns_are_the_steps_own(
        self,
        shop: duckdb.DuckDBPyConnection,
        steps: str,
        columns: list[str],
        first: list[int],
    ) -> None:
        names, rows = _result(shop, f"{self.SHADOWED} {steps}")
        assert names == columns
        assert [row[0] for row in rows] == first

    @pytest.mark.parametrize(
        "shadowed",
        [SHADOWED, "from o order by x replace x with -x limit 3"],
    )
    @pytest.mark.parametrize("between", ["& p on p.pg = g", "except arr"])
    def test_a_stash_after_a_step_that_reads_the_stage(
        self, shop: duckdb.DuckDBPyConnection, shadowed: str, between: str
    ) -> None:
        # Was `s AS (SELECT * EXCLUDE (_o, _o2) ...)` over a stage that had
        # left `_o` out already: DuckDB, "Column "_o" in EXCLUDE list not
        # found".
        query = f"{shadowed} {between} stash as s offset 1"
        names, rows = _result(shop, query)
        assert "_o" not in names and "__o" not in names
        assert [row[names.index("x")] for row in rows] == [-2, -3]

    @pytest.mark.parametrize("join", ["&", "&?"])
    def test_a_key_both_tables_have(
        self, shop: duckdb.DuckDBPyConnection, join: str
    ) -> None:
        # Was ORDER BY x after the join: DuckDB, "Ambiguous reference".
        query = f"from o order by -x limit 2 {join} p on p.pg = g"
        names, rows = _result(shop, query)
        assert names == ["x", "g", "arr", "x", "pg", "name"]
        assert [row[0] for row in rows] == [4, 3]
        (sql,) = asql.transpile(query, write="postgres", schema=SHOP)
        tree = sqlglot.parse_one(sql, read="postgres")
        assert [each.sql("postgres") for each in tree.args["order"].expressions] == [
            "__tmp1.x DESC NULLS LAST"
        ]
        rows = shop.sql(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
        assert [row[0] for row in rows.fetchall()] == [4, 3]

    def test_a_plugin_step_that_wraps_the_query(
        self, shop: duckdb.DuckDBPyConnection
    ) -> None:
        # Was `* EXCLUDE (_o)` outside the subquery, which has no `_o`.
        names, rows = _result(shop, f"{self.SHADOWED} wrap", plugins=[wrapping])
        assert names == ["x", "g", "arr"]
        assert [row[0] for row in rows] == [-1, -2, -3]
        names, rows = _result(
            shop, "from o order by -x limit 2 wrap", plugins=[wrapping]
        )
        assert [row[0] for row in rows] == [4, 3]

    def test_a_plugin_step_that_returns_rows_it_did_not_read(
        self, shop: duckdb.DuckDBPyConnection
    ) -> None:
        # Its rows have no order to keep. Was ERR-ORDER-NOT-KEPT.
        query = "from o order by x limit 2 where x > 0 swap"
        names, rows = _result(shop, query, plugins=[wrapping])
        assert names == ["x", "pg", "name"]
        (sql,) = asql.transpile(query, plugins=[wrapping])
        assert sqlglot.parse_one(sql, read="duckdb").args.get("order") is None

    def test_a_plugin_step_that_reads_the_rows_beside_others_is_refused(
        self,
    ) -> None:
        with pytest.raises(ASQLError) as refused:
            asql.transpile(
                "from o order by x limit 2 where x > 0 beside", plugins=[wrapping]
            )
        assert refused.value.code == "ERR-ORDER-NOT-KEPT"
        assert "after `beside`" in str(refused.value)

    def test_a_plugin_step_s_distinct_rows_keep_an_order_they_have(
        self, shop: duckdb.DuckDBPyConnection
    ) -> None:
        names, rows = _result(
            shop, "from o order by -x limit 3 where x > 0 dwrap", plugins=[wrapping]
        )
        assert [row[0] for row in rows] == [4, 3, 2]
        (sql,) = asql.transpile(
            "from o order by -x limit 3 where x > 0 dwrap",
            plugins=[wrapping],
            write="postgres",
        )
        assert "SELECT DISTINCT *" in sql

    def test_a_plugin_step_s_distinct_rows_without_the_key_are_refused(
        self,
    ) -> None:
        # Was `SELECT DISTINCT x, g, arr ... ORDER BY w._o`, which PostgreSQL
        # and MySQL refuse: the key is no column of the distinct rows.
        with pytest.raises(ASQLError) as refused:
            asql.transpile(f"{self.SHADOWED} dwrap", plugins=[wrapping])
        assert refused.value.code == "ERR-ORDER-NOT-KEPT"
        assert "dwrap" in str(refused.value)

    @pytest.mark.parametrize(
        "step",
        [
            "recurse(parent_id)",
            "sample 1",
            "sample 100%",
            "pivot sum(w) by kind values ('x', 'y')",
        ],
    )
    def test_a_step_that_ends_the_order_after_a_carried_one(
        self, con: duckdb.DuckDBPyConnection, step: str
    ) -> None:
        # Was ERR-ORDER-NOT-KEPT for `recurse` and `sample`: their new
        # SELECT was taken for a plugin's that lost its rows' order.
        for query in (
            f"from t order by val limit 3 where id > 0 {step}",
            f"from t order by val select -val as val, id, parent_id, w, kind "
            f"limit 3 where id > 0 {step}",
        ):
            con.sql(asql.transpile(query)[-1]).fetchall()

    @pytest.mark.parametrize(
        "after",
        [
            "group by g (count(*) as n)",
            "order by g",
            "select count(*) as n",
            "sample 100%",
            "pivot count(*) by g values ('a', 'b')",
        ],
    )
    def test_a_limit_before_a_step_that_ends_the_order_keeps_it(
        self, after: str
    ) -> None:
        # `limit 2` reads the rows of a sorted stage: the stage it is closed
        # into has their order. It was `SELECT * FROM __tmp1 WHERE ...
        # LIMIT 2`, with nothing ordering the two rows it keeps.
        sql = asql.transpile(f"{self.SHADOWED} where g != 'z' limit 2 {after}")[0]
        tree = sqlglot.parse_one(sql, read="duckdb")
        limited = [
            select
            for select in tree.find_all(exp.Select)
            if select.args.get("limit") is not None
        ]
        assert limited and all(
            select.args.get("order") is not None for select in limited
        ), sql

    def test_a_target_without_exclude_lists_the_columns_it_knows(self) -> None:
        # Was ERR-TARGET-ORDER-KEY-NEEDS-SCHEMA: the `select` names them all.
        (sql,) = asql.transpile(f"{self.SHADOWED} extend x * 10 as y", write="postgres")
        tree = sqlglot.parse_one(sql, read="postgres")
        assert [each.alias_or_name for each in tree.expressions] == [
            "x",
            "g",
            "arr",
            "y",
        ]
        assert [each.sql("postgres") for each in tree.args["order"].expressions] == [
            "__tmp2._o NULLS FIRST"
        ]

    # `order by 2 desc, 1` of `o`: by `g` (c, b, a, a), then by `x`.
    POSITIONAL = "from o order by 2 desc, 1 limit 3 where x > 0"

    @pytest.mark.parametrize(
        ("steps", "schema"),
        [
            ("", None),
            ("extend x * 10 as y", None),
            ("select x", SHOP),
            ("select g, x", SHOP),
            ("select x | where x > 1", SHOP),
        ],
    )
    def test_a_positional_key_is_the_stage_s_column(
        self, shop: duckdb.DuckDBPyConnection, steps: str, schema: Schema | None
    ) -> None:
        # Was `... SELECT g, x FROM __tmp1 ORDER BY 2 DESC, 1`: the reader's
        # second column, and with `select x` out of range.
        kw = {"schema": schema} if schema else {}
        names, rows = _result(shop, f"{self.POSITIONAL} {steps}", **kw)
        xs = [row[names.index("x")] for row in rows]
        assert xs == [x for x in [4, 2, 1] if "x > 1" not in steps or x > 1]

    @pytest.mark.parametrize("steps", ["select x", "select g, x", "except g"])
    def test_a_positional_key_the_reader_cannot_count_is_refused(
        self, steps: str
    ) -> None:
        # Without a schema the stage's columns are not known by name, and
        # the reader's are others.
        with pytest.raises(ASQLError) as refused:
            asql.transpile(f"{self.POSITIONAL} {steps}")
        assert refused.value.code == "ERR-ORDER-NOT-KEPT"
        assert f"This `{steps.split()[0]}`" in str(refused.value)

    @pytest.mark.parametrize(
        ("query", "schema"),
        [
            ("from o order by 2 desc, 1 select x", SHOP),
            ("from o select g, x order by 1 desc, 2 select x", None),
            ("from o order by 2 desc, 1 rename x as y", SHOP),
        ],
    )
    def test_a_position_before_a_projection_counts_the_columns_before_it(
        self, shop: duckdb.DuckDBPyConnection, query: str, schema: Schema | None
    ) -> None:
        # Was `SELECT x FROM o ORDER BY 2 DESC, 1`: out of range, and after
        # `rename` (whose column moves to the end) the wrong column.
        kw = {"schema": schema} if schema else {}
        names, rows = _result(shop, query, **kw)
        column = "y" if "rename" in query else "x"
        assert [row[names.index(column)] for row in rows] == [4, 2, 1, 3]

    @pytest.mark.parametrize("steps", ["select x", "rename x as y", "except arr"])
    def test_a_position_before_a_projection_it_cannot_count_is_refused(
        self, steps: str
    ) -> None:
        with pytest.raises(ASQLError) as refused:
            asql.transpile(f"from o order by 2 desc, 1 {steps}")
        assert refused.value.code == "ERR-ORDER-NOT-KEPT"

    def test_a_step_that_keeps_the_first_columns_keeps_the_position(self) -> None:
        sql = asql.transpile("from o order by 2 desc, 1 extend x * 10 as y")[0]
        assert sql.endswith("ORDER BY 2 DESC, 1 NULLS FIRST")

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    def test_the_writers_see_no_column_of_the_compiler_s(self, write: str) -> None:
        (text,) = sqlglot.transpile(
            f"{self.SHADOWED} extend x * 10 as y", read="asql", write=write
        )
        assert "_o" not in text
        if write == "asql":
            assert text.count("order by") == 1


class TestAHavingAfterAnAggregateSelect:
    """`select count(*) as n having n > 1` has no `group by` for the
    `having` to belong to. It is refused, as the language has it (`having`
    filters the groups of the `group by` it follows); `where` filters the
    rows of the step before it, here the one row."""

    def test_is_refused(self) -> None:
        with pytest.raises(ASQLError) as refused:
            asql.transpile("from dup select count(*) as n having n > 1")
        assert refused.value.code == "ERR-HAVING-WITHOUT-GROUP"

    @pytest.mark.parametrize(("least", "expected"), [(1, [(4,)]), (4, [])])
    def test_where_filters_the_row(
        self, dup: duckdb.DuckDBPyConnection, least: int, expected: list[t.Any]
    ) -> None:
        sql = asql.transpile(f"from dup select count(*) as n where n > {least}")[0]
        assert dup.sql(sql).fetchall() == expected

    def test_after_a_group_by_it_filters_the_groups(
        self, dup: duckdb.DuckDBPyConnection
    ) -> None:
        sql = asql.transpile("from dup group by g (count(*) as n) having n > 1")[0]
        assert dup.sql(sql).fetchall() == [("a", 3)]


# =============================================================================
# What the fifth review found: each a query that compiled before the folding
# contract, and the writers' read-back of a carried order
# =============================================================================


def _ids(con: duckdb.DuckDBPyConnection, query: str, **kw: t.Any) -> list[t.Any]:
    sql = asql.transpile(query, plugins=PLUGINS, **kw)[-1]
    relation = con.sql(sql)
    index = relation.columns.index("id")
    return [row[index] for row in relation.fetchall()]


class TestAStashReadByItsName:
    """After `stash as s` of rows sorted by a key they do not have, the steps
    read `s` (the compiler's stage under that name): `s.id` names a table
    of the FROM, and the rows keep their order."""

    QUERY = "from t order by id select 100 - id as id, grp limit 4 stash as s"

    @pytest.mark.parametrize(
        ("rest", "expected"),
        [
            ("where s.id > 97", [99, 98]),
            ("& u on s.grp = u.g", [99, 98, 97, 96]),
            ("select s.id, s.grp", [99, 98, 97, 96]),
        ],
    )
    def test_s_names_the_rows(
        self, con: duckdb.DuckDBPyConnection, rest: str, expected: list[int]
    ) -> None:
        assert _ids(con, f"{self.QUERY} {rest}") == expected


class TestAPositionOnAnUnnamedColumn:
    """`select abs(val), id order by 1 desc` sorts by a column auto-alias
    names later: carried in a column of its own."""

    def test_the_steps_after_keep_its_order(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        assert _ids(con, "from t select abs(val), id order by 1 desc select id") == (
            _ids(con, "from t select abs(val), id order by 1 desc")
        )

    @pytest.mark.parametrize(
        ("query", "why"),
        [
            ("from t select id, val order by 3 select id", "there is no column 3"),
            ("from t select id order by 2 select id", "the rows have 1 column\n"),
            ("from t select id, val order by 0 select id", "positions count from 1"),
        ],
    )
    def test_a_position_past_the_columns_is_refused(self, query: str, why: str) -> None:
        with pytest.raises(ASQLError) as refused:
            asql.transpile(query)
        assert refused.value.code == "ERR-ORDER-NOT-KEPT"
        assert why.strip() in str(refused.value)

    def test_a_star_of_the_only_table_counts_its_columns(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        # Was refused: "this step gives the rows other columns".
        assert _ids(con, "from t order by 2 desc, 1 select t.*") == _ids(
            con, "from t order by 2 desc, 1"
        )


class TestAPluginStepThatReturnsASetOperation:
    """A plugin step that returns a UNION ends the order: its first branch
    is not given the ORDER BY (which no database takes there)."""

    def test_compiles_and_runs(self, con: duckdb.DuckDBPyConnection) -> None:
        query = "from t order by id limit 3 where id > 1 uall"
        sql = asql.transpile(query, plugins=PLUGINS)[-1]
        assert "ORDER BY __tmp1" not in sql
        assert sorted(_ids(con, query)) == [2, 3]

    def test_a_copy_of_the_rows_in_a_branch_has_no_order(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        # The step's second branch is a copy of the SELECT it was given: no
        # ORDER BY reaches it, or the union, from the stage before.
        query = "from t order by id limit 4 uall where id > 1"
        sql = asql.transpile(query, plugins=PLUGINS)[-1]
        for union in sqlglot.parse_one(sql).find_all(exp.Union):
            assert union.find(exp.Order) is None, sql
        assert sorted(_ids(con, query)) == [2, 3, 4]


class TestDistinctOnOnPostgres:
    """PostgreSQL wants the DISTINCT ON expressions to lead the ORDER BY: the
    row kept for each key is still the first in the order written, and the
    statement's rows come in that order."""

    STAGE = "from t order by -val limit 8 where id > 1 distinct on (grp)"

    def test_a_stage_leads_with_the_on_keys(self) -> None:
        sql = asql.transpile(
            f"{self.STAGE} group by grp (min(id) as id)", write="postgres"
        )[0]
        (stage,) = [
            cte.this
            for cte in sqlglot.parse_one(sql, read="postgres").find_all(exp.CTE)
            if cte.this.args.get("distinct")
        ]
        keys = [each.sql("postgres") for each in stage.args["order"].expressions]
        assert keys == ["grp", "__tmp1.val DESC NULLS LAST"]

    def test_the_statement_sorts_its_rows_as_written(self) -> None:
        sql = asql.transpile(
            "from t order by -val distinct on (grp)", write="postgres"
        )[0]
        tree = sqlglot.parse_one(sql, read="postgres")
        inner = tree.find(exp.Subquery)
        assert inner is not None
        assert [e.this.sql() for e in inner.this.args["order"].expressions] == [
            "grp",
            "val",
        ]
        assert [e.this.sql() for e in tree.args["order"].expressions] == ["val"]

    # Each sorted without ties; DuckDB keeps the first row of each key in the
    # order written, and returns the rows in that order.
    ORDERED = (
        f"{STAGE} select grp, id, val",
        "from t order by -val, id distinct on (grp)",
        # Keys the rows do not return: sorted by a column of their own.
        "from t order by -abs(val), id select id, grp distinct on (grp)",
        "from t order by val, id select -val as val, grp, id limit 6 distinct on (grp)",
        # A key an alias of the rows shadows: the input column, not the alias.
        "from t order by val, id select grp, -val as val, id distinct on (grp)",
        "from t order by val, id limit 8 where id > 0 "
        "select grp, -val as val, id distinct on (grp)",
        # A position counts the columns of the rows.
        "from t select grp, id order by -val, 2 distinct on (grp)",
        "from t select grp, id order by kind, 2 desc distinct on (grp)",
        "from t order by 4 desc, 1 distinct on (grp)",
        # Expressions, directions and NULLs.
        "from t order by val % 7 desc, id distinct on (grp)",
        "from t order by w nulls last, id select grp, id, w distinct on (grp)",
        "from t select grp, id, w order by w desc nulls first, id distinct on (grp)",
        # A join, by a key only one side has, and by one qualified.
        "from t & u as u1 on grp = u1.g order by -id distinct on (grp)",
        "from t & u as u1 on grp = u1.g order by t.id desc "
        "select grp, id, label distinct on (grp)",
        # A limit after it keeps the first rows in the order written, in a
        # stage too.
        "from t order by -val, id distinct on (grp) limit 2",
        "from t order by -val, id distinct on (grp) limit 2 where id > 0",
        "from t order by -val, id distinct on (grp) limit 2 offset 1 stash as s "
        "where s.id > 0",
        # Inside another query.
        "from t select id, (from t as t2 order by -val, id distinct on (grp) "
        "select id limit 1) as top order by id limit 2",
        "from (from t order by -val, id distinct on (grp) limit 3) as s order by id",
    )

    @pytest.mark.parametrize("query", ORDERED)
    def test_the_rows_are_duckdb_s(
        self, con: duckdb.DuckDBPyConnection, query: str
    ) -> None:
        # PostgreSQL's SQL, run by DuckDB: the same rows in the same order.
        pg = asql.transpile(query, write="postgres")[0]
        ours = con.sql(asql.transpile(query)[0]).fetchall()
        theirs = con.sql(sqlglot.transpile(pg, read="postgres", write="duckdb")[0])
        assert theirs.fetchall() == ours, pg

    @pytest.mark.parametrize("query", ORDERED)
    def test_postgres_returns_duckdb_s_rows_in_order(
        self, con: duckdb.DuckDBPyConnection, pg: t.Any, query: str
    ) -> None:
        sql = asql.transpile(query, write="postgres")[0]
        ours = con.sql(asql.transpile(query)[0]).fetchall()
        assert _comparable(pg.execute(sql), keep_order=True) == _comparable(
            ours, keep_order=True
        ), sql

    @pytest.mark.parametrize(
        "query",
        [
            # Both sides of the join have an `_o`: under the `*` the rows
            # have two, and the SELECT around the DISTINCT ON could not say
            # which.
            "from t & u as u1 on grp = u1.g order by t._o desc, id distinct on (grp)",
        ],
    )
    def test_a_key_the_rows_cannot_name_is_refused(self, query: str) -> None:
        assert asql.transpile(query)  # DuckDB takes it as it is
        with pytest.raises(ASQLError) as caught:
            asql.transpile(query, write="postgres")
        assert caught.value.code == "ERR-TARGET-DISTINCT-ON-ORDER"

    JOINED = "from t & u as u1 on grp = u1.g "

    @pytest.mark.parametrize(
        ("query", "schema"),
        [
            # An alias and a column of one table of the join in one key:
            # under the `*` it is no expression of the rows' columns, and a
            # column computed for it would be returned.
            (
                JOINED
                + "select *, -val as nv order by nv + t.p1, id distinct on (grp)",
                False,
            ),
            # With a schema the alias is written out (`(-val) + t._o`), and
            # both tables have `_o`.
            (
                JOINED
                + "select *, -val as nv order by nv + t._o, id distinct on (grp)",
                True,
            ),
            # A column of one table of the join, without a schema: the
            # other table may have one of that name.
            (JOINED + "order by t.p1 desc, id distinct on (grp)", False),
            # Both tables have `_o`, as the schema shows.
            (JOINED + "order by t._o desc, id distinct on (grp)", True),
        ],
    )
    def test_a_key_under_a_star_that_could_be_another_column_is_refused(
        self, con: duckdb.DuckDBPyConnection, query: str, schema: bool
    ) -> None:
        given = _t_schema() if schema else None
        assert con.sql(asql.transpile(query, schema=given)[0]).fetchall()
        with pytest.raises(ASQLError) as caught:
            asql.transpile(query, write="postgres", schema=given)
        assert caught.value.code == "ERR-TARGET-DISTINCT-ON-ORDER"

    def test_a_schema_shows_a_key_of_one_table_of_a_join(
        self, con: duckdb.DuckDBPyConnection
    ) -> None:
        # Only `t` has `p1`: the SELECT around the DISTINCT ON reads it by
        # name, and the rows come in DuckDB's order.
        for query in (
            self.JOINED + "order by t.p1 desc, id distinct on (grp)",
            self.JOINED
            + "select *, -val as nv order by nv + t.p1, id distinct on (grp)",
        ):
            sql = asql.transpile(query, write="postgres", schema=_t_schema())[0]
            ours = con.sql(asql.transpile(query, schema=_t_schema())[0]).fetchall()
            theirs = con.sql(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
            assert theirs.fetchall() == ours, sql


# =============================================================================
# DISTINCT ON on PostgreSQL, as a grid
# =============================================================================
# Every way an ordering key can relate to the columns of a `distinct on`'s
# rows, generated rather than chosen: where the `order by` sits, what its key
# names, what the select returns, the direction, and where the `distinct on`
# is. Each sorts by `<key> <direction>, id` (no ties). Each has to return on
# PostgreSQL the rows DuckDB returns, in DuckDB's order, or be refused with
# a code the shape is listed for in `DISTINCT_ON_DECLINES`. A case DuckDB
# itself refuses is not a query and is skipped.

# What the select returns; a key kind may need its own projection.
_DO_PROJECTIONS: dict[str, dict[str, str]] = {
    "named": {"*": "grp, id, p1, q1, -val as val, -w as nw"},
    "star and named": {"*": "*, -w as nw", "shadowing alias": "*, -val as val"},
    "star": {"*": "*"},
}
# What the key names: the same text before and after the select, which
# means an input column before it and the select's own column after it.
_DO_KEYS: dict[str, str] = {
    "input column": "p1",
    "shadowing alias": "val",
    "other alias": "nw",
    "expression over an alias": "nw * 2",
    "expression over input": "q1 - p1",
    "position": "4",
}
_DO_DIRECTIONS = {"asc": "", "desc nulls last": " desc nulls last"}
_DO_PLACES: dict[str, tuple[str, str]] = {
    "top": ("from t ", ""),
    "over a stage": ("from t order by id limit 11 where id > 0 ", ""),
    "limit after": ("from t ", " limit 2"),
}


@dataclass(frozen=True)
class DistinctOnCase:
    order: str  # "before select" / "after select"
    key: str
    columns: str
    direction: str
    place: str
    schema: bool

    @property
    def query(self) -> str:
        projections = _DO_PROJECTIONS[self.columns]
        select = "select " + projections.get(self.key, projections["*"])
        order = f"order by {_DO_KEYS[self.key]}{_DO_DIRECTIONS[self.direction]}, id"
        head, tail = _DO_PLACES[self.place]
        steps = (
            f"{order} {select}"
            if self.order == "before select"
            else f"{select} {order}"
        )
        return f"{head}{steps} distinct on (grp){tail}"


DISTINCT_ON_GRID = [
    DistinctOnCase(*each)
    for each in itertools.product(
        ("before select", "after select"),
        _DO_KEYS,
        _DO_PROJECTIONS,
        _DO_DIRECTIONS,
        _DO_PLACES,
        (False, True),
    )
]


@functools.cache
def _t_schema() -> Schema:
    """The columns of `t` and `u`, for the cases compiled with a schema."""
    con = connect()
    return Schema.from_dict(
        {
            "tables": {
                name: {
                    "columns": {
                        column: str(kind)
                        for column, kind in zip(
                            con.table(name).columns, con.table(name).types, strict=True
                        )
                    }
                }
                for name in ("t", "u")
            }
        }
    )


def _distinct_on_sql(case: DistinctOnCase, dialect: str) -> str:
    schema = _t_schema() if case.schema else None
    return asql.transpile(case.query, write=dialect, schema=schema)[0]


# The shapes PostgreSQL's SQL may be refused for, with the code: the case
# → why. Strict: each listed shape has to be refused, and nothing else.
DISTINCT_ON_DECLINES: dict[str, tuple[str, t.Callable[[DistinctOnCase], bool]]] = {
    "ERR-TARGET-STAR-NEEDS-SCHEMA": (
        "`select *, -val as val` leaves the table's `val` out of the `*`, "
        "which PostgreSQL can only write with the columns listed",
        lambda case: (
            case.columns == "star and named"
            and case.key == "shadowing alias"
            and not case.schema
        ),
    ),
}


def _distinct_on_id(case: DistinctOnCase) -> str:
    return case.query + (" (schema)" if case.schema else "")


def _distinct_on_outcome(
    con: duckdb.DuckDBPyConnection, case: DistinctOnCase
) -> tuple[str, str, list[t.Any]]:
    """("sql", PostgreSQL's SQL, DuckDB's rows), ("refused", code, []), or
    ("not a query", "", []) when the query is refused or fails on DuckDB."""
    try:
        ours = con.sql(_distinct_on_sql(case, "duckdb")).fetchall()
    except (ASQLError, duckdb.Error):
        return "not a query", "", []
    try:
        return "sql", _distinct_on_sql(case, "postgres"), ours
    except ASQLError as error:
        return "refused", str(error.code), []


def _declined(case: DistinctOnCase) -> str | None:
    for code, (_, shape) in DISTINCT_ON_DECLINES.items():
        if shape(case):
            return code
    return None


@pytest.mark.parametrize("case", DISTINCT_ON_GRID, ids=_distinct_on_id)
def test_distinct_on_on_duckdb(
    con: duckdb.DuckDBPyConnection, case: DistinctOnCase
) -> None:
    """PostgreSQL's SQL, run by DuckDB: DuckDB's rows in DuckDB's order."""
    kind, sql, ours = _distinct_on_outcome(con, case)
    if kind == "not a query":
        pytest.skip("DuckDB refuses the query itself")
    if kind == "refused":
        assert _declined(case) == sql, f"{case.query}: refused with {sql}"
        return
    assert _declined(case) is None, f"{case.query}: compiled, listed as refused"
    theirs = con.sql(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
    assert theirs.fetchall() == ours, sql


@pytest.mark.parametrize("case", DISTINCT_ON_GRID, ids=_distinct_on_id)
def test_distinct_on_on_postgres(
    con: duckdb.DuckDBPyConnection, pg: t.Any, case: DistinctOnCase
) -> None:
    """The same on PostgreSQL itself."""
    kind, sql, ours = _distinct_on_outcome(con, case)
    if kind != "sql":
        pytest.skip(kind)
    assert _comparable(pg.execute(sql), keep_order=True) == _comparable(
        ours, keep_order=True
    ), sql


# The order a stage is read in, written back by each writer: shapes the
# writers print as SQL text (a `with recursive`, a subquery) or name.
WRITTEN_BACK = [
    "from t recurse(parent_id) order by id select 100 - id as id, grp, val limit 3 "
    "where val > 0",
    "from t select id, (from t as t2 order by val limit 1000 where id > 2 "
    "select id limit 1) as first_id limit 1",
    "from (from t order by val limit 1000 where id > 2) as w limit 3",
    "from t order by id select 100 - id as id, grp limit 4 stash as s where s.id > 97",
    "from t order by id select 100 - id as id, grp limit 4 stash as s & u on s.grp = u.g",
    "from t order by -val limit 8 where id > 1 distinct on (grp) group by grp (min(id) as id)",
    "from t select abs(val), id order by 1 desc select id",
    "from t order by id limit 3 where id > 1 uall",
]


@pytest.mark.parametrize("kind", ["text", "visual"])
@pytest.mark.parametrize("query", WRITTEN_BACK)
def test_the_writers_keep_the_order(query: str, kind: str) -> None:
    assert read_back(query, kind) is None
