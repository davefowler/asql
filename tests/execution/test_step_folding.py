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
# `recurse` with no `where` before it starts from every row and returns a
# row once for each ancestor it has: rows alike but for `_level`, which tie
# in every ordering used here. `unpivot` returns each row once a column. A step after it that depends on the order of
# rows (numbering, keeping one per group, paging) may differ between forms.
REPEATS_ROWS = frozenset({"RECURSE", "UNPIVOT"})
ORDER_SENSITIVE = frozenset(
    {
        "PER",
        "NUMBER",
        "DEDUPLICATE",
        "QUALIFY",
        "LIMIT",
        "OFFSET",
        "TOP",
        "HIGHEST",
        "BEST",
        "SELECT",
    }
)

# The spellings that order the rows, and the columns they order by. A result
# whose last step is one of these is compared in order, on those columns:
# rows that tie on them (two NULL-extended rows of an outer join) may come
# either way.
ORDERING: dict[str, tuple[str, ...]] = {
    "order by id": ("id",),
    "order by -val, id": ("val", "id"),
    "top 2 by id": ("id",),
    "highest 2 by id": ("id",),
    "best 2 by id": ("id",),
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
        if repeated and step.keyword in ORDER_SENSITIVE:
            return True
        repeated = repeated or step.keyword in REPEATS_ROWS
        if step.keyword in RANDOM_ORDER:
            shuffled = True
        elif step.text in ORDERING:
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


def difference(
    steps: Steps, folded: Outcome, staged: Outcome, cuts: t.Collection[int] = ()
) -> str | None:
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
    if arbitrary_pick(steps, cuts):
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
        problem = difference(steps, folded, staged, cuts)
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
    "ERR-HAVING-WITHOUT-GROUP": (
        "`having` belongs to the `group by` before it: a stage of the user's "
        "between the two takes it away, and is refused"
    ),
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
_GROUP_SELECT = (
    "`group by k select ...` is one construct: the `select` is the "
    "projection of the grouping (and `select *` of one is SQL's own error)"
)
_PIVOT_KEYS = "`pivot ... group by keys` is one construct: the keys of the pivot"

BY_DESIGN: dict[Key, str] = {
    ("limit 3", "offset 2"): _PAGING_PAIR,
    ("where val > 25", "recurse(parent_id)"): _RECURSE_START,
    ("where grp = 'a' or id > 6", "recurse(parent_id)"): _RECURSE_START,
    ("select grp", "order by id"): _ORDER_COMPLETES,
    ("select grp", "order by -val, id"): _ORDER_COMPLETES,
    # A plugin's step that sorts, and says it completes the SELECT.
    ("select grp", "highest 2 by id"): _ORDER_COMPLETES,
    ("select grp", "best 2 by id"): _ORDER_COMPLETES,
    ("group by grp", _AGGREGATES): _GROUP_SELECT,
    ("group by grp", "select * |"): _GROUP_SELECT,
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


def _has_a_pair_by_design(steps: Steps) -> bool:
    return len(steps) > 2 and any(
        _key(steps[i : i + 2]) in BY_DESIGN for i in range(len(steps) - 1)
    )


def _assert_contract(con: duckdb.DuckDBPyConnection, steps: Steps) -> None:
    problem, ran = check(con, steps)
    if _has_a_pair_by_design(steps):
        return  # the pair inside it is one construct; nothing to compare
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
        (sql,) = asql.transpile("from dup where x > 1 top 2 by x", plugins=PLUGINS)
        assert sql == (
            "WITH __tmp1 AS (SELECT * FROM dup WHERE x > 1) "
            "SELECT * FROM __tmp1 ORDER BY x DESC LIMIT 2"
        )
        (sql,) = asql.transpile("from dup where x > 1 best 2 by x", plugins=PLUGINS)
        assert sql == "SELECT * FROM dup WHERE x > 1 ORDER BY x DESC LIMIT 2"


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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "open: an `order by` that a later step closes into a stage is not "
        "given again to the `limit` that reads the stage. DuckDB returns a "
        "stage's rows in the order it wrote them, so the rows agree here and "
        "the matrix does not see it; no database promises that order."
    ),
)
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
