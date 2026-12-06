"""The folding contract: a step reads the rows of the step before it.

The compiler does not print one query per step. It folds consecutive steps
into one SELECT and closes a stage (`WITH __tmp1 AS ...`) only where a step
cannot be merged. Whether it folded soundly is checked here for every ordered
pair of pipeline steps, and for a sample of triples: the query is compiled as
written, and again with a stage forced between the steps (`stash as`), both
are run on DuckDB over the same rows, and the results have to be the same.

The steps come from the registry, so a new step is covered when it is
registered. It needs one or more concrete spellings in `INSTANCES`; a step
that has none fails `test_every_step_has_an_instance`.

Three tables say where the two forms are not expected to agree, each entry
with its reason: `BOUND` (a step that completes the one before it has no
staged form of its own), `BY_DESIGN` (the language defines the folded pair
as one construct) and `XFAIL` (known compiler bugs, strict).
"""

from __future__ import annotations

import itertools
import random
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

# =============================================================================
# The rows
# =============================================================================
# `id` is unique, so an ordering by it has no ties; `val` is unique where it
# is not NULL. `grp`, `val`, `w` and `tags` have NULLs. `u.g` is unique: a
# join on it never repeats a row of `t`.
# `_o` is the name the compiler gives an ordering key it carries through a
# stage: the table having one of its own must not confuse it.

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
  ('a', 'A'), ('b', 'B'), ('z', 'Z')
) v(g, label);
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


@top.step("top", reads_output=False)
def _top(p: t.Any, query: exp.Select) -> exp.Select:  # top 2 by id
    n = p.expect(p._parse_number(), "a number", after="top")
    p.expect_word("by", after=f"top {n.name}")
    key = p.expect(p._parse_column(), "a column", after="by")
    return query.order_by(exp.Ordered(this=key, desc=True), copy=False).limit(
        n, copy=False
    )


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
}

# A step that completes an earlier one and has no staged form of its own:
# keyword → (the steps it completes, its own word, the word it is spelled
# with over a stage). `having` filters the groups of the `group by` before
# it; with a stage right after that `group by` the same filter is a `where`.
# A stage anywhere else between the two is not a query (see `spell`).
BOUND: dict[str, tuple[frozenset[str], str, str]] = {
    "HAVING": (frozenset({"GROUP BY", "SPINE"}), "having", "where"),
}

# Steps after which `limit` / `offset` pick rows in an order no one chose.
RANDOM_ORDER = frozenset({"SAMPLE"})
PAGING = frozenset({"LIMIT", "OFFSET"})

# The spellings that order the rows, and the columns they order by. A result
# whose last step is one of these is compared in order, on those columns:
# rows that tie on them (two NULL-extended rows of an outer join) may come
# either way.
ORDERING: dict[str, tuple[str, ...]] = {
    "order by id": ("id",),
    "order by -val, id": ("val", "id"),
    "top 2 by id": ("id",),
}


@dataclass(frozen=True)
class Step:
    keyword: str
    text: str


Steps = tuple[Step, ...]


def all_steps(
    registry: t.Any = REGISTRY, instances: t.Mapping[str, tuple[str, ...]] = INSTANCES
) -> list[Step]:
    return [
        Step(keyword, text)
        for keyword in sorted(registry.steps)
        for text in instances.get(keyword, ())
    ]


def missing_instances(
    registry: t.Any, instances: t.Mapping[str, tuple[str, ...]]
) -> list[str]:
    return sorted(keyword for keyword in registry.steps if not instances.get(keyword))


