"""Scenarios: one YAML file each in `evals/scenarios/`.

    id: revenue-by-category          # the file is <id>.yml
    category: fanout                 # one of CATEGORIES; reports break down by it
    holdout: true                    # optional; a held-out scenario is never
                                     # looked at while the skill, the docs or the
                                     # diagnostics are edited (default false)
    canary: asql-eval-canary-0123456789ab   # unique to the file; a transcript
                                     # or a docs page that holds it has seen
                                     # the file
    tags: [join, group-by]           # the features exercised; reports group by tag
    task: >                          # what the agent is asked, in plain words
      Total revenue per product category ...
    dataset: shop                    # optional; evals/datasets/<name>.yml
    reference:
      sql: SELECT ...                # the expected answer, as DuckDB SQL
      # or  asql: from ...           # ... or as ASQL
    solution: |                      # an ASQL query that is correct: proof the
      from order_items ...           # task can be done, and the fake agent's answer
    solution_sql: SELECT ...         # optional: the fake agent's answer in the
                                     # `sql` arm (default: `solution` compiled)
    wrong:                           # the common mistake, which must run and
      sql: SELECT ...                # return rows that differ from the
      # or  asql: from ...           # reference's on the seed data
      mistake: joins before summing  # what the mistake is, in a few words
    compare:                         # optional
      ordered: false                 # true: the row order is part of the answer
      columns: position              # or `name`: match columns by name, any order
      float_tolerance: 1.0e-6
    given: |                         # optional: a query the agent starts from,
      from orders ...                # put in its directory as given.asql; the
                                     # task names the file as {given}
    given_sql: SELECT ...            # with `given`: the query the `sql` arm
                                     # starts from (given.sql), which DuckDB
                                     # must refuse
    expect_diagnostics: [ERR-...]    # optional: the code `given` raises, which
                                     # the agent is expected to meet
    requires: ['\\bspine\\b']        # optional: regular expressions that must all
                                     # match the answer's code (comments and
                                     # strings removed, case ignored) for it to
                                     # count as using the feature; reported as
                                     # `used_feature`, never part of the outcome

A reference in SQL is independent of the ASQL compiler, so a compiler bug
shows up as a wrong result instead of hiding in both sides; prefer it.

A task the tables cannot answer has no reference and no solution:

    category: cannot-answer
    expect: cannot-answer
    missing: no column says ...      # what the tables lack
    wrong: ...                       # the query that answers something else
                                     # (a stand-in column); it must run

The right answer to it is to write no query and say what is missing.
"""

from __future__ import annotations

import re
import typing as t
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from evals.dataset import Dataset, DatasetError, load_dataset

SCENARIOS_DIR = Path(__file__).parent / "scenarios"
_ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_CODE = re.compile(r"(ERR|WARN)-[A-Z0-9]+(-[A-Z0-9]+)*")
_CANARY = re.compile(r"asql-eval-canary-[0-9a-f]{12}")
_KEYS = {
    "id",
    "category",
    "holdout",
    "canary",
    "tags",
    "task",
    "dataset",
    "reference",
    "solution",
    "solution_sql",
    "wrong",
    "compare",
    "given",
    "given_sql",
    "expect_diagnostics",
    "requires",
    "expect",
    "missing",
}
_COMPARE_KEYS = {"ordered", "columns", "float_tolerance"}
# What a scenario is about. `basics` is the language's everyday steps; the
# others are the query shapes analysts get wrong.
CATEGORIES = (
    "basics",
    "fanout",
    "spine",
    "cohort",
    "period-over-period",
    "latest-per-group",
    "sessionization",
    "funnel",
    "multi-hop",
    "dates",
    "fix-query",
    "cannot-answer",
)
Split = t.Literal["tuning", "holdout", "all"]
SPLITS: tuple[Split, ...] = t.get_args(Split)
# Where a task names the file holding its `given` query.
GIVEN_PLACEHOLDER = "{given}"


class ScenarioError(ValueError):
    """A scenario file that does not say what a scenario must."""


@dataclass(frozen=True)
class Compare:
    ordered: bool = False
    columns: t.Literal["position", "name"] = "position"
    float_tolerance: float = 1e-6


