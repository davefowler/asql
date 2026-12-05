"""Scenarios: one YAML file each in `evals/scenarios/`.

    id: revenue-by-category          # the file is <id>.yml
    tags: [join, group-by]           # the features exercised; reports group by tag
    task: >                          # what the agent is asked, in plain words
      Total revenue per product category ...
    dataset: shop                    # optional; evals/datasets/<name>.yml
    reference:
      sql: SELECT ...                # the expected answer, as DuckDB SQL
      # or  asql: from ...           # ... or as ASQL
    solution: |                      # an ASQL query that is correct: proof the
      from order_items ...           # task can be done, and the fake agent's answer
    compare:                         # optional
      ordered: false                 # true: the row order is part of the answer
      columns: position              # or `name`: match columns by name, any order
      float_tolerance: 1.0e-6
    given: |                         # optional: a query the agent starts from,
      from orders ...                # put in its directory as given.asql
    expect_diagnostics: [ERR-...]    # optional: the code `given` raises, which
                                     # the agent is expected to meet
    requires: ['\bspine\b']          # optional: regular expressions that must all
                                     # match the answer's code (comments and
                                     # strings removed, case ignored) for it to
                                     # count as using the feature; reported as
                                     # `used_feature`, never part of the outcome

A reference in SQL is independent of the ASQL compiler, so a compiler bug
shows up as a wrong result instead of hiding in both sides; prefer it.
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
_KEYS = {
    "id",
    "tags",
    "task",
    "dataset",
    "reference",
    "solution",
    "compare",
    "given",
    "expect_diagnostics",
    "requires",
}
_COMPARE_KEYS = {"ordered", "columns", "float_tolerance"}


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
    solution: str
    reference_sql: str | None = None
    reference_asql: str | None = None
    compare: Compare = field(default_factory=Compare)
    given: str | None = None
    expect_diagnostics: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()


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

    reference = data.get("reference")
    if (
        not isinstance(reference, dict)
        or len(reference) != 1
        or next(iter(reference)) not in ("sql", "asql")
        or not isinstance(next(iter(reference.values())), str)
        or not next(iter(reference.values())).strip()
    ):
        fail("`reference` must hold exactly one of `sql` or `asql`, a query")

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
    if codes and given is None:
        fail("`expect_diagnostics` describes `given`, which is missing")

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

    solution = text("solution")
    assert solution is not None
    task = text("task")
    assert task is not None
    return Scenario(
        id=id_,
        tags=tuple(tags),
        task=task,
        dataset=dataset,
        solution=solution,
        reference_sql=reference.get("sql"),
        reference_asql=reference.get("asql"),
        compare=Compare(ordered, columns, float(tolerance)),
        given=given,
        expect_diagnostics=tuple(codes),
        requires=tuple(requires),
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
    """Every scenario in the directory, by id."""
    return [load_scenario(path) for path in sorted(directory.glob("*.yml"))]


def select(
    scenarios: t.Sequence[Scenario],
    ids: t.Collection[str] = (),
    tags: t.Collection[str] = (),
) -> list[Scenario]:
    """The scenarios named by id, or carrying one of the tags; all with neither."""
    known = {scenario.id for scenario in scenarios}
    missing = sorted(set(ids) - known)
    if missing:
        raise ScenarioError(f"no scenario named {', '.join(missing)}")
    chosen = [
        scenario
        for scenario in scenarios
        if (not ids and not tags)
        or scenario.id in ids
        or any(tag in tags for tag in scenario.tags)
    ]
    if not chosen:
        raise ScenarioError(f"no scenario has the tag {', '.join(sorted(tags))}")
    return chosen