def spell(steps: Steps, cuts: t.Collection[int] = ()) -> str | None:
    """The query for `steps`; a stage is forced before each position in
    `cuts` (1 is between the first step and the second).

    None when a cut separates a bound step from the step it completes and
    anything but bound steps of its kind is between them: there is no such
    query.
    """
    parts = ["from t"]
    for position, step in enumerate(steps):
        text = step.text
        if position in cuts:
            parts.append(f"stash as stage{position}")
        if step.keyword in BOUND:
            completes, written, staged = BOUND[step.keyword]
            owner = max(
                (i for i in range(position) if steps[i].keyword in completes),
                default=None,
            )
            if owner is not None and any(owner < cut <= position for cut in cuts):
                between = steps[owner + 1 : position]
                if any(other.keyword != step.keyword for other in between):
                    return None
                text = staged + text.removeprefix(written)
        # A symbol (`& u`, `* one`) after an expression would be read as its
        # operator; the pipe says a step starts.
        parts.append(("" if text[0].isalpha() else "| ") + text)
        parts[-1] = parts[-1].replace("{n}", str(position + 1))
    return " ".join(parts).replace("| |", "|").removesuffix(" |")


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
        return "sql", asql.transpile(query, write=dialect, plugins=PLUGINS)[0], ""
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


def _order_keys(steps: Steps, outcome: Outcome) -> list[tuple[t.Any, ...]] | None:
    """The values of the ordering columns, row by row, when the last step
    orders the rows; else None."""
    keys = ORDERING.get(steps[-1].text)
    if keys is None:
        return None
    if not set(keys) <= set(outcome.columns):
        return list(outcome.rows)  # ordered by a column the result does not have
    at = [outcome.columns.index(key) for key in keys]
    return [tuple(row[index] for index in at) for row in outcome.rows]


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


def arbitrary_pick(steps: Steps) -> bool:
    """A `limit` or `offset` reads rows in a random order: which rows it
    keeps is not defined, so the two forms need only both run."""
    shuffled = False
    for step in steps:
        if step.keyword in RANDOM_ORDER:
            shuffled = True
        elif step.keyword == "ORDER BY":
            shuffled = False
        elif step.keyword in PAGING and shuffled:
            return True
    return False


def difference(steps: Steps, folded: Outcome, staged: Outcome) -> str | None:
    """Why the two forms disagree, or None. Both declining is agreement."""
    for outcome in (folded, staged):
        if outcome.kind in ("invalid", "crashed"):
            return _report(f"{outcome.kind}: {outcome.detail}", folded, staged)
    if folded.declined and staged.declined:
        return None
    if folded.code in DECLINES or staged.code in DECLINES:
        return None
    if folded.declined != staged.declined:
        declined, other = (folded, staged) if folded.declined else (staged, folded)
        which = "folded" if declined is folded else "staged"
        return _report(
            f"the {which} form is {declined.kind} ({declined.detail.splitlines()[0]}) "
            f"and the other returns {len(other.rows)} rows",
            folded,
            staged,
        )
    if _names(folded.columns) != _names(staged.columns):
        return _report("different columns", folded, staged)
    if arbitrary_pick(steps):
        return None
    if _multiset(folded.rows) != _multiset(staged.rows):
        return _report("different rows", folded, staged)
    if _order_keys(steps, folded) != _order_keys(steps, staged):
        return _report("different order", folded, staged)
    return None


def _report(what: str, folded: Outcome, staged: Outcome) -> str:
    lines = [what]
    for name, outcome in (("folded", folded), ("staged", staged)):
        lines += [f"  {name}: {outcome.query}", f"    sql:  {outcome.sql}"]
        if outcome.ran:
            lines.append(f"    cols: {outcome.columns}")
            lines += [f"    {row}" for row in outcome.rows]
        else:
            lines.append(f"    {outcome.kind}: {outcome.detail}")
    return "\n".join(lines)


def stagings(count: int) -> list[tuple[int, ...]]:
    """Every way to force one or more stages between `count` steps."""
    positions = range(1, count)
    return [
        cuts
        for size in range(1, count)
        for cuts in itertools.combinations(positions, size)
    ]


def check(con: duckdb.DuckDBPyConnection, steps: Steps) -> tuple[str | None, bool]:
    """(what differs between the folded form and a staged one, whether any
    form ran at all)."""
    written = spell(steps)
    assert written is not None
    folded = run(con, written)
    ran = folded.ran
    for cuts in stagings(len(steps)):
        query = spell(steps, cuts)
        if query is None:
            continue
        staged = run(con, query)
        ran = ran or staged.ran
        problem = difference(steps, folded, staged)
        if problem:
            return problem, ran
    return None, ran