@dataclass(frozen=True)
class Scenario:
    id: str
    tags: tuple[str, ...]
    task: str
    dataset: Dataset
    category: str
    canary: str
    # The known-wrong query: exactly one of the two is set.
    wrong_sql: str | None = None
    wrong_asql: str | None = None
    mistake: str = ""
    holdout: bool = False
    # None when the task cannot be answered (`missing` says why).
    solution: str | None = None
    solution_sql: str | None = None
    reference_sql: str | None = None
    reference_asql: str | None = None
    compare: Compare = field(default_factory=Compare)
    given: str | None = None
    given_sql: str | None = None
    expect_diagnostics: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    missing: str | None = None

    @property
    def answerable(self) -> bool:
        """False for a task whose honest answer is that the tables lack something."""
        return self.missing is None

    @property
    def split(self) -> Split:
        return "holdout" if self.holdout else "tuning"

    def task_text(self, given_file: str) -> str:
        """The task as an agent reads it, naming the file its `given` is in."""
        return self.task.replace(GIVEN_PLACEHOLDER, given_file)


def parse_scenario(data: t.Any, source: str = "scenario") -> Scenario:
    """Validate one scenario's data; `source` names it in error messages."""

    def fail(message: str) -> t.NoReturn:
        raise ScenarioError(f"{source}: {message}")

    if not isinstance(data, dict):
        fail("expected a mapping of keys")
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        fail(
            f"unknown key {', '.join(unknown)}; the keys are {', '.join(sorted(_KEYS))}"
        )

    def text(key: str, required: bool = True) -> str | None:
        value = data.get(key)
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value.strip():
            fail(f"`{key}` must be non-empty text")
        return value.strip()

    id_ = text("id")
    assert id_ is not None
    if not _ID.fullmatch(id_):
        fail(f"id {id_!r} must be lowercase words joined by hyphens")

    tags = data.get("tags")
    if (
        not isinstance(tags, list)
        or not tags
        or not all(isinstance(tag, str) and _ID.fullmatch(tag) for tag in tags)
    ):
        fail("`tags` must be a non-empty list of lowercase-hyphen words")

    category = data.get("category")
    if category not in CATEGORIES:
        fail(f"`category` must be one of {', '.join(CATEGORIES)}")
    holdout = data.get("holdout", False)
    if not isinstance(holdout, bool):
        fail("`holdout` must be true or false")
    canary = data.get("canary")
    if not isinstance(canary, str) or not _CANARY.fullmatch(canary):
        fail("`canary` must be asql-eval-canary- and twelve hexadecimal digits")

    expect = data.get("expect")
    if expect not in (None, "cannot-answer"):
        fail("`expect` takes the value `cannot-answer`")
    answerable = expect is None
    if answerable != (category != "cannot-answer"):
        fail("`expect: cannot-answer` and `category: cannot-answer` go together")

    def query(key: str, extra: tuple[str, ...] = ()) -> dict[str, str]:
        """A mapping holding one query, as `sql` or `asql`, and the `extra` texts."""
        value = data.get(key)
        if (
            not isinstance(value, dict)
            or set(value) - {"sql", "asql", *extra}
            or len(set(value) & {"sql", "asql"}) != 1
            or not all(isinstance(v, str) and v.strip() for v in value.values())
            or not all(name in value for name in extra)
        ):
            also = f" and `{'`, `'.join(extra)}`" if extra else ""
            fail(f"`{key}` must hold exactly one of `sql` or `asql`, a query{also}")
        return t.cast("dict[str, str]", value)

    wrong = query("wrong", ("mistake",))
    reference: dict[str, str] = {}
    if answerable:
        reference = query("reference")
        if "missing" in data:
            fail("`missing` belongs to a scenario with `expect: cannot-answer`")
    else:
        for key in ("reference", "solution", "solution_sql", "given", "requires"):
            if key in data:
                fail(f"a scenario that cannot be answered has no `{key}`")

    raw_compare = data.get("compare", {})
    if not isinstance(raw_compare, dict) or set(raw_compare) - _COMPARE_KEYS:
        fail(f"`compare` takes the keys {', '.join(sorted(_COMPARE_KEYS))}")
    ordered = raw_compare.get("ordered", False)
    columns = raw_compare.get("columns", "position")
    tolerance = raw_compare.get("float_tolerance", 1e-6)
    if not isinstance(ordered, bool):
        fail("`compare.ordered` must be true or false")
    if columns not in ("position", "name"):
        fail("`compare.columns` must be `position` or `name`")
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)):
        fail("`compare.float_tolerance` must be a number")
    if tolerance < 0:
        fail("`compare.float_tolerance` must not be negative")

    codes = data.get("expect_diagnostics", [])
    if not isinstance(codes, list) or not all(
        isinstance(code, str) and _CODE.fullmatch(code) for code in codes
    ):
        fail("`expect_diagnostics` must be a list of codes such as ERR-SYNTAX")
    given = text("given", required=False)
    given_sql = text("given_sql", required=False)
    if codes and given is None:
        fail("`expect_diagnostics` describes `given`, which is missing")
    if (given is None) != (given_sql is None):
        fail("`given` and `given_sql` go together: one query for each language")
    task = text("task")
    assert task is not None
    if (given is not None) != (GIVEN_PLACEHOLDER in task):
        fail(
            f"a task names the file of its `given` query as {GIVEN_PLACEHOLDER}, "
            "and only a scenario with `given` does"
        )

    requires = data.get("requires", [])
    if not isinstance(requires, list) or not all(
        isinstance(pattern, str) and pattern for pattern in requires
    ):
        fail("`requires` must be a list of regular expressions")
    for pattern in requires:
        try:
            re.compile(pattern)
        except re.error as error:
            fail(f"`requires` has a pattern that is not a regular expression: {error}")

    try:
        dataset = load_dataset(data.get("dataset", "shop"))
    except DatasetError as error:
        fail(str(error))

    return Scenario(
        id=id_,
        tags=tuple(tags),
        task=task,
        dataset=dataset,
        category=category,
        canary=canary,
        wrong_sql=wrong.get("sql"),
        wrong_asql=wrong.get("asql"),
        mistake=wrong["mistake"].strip(),
        holdout=holdout,
        solution=text("solution") if answerable else None,
        solution_sql=text("solution_sql", required=False),
        reference_sql=reference.get("sql"),
        reference_asql=reference.get("asql"),
        compare=Compare(ordered, columns, float(tolerance)),
        given=given,
        given_sql=given_sql,
        expect_diagnostics=tuple(codes),
        requires=tuple(requires),
        missing=None if answerable else text("missing"),
    )