# =============================================================================
# Where the two forms are not expected to agree
# =============================================================================

Key = tuple[str, ...]  # the step texts, `{n}` unfilled

# Where the compiler declines to fold and says so: an error with one of
# these codes tells the user what to write instead, and a stage of their own
# is one of the things it accepts. The form that is refused has no rows to
# compare; the other forms of the same steps are still compared.
DECLINES: dict[str, str] = {
    "ERR-RECURSE-AFTER-STEP": "`recurse` walks a table, not the rows of a step",
    "ERR-RECURSE-NEEDS-TABLE": "`recurse` walks a table, not the rows of a step",
    "ERR-STAR-COLUMN-NEEDS-TABLE": (
        "`except`, `rename` and `replace` after a join ask which table the column is in"
    ),
    "ERR-ORDER-KEY-NEEDS-TABLE": (
        "an `order by` before a `select` that reuses the name, over a join"
    ),
    "ERR-JOIN-OUTER-AFTER-WHERE": (
        "a right or full join after a join and a `where`: the filter cannot "
        "be kept on the left side alone"
    ),
    "ERR-ORDER-NOT-KEPT": (
        "a second `limit` or `offset` cannot be given the ordering of the first"
    ),
    "ERR-STEP-AFTER-BARE-GROUP": "a `group by` without a block awaits its `select`",
    "ERR-PIVOT-GROUP-WITH-AGGREGATES": "`pivot ... group by` takes keys only",
    "ERR-PIVOT-GROUP-KEY-NOT-COLUMN": "`pivot ... group by` takes columns only",
}

# The language defines the folded pair as one construct. The entry is checked
# to differ, so one that starts to agree has to be removed from here.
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
_PIVOT_KEYS = "`pivot ... group by keys` is one construct: the keys of the pivot"

BY_DESIGN: dict[Key, str] = {
    ("limit 3", "offset 2"): _PAGING_PAIR,
    ("where val > 25", "recurse(parent_id)"): _RECURSE_START,
    ("where grp = 'a' or id > 6", "recurse(parent_id)"): _RECURSE_START,
    ("select grp", "order by id"): _ORDER_COMPLETES,
    ("select grp", "order by -val, id"): _ORDER_COMPLETES,
    ("select grp", _QUALIFY): _QUALIFY_COMPLETES,
    ("select id, grp, 100 - val as val", _QUALIFY): _QUALIFY_COMPLETES,
    ("replace val with 100 - val", _QUALIFY): _QUALIFY_COMPLETES,
    (_GROUP, _QUALIFY): _QUALIFY_COMPLETES,
    (_AGGREGATES, _QUALIFY): _QUALIFY_COMPLETES,
    (_SPINE, _QUALIFY): _QUALIFY_COMPLETES,
    ("pivot sum(w) by kind values ('x', 'y')", "group by grp"): _PIVOT_KEYS,
}