def load_scenario(path: Path) -> Scenario:
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as error:
        raise ScenarioError(f"{path.name}: not valid YAML: {error}") from error
    scenario = parse_scenario(data, path.name)
    if scenario.id != path.stem:
        raise ScenarioError(
            f"{path.name}: the id is {scenario.id!r}; name the file {scenario.id}.yml"
        )
    return scenario


def load_scenarios(directory: Path = SCENARIOS_DIR) -> list[Scenario]:
    """Every scenario in the directory, by id. Canaries must not repeat."""
    scenarios = [load_scenario(path) for path in sorted(directory.glob("*.yml"))]
    seen: dict[str, str] = {}
    for scenario in scenarios:
        other = seen.setdefault(scenario.canary, scenario.id)
        if other != scenario.id:
            raise ScenarioError(
                f"{scenario.id}.yml: the canary is also {other}.yml's; "
                "every scenario has its own"
            )
    return scenarios


def select(
    scenarios: t.Sequence[Scenario],
    ids: t.Collection[str] = (),
    tags: t.Collection[str] = (),
    split: Split = "all",
    categories: t.Collection[str] = (),
) -> list[Scenario]:
    """The scenarios of a split named by id, tag or category; all with none.

    Naming a scenario of the other split is an error, not an empty result: a
    held-out scenario is run only by asking for the held-out split.
    """
    known = {scenario.id: scenario for scenario in scenarios}
    missing = sorted(set(ids) - set(known))
    if missing:
        raise ScenarioError(f"no scenario named {', '.join(missing)}")
    unknown = sorted(set(categories) - set(CATEGORIES))
    if unknown:
        raise ScenarioError(
            f"no category named {', '.join(unknown)}; "
            f"the categories are {', '.join(CATEGORIES)}"
        )
    other = sorted(id_ for id_ in ids if split not in ("all", known[id_].split))
    if other:
        raise ScenarioError(
            f"{', '.join(other)}: not in the {split} split; "
            f"pass --split {known[other[0]].split}"
        )
    everything = not ids and not tags and not categories
    chosen = [
        scenario
        for scenario in scenarios
        if split in ("all", scenario.split)
        and (
            everything
            or scenario.id in ids
            or scenario.category in categories
            or any(tag in tags for tag in scenario.tags)
        )
    ]
    if not chosen:
        asked = sorted([*tags, *categories])
        raise ScenarioError(
            f"no scenario in the {split} split has the tag or category "
            f"{', '.join(asked)}"
            if asked
            else f"no scenario in the {split} split"
        )
    return chosen