# Compiler bugs that are known and open. Strict: a fix has to remove the entry.
XFAIL: dict[Key, str] = {
    # <known>
    ("& u as u{n} on grp = u{n}.g", "explode tags as tag{n}"): "different columns",
    ("&? u as u{n} on grp = u{n}.g", "explode tags as tag{n}"): "different columns",
    (
        "* one as o{n}",
        "cross join one as o{n}",
        "unpivot p{n}, q{n} into name{n}, value{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    ("* one as o{n}", "explode tags as tag{n}"): "different columns",
    (
        "* one as o{n}",
        "pivot sum(w) by kind values ('x', 'y')",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "* one as o{n}",
        "pivot sum(w) by kind values ('x', 'y')",
        "right join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "* one as o{n}",
        "pivot sum(w) by kind values ('x', 'y')",
        "where val > 25",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "* one as o{n}",
        "unpivot p{n}, q{n} into name{n}, value{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    ("?& u as u{n} on grp = u{n}.g", "explode tags as tag{n}"): "different columns",
    (
        "?& u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
        "distinct",
    ): "different columns",
    (
        "?& u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
        "top 2 by id",
    ): "different columns",
    ("?&? u as u{n} on grp = u{n}.g", "explode tags as tag{n}"): "different columns",
    (
        "?&? u as u{n} on grp = u{n}.g",
        "pivot sum(w) by kind values ('x', 'y')",
        "right join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "cross join one as o{n}",
        "& u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    ("cross join one as o{n}", "explode tags as tag{n}"): "different columns",
    (
        "cross join one as o{n}",
        "group by grp",
        "distinct",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "cross join one as o{n}",
        "pivot sum(w) by kind values ('x', 'y')",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "cross join one as o{n}",
        "unpivot p{n}, q{n} into name{n}, value{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "deduplicate by grp order by -val, -id",
        "explode tags as tag{n}",
        "join u as u{n} on grp = u{n}.g",
    ): "different columns",
    (
        "except e{n}",
        "join u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "except e{n}",
        "top 2 by id",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "except e{n}",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "left join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "except e{n}",
        "where grp = 'a' or id > 6",
        "recurse(parent_id)",
    ): "different rows",
    ("explode tags as tag{n}", "& u as u{n} on grp = u{n}.g"): "different columns",
    (
        "explode tags as tag{n}",
        "& u as u{n} on grp = u{n}.g",
        "order by id",
    ): "different columns",
    ("explode tags as tag{n}", "&? u as u{n} on grp = u{n}.g"): "different columns",
    ("explode tags as tag{n}", "* one as o{n}"): "different columns",
    ("explode tags as tag{n}", "?& u as u{n} on grp = u{n}.g"): "different columns",
    ("explode tags as tag{n}", "?&? u as u{n} on grp = u{n}.g"): "different columns",
    (
        "explode tags as tag{n}",
        "?&? u as u{n} on grp = u{n}.g",
        "pivot sum(w) by kind values ('x', 'y')",
    ): "different columns",
    ("explode tags as tag{n}", "cross join one as o{n}"): "different columns",
    (
        "explode tags as tag{n}",
        "full join u as u{n} on grp = u{n}.g",
    ): "different columns",
    ("explode tags as tag{n}", "join u as u{n} on grp = u{n}.g"): "different columns",
    (
        "explode tags as tag{n}",
        "left join u as u{n} on grp = u{n}.g",
    ): "different columns",
    (
        "explode tags as tag{n}",
        "right join u as u{n} on grp = u{n}.g",
    ): "different columns",
    (
        "explode tags as tag{n}",
        "right join u as u{n} on grp = u{n}.g",
        "sample 1000 per grp",
    ): "different columns",
    (
        "extend id + 100 as id{n}",
        "pivot sum(w) by kind values ('x', 'y')",
        "?& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "full join u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "group by grp",
        "distinct",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "group by grp",
        "limit 3",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "group by grp",
        "limit 3",
        "offset 2",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "group by grp",
        "offset 2",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "group by grp",
        "select grp",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "group by grp",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "group by grp",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
        "replace val with 100 - val",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "group by grp (sum(val) as val, min(id) as id)",
        "group by grp (sum(val) as val, min(id) as id)",
        "qualify row_number() over (partition by grp order by -val, id) = 1",
    ): 'the folded form is rejected (Binder Error: column "val" must appear in the GROUP BY clause or must be part of ',
    ("join u as u{n} on grp = u{n}.g", "explode tags as tag{n}"): "different columns",
    (
        "join u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "left join u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "left join u as u{n} on grp = u{n}.g",
        "pivot sum(w) by kind values ('x', 'y')",
        "* one as o{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "limit 3",
        "?&? u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    ("limit 3", "offset 2", "deduplicate by grp order by -val, -id"): "different rows",
    (
        "limit 3",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): "different rows",
    (
        "limit 3",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): "different rows",
    (
        "number by -val, id as rn{n}",
        "pivot sum(w) by kind values ('x', 'y')",
        "right join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    ("number by -val, id as rn{n}", "top 2 by id", "offset 2"): "different rows",
    (
        "number by -val, id as rn{n}",
        "top 2 by id",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): "different rows",
    (
        "offset 2",
        "?& u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "offset 2",
        "?&? u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "offset 2",
        "pivot sum(w) by kind values ('x', 'y')",
        "?& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "offset 2",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): "different rows",
    (
        "offset 2",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): "different rows",
    (
        "offset 2",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
        "extend val * 2 as x{n}",
    ): "different rows",
    (
        "offset 2",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "sample 100%",
    ): 'invalid: Parser Error: syntax error at or near "TABLESAMPLE"',
    (
        "order by -val, id",
        "?& u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    ("order by -val, id", "dense rank by -id as dr{n}", "limit 3"): "different rows",
    (
        "order by -val, id",
        "explode tags as tag{n}",
        "join u as u{n} on grp = u{n}.g",
    ): "different columns",
    (
        "order by -val, id",
        "limit 3",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): 'the folded form is rejected (Binder Error: column "val" must appear in the GROUP BY clause or must be part of ',
    (
        "order by -val, id",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): 'the folded form is rejected (Binder Error: column "val" must appear in the GROUP BY clause or must be part of ',
    (
        "order by -val, id",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
        "&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: column "val" must appear in the GROUP BY clause or must be part of ',
    ("order by -val, id", "top 2 by id"): "different rows",
    (
        "order by -val, id",
        "top 2 by id",
        "& u as u{n} on grp = u{n}.g",
    ): "different rows",
    (
        "order by -val, id",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "?&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    ("order by id", "number by -val, id as rn{n}", "top 2 by id"): "different rows",
    ("order by id", "per grp number by id as n{n}", "limit 3"): "different rows",
    (
        "order by id",
        "pivot sum(w) by kind values ('x', 'y')",
        "?&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "order by id",
        "select grp",
        "order by -val, id",
    ): 'the folded form is rejected (Binder Error: Referenced column "val" not found in FROM clause!)',
    (
        "order by id",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): 'the folded form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "order by id",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
        "where val > 25",
    ): 'the folded form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    ("order by id", "top 2 by id"): "different rows",
    (
        "per grp number by id as n{n}",
        "offset 2",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): "different rows",
    (
        "per grp number by id as n{n}",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "?& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "& u as u{n} on grp = u{n}.g",
        "qualify row_number() over (partition by grp order by -val, id) = 1",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "* one as o{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "?& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "?&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "cross join one as o{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "full join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "group by grp",
        "full join u as u{n} on grp = u{n}.g",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "join u as u{n} on grp = u{n}.g",
        "& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "left join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "left join u as u{n} on grp = u{n}.g",
        "distinct",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "left join u as u{n} on grp = u{n}.g",
        "extend id + 100 as id{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "left join u as u{n} on grp = u{n}.g",
        "select * |",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "right join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "sample 100%",
    ): 'invalid: Parser Error: syntax error at or near "TABLESAMPLE"',
    (
        "pivot sum(w) by kind values ('x', 'y')",
        "sample 100%",
        "select id, grp, 100 - val as val",
    ): 'invalid: Parser Error: syntax error at or near "TABLESAMPLE"',
    (
        "rank by id as rk{n}",
        "explode tags as tag{n}",
        "&? u as u{n} on grp = u{n}.g",
    ): "different columns",
    (
        "rank by id as rk{n}",
        "pivot sum(w) by kind values ('x', 'y')",
        "& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "rank by id as rk{n}",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "cross join one as o{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "rank by id as rk{n}",
        "where grp = 'a' or id > 6",
        "recurse(parent_id)",
    ): "different rows",
    (
        "recurse(parent_id)",
        "order by -val, id",
        "per grp number by id as n{n}",
    ): "different rows",
    (
        "recurse(parent_id)",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "sample 100%",
    ): 'invalid: Parser Error: syntax error at or near "TABLESAMPLE"',
    (
        "rename e{n} as r{n}",
        "pivot sum(w) by kind values ('x', 'y')",
        "join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "rename e{n} as r{n}",
        "select grp",
        "order by -val, id",
    ): 'the staged form is rejected (Binder Error: Referenced column "val" not found in FROM clause!)',
    (
        "replace val with 100 - val",
        "qualify row_number() over (partition by grp order by -val, id) = 1",
        "* one as o{n}",
    ): "different rows",
    (
        "right join u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "right join u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
        "extend id + 100 as id{n}",
    ): "different columns",
    (
        "right join u as u{n} on grp = u{n}.g",
        "group by grp",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): 'the staged form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "right join u as u{n} on grp = u{n}.g",
        "join u as u{n} on grp = u{n}.g",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "right join u as u{n} on grp = u{n}.g",
        "pivot sum(w) by kind values ('x', 'y')",
        "?&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "right join u as u{n} on grp = u{n}.g",
        "where grp = 'a' or id > 6",
        "explode tags as tag{n}",
    ): "different columns",
    (
        "sample 100%",
        "pivot sum(w) by kind values ('x', 'y')",
        "full join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "sample 1000 per grp",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "left join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "select * |",
        "top 2 by id",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): 'the folded form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "select grp",
        "order by id",
        "sample 100%",
    ): 'the staged form is rejected (Binder Error: Referenced column "id" not found in FROM clause!)',
    (
        "select grp",
        "qualify row_number() over (partition by grp order by -val, id) = 1",
        "order by -val, id",
    ): "the staged form is rejected (Binder Error: Referenced column val not found in FROM clause and can't find in al",
    (
        "select grp",
        "top 2 by id",
    ): 'the staged form is rejected (Binder Error: Referenced column "id" not found in FROM clause!)',
    (
        "select id, grp, 100 - val as val",
        "offset 2",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): "different rows",
    (
        "select id, grp, 100 - val as val",
        "select grp",
        "order by id",
    ): 'the staged form is rejected (Binder Error: Referenced column "id" not found in FROM clause!)',
    (
        "select sum(val) as val, min(id) as id, max(grp) as grp",
        "having val > 25",
    ): "the staged form is rejected (Binder Error: column val must appear in the GROUP BY clause or be used in an aggr",
    (
        "select sum(val) as val, min(id) as id, max(grp) as grp",
        "having val > 25",
        "deduplicate by grp order by -val, -id",
    ): "the staged form is rejected (Binder Error: column val must appear in the GROUP BY clause or be used in an aggr",
    (
        "select sum(val) as val, min(id) as id, max(grp) as grp",
        "pivot sum(w) by kind values ('x', 'y')",
        "sample 100%",
    ): 'invalid: Parser Error: syntax error at or near "TABLESAMPLE"',
    (
        "stash as s{n}",
        "limit 3",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): "different rows",
    (
        "stash as s{n}",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "?&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "s1" not found!)',
    ("top 2 by id", "offset 2"): "different rows",
    ("top 2 by id", "offset 2", "explode tags as tag{n}"): "different rows",
    (
        "top 2 by id",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): "different rows",
    (
        "top 2 by id",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
    ): 'the folded form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "top 2 by id",
        "select sum(val) as val, min(id) as id, max(grp) as grp",
        "extend val * 2 as x{n}",
    ): 'the folded form is rejected (Binder Error: column "id" must appear in the GROUP BY clause or must be part of a',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "* one as o{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "* one as o{n}",
        "cross join one as o{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "* one as o{n}",
        "order by id",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "* one as o{n}",
        "stash as s{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "?& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "?& u as u{n} on grp = u{n}.g",
        "rank by id as rk{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "?&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "cross join one as o{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "cross join one as o{n}",
        "order by -val, id",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "explode tags as tag{n}",
        "full join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "full join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "left join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "order by -val, id",
        "& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "order by -val, id",
        "full join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "pivot sum(w) by kind values ('x', 'y')",
        "cross join one as o{n}",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "right join u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "right join u as u{n} on grp = u{n}.g",
        "?& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "right join u as u{n} on grp = u{n}.g",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): 'the staged form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "sample 100%",
    ): 'invalid: Parser Error: syntax error at or near "TABLESAMPLE"',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "sample 100%",
        "select id, grp, val, row_number() over (order by -val, id) as rw{n}",
    ): 'invalid: Parser Error: syntax error at or near "TABLESAMPLE"',
    (
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "where grp = 'a' or id > 6",
        "&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "t" not found!)',
    (
        "where grp = 'a' or id > 6",
        "explode tags as tag{n}",
        "join u as u{n} on grp = u{n}.g",
    ): "different columns",
    (
        "where grp = 'a' or id > 6",
        "pivot sum(w) by kind values ('x', 'y')",
        "& u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "where grp = 'a' or id > 6",
        "recurse(parent_id)",
        "number by -val, id as rn{n}",
    ): "different rows",
    (
        "where grp = 'a' or id > 6",
        "unpivot p{n}, q{n} into name{n}, value{n}",
        "&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    (
        "where val > 25",
        "pivot sum(w) by kind values ('x', 'y')",
        "?&? u as u{n} on grp = u{n}.g",
    ): 'the folded form is rejected (Binder Error: Referenced table "__tmp1" not found!)',
    # </known>
}


def _key(steps: Steps) -> Key:
    return tuple(step.text for step in steps)


def _id(steps: Steps) -> str:
    return " | ".join(step.text for step in steps)


PAIRS: list[Steps] = list(itertools.product(all_steps(), repeat=2))

# Triples: every step spelling takes each position a few times.
_TRIPLES_PER_SPELLING = 12


def _triples() -> list[Steps]:
    steps = all_steps()
    rng = random.Random(20240601)
    chosen: dict[Key, Steps] = {}
    for position in range(3):
        for step in steps:
            for _ in range(_TRIPLES_PER_SPELLING):
                triple = [rng.choice(steps) for _ in range(3)]
                triple[position] = step
                chosen[_key(tuple(triple))] = tuple(triple)
    return list(chosen.values())


TRIPLES: list[Steps] = _triples()


def _params(cases: list[Steps]) -> list[t.Any]:
    params = []
    for steps in cases:
        marks = []
        if _key(steps) in XFAIL:
            marks.append(pytest.mark.xfail(reason=XFAIL[_key(steps)], strict=True))
        params.append(pytest.param(steps, id=_id(steps), marks=marks))
    return params


def _assert_contract(con: duckdb.DuckDBPyConnection, steps: Steps) -> None:
    problem, ran = check(con, steps)
    if _key(steps) in BY_DESIGN:
        assert problem, (
            f"`{_id(steps)}` is listed in BY_DESIGN "
            f"({BY_DESIGN[_key(steps)]}) and the two forms agree: remove it"
        )
        return
    assert problem is None, problem
    if not ran:
        pytest.skip("not a query in either form")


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
        known = {step.text for step in all_steps()}
        for table in (BY_DESIGN, XFAIL):
            for key in table:
                assert set(key) <= known, key
        assert set(ORDERING) <= known

    def test_the_decline_codes_exist(self) -> None:
        assert set(DECLINES) <= set(REGISTRY.diagnostics)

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


# =============================================================================
# The same queries on the other targets: SQL, or a coded refusal
# =============================================================================

TARGETS = ("postgres", "bigquery", "snowflake", "mysql")

# Target → why it has cases that crash. Strict, like XFAIL.
CRASHES: dict[str, str] = {
    "bigquery": "`recurse(...) explode ...`: AttributeError in the generator",
}


@pytest.mark.parametrize(
    "dialect",
    [
        pytest.param(
            target,
            marks=[pytest.mark.xfail(reason=CRASHES[target], strict=True)]
            if target in CRASHES
            else [],
        )
        for target in TARGETS
    ],
)
def test_every_case_compiles_or_is_refused(dialect: str) -> None:
    crashed = []
    for steps in [*PAIRS, *TRIPLES]:
        # The staged forms of the triples are the pairs' queries over again.
        for cuts in [(), *(stagings(2) if len(steps) == 2 else ())]:
            query = spell(steps, cuts)
            if query is None:
                continue
            kind, _, detail = compile_(query, dialect)
            if kind == "crashed":
                crashed.append(f"{query}\n    {detail}")
    assert not crashed, f"{len(crashed)} on {dialect}:\n" + "\n".join(crashed[:40])
