"""The Markdown reports, computed from `results.json` files alone.

Counts and verbatim text only: nothing here interprets what an agent said.

    python -m evals.report RESULTS_JSON                  # one run's summary again
    python -m evals.report A/results.json B/results.json # the arms compared

One file gives the summary the run wrote. Several give the comparison: each
arm's rates and effort, the paired difference by scenario between every two
arms with a bootstrap interval, the disagreement between repetitions (the
noise floor), the breakdown by category, and any transcript that held a
canary. Files of the same arm are pooled as further repetitions. The tuning
set and the held-out set are never added together: a file or a set of files
that holds both is reported as two reports, one after the other.
"""

from __future__ import annotations

import collections
import itertools
import json
import random
import statistics
import sys
import typing as t
from pathlib import Path

from evals.grader import OUTCOMES

Result = dict[str, t.Any]
Report = dict[str, t.Any]

# The bootstrap is seeded: the same results give the same interval.
BOOTSTRAP_SEED = 20261219
BOOTSTRAP_SAMPLES = 10_000
# The arm the others are measured against, and the one the verdict is about.
BASELINE_ARM = "sql"
VERDICT_ARM = "asql-skill"
_SPLIT_TITLES = {"tuning": "Tuning set", "holdout": "Held-out set"}


def _rate(passed: int, total: int) -> str:
    return f"{passed}/{total} ({100 * passed / total:.0f}%)" if total else "0/0"


def _fence(text: str, language: str = "") -> list[str]:
    # A fence longer than any run of backticks inside the text.
    ticks = "```"
    while ticks in text:
        ticks += "`"
    return [f"{ticks}{language}", text.rstrip("\n"), ticks]


def _quote(text: str) -> list[str]:
    return [f"> {line}".rstrip() for line in text.strip().splitlines()]


def _requires(result: Result) -> bool:
    return result.get("used_feature") is not None


def _used(result: Result) -> bool:
    return result.get("used_feature") is True


def _feature_line(results: list[Result]) -> list[str]:
    checked = [r for r in results if _requires(r)]
    if not checked:
        return []
    used = sum(r["outcome"] == "correct" and _used(r) for r in checked)
    return [
        f"- Correct and used the feature the scenario is about: "
        f"{_rate(used, len(checked))} of the scenarios that require one"
    ]


def _split_of(result: Result) -> str:
    return "holdout" if result.get("holdout") else "tuning"


def by_split(results: t.Sequence[Result]) -> dict[str, list[Result]]:
    """The results of each split present, tuning first."""
    found: dict[str, list[Result]] = {}
    for name in _SPLIT_TITLES:
        part = [r for r in results if _split_of(r) == name]
        if part:
            found[name] = part
    return found


def _command(run: Report) -> str:
    return "sqlcheck" if run.get("language") == "sql" else "asql"


def _disagreeing(results: t.Sequence[Result]) -> tuple[int, int]:
    """How many scenarios were run more than once, and in how many of those
    the repetitions did not all agree on right or wrong."""
    outcomes: dict[str, list[bool]] = collections.defaultdict(list)
    for result in results:
        outcomes[result["id"]].append(result["outcome"] == "correct")
    repeated = [flags for flags in outcomes.values() if len(flags) > 1]
    return len(repeated), sum(len(set(flags)) > 1 for flags in repeated)


def _rate_by_rep(results: t.Sequence[Result]) -> list[float]:
    by_rep: dict[t.Any, list[bool]] = collections.defaultdict(list)
    for result in results:
        by_rep[result.get("rep", 1)].append(result["outcome"] == "correct")
    return [100 * sum(flags) / len(flags) for _, flags in sorted(by_rep.items())]


def _canary_lines(results: t.Sequence[Result]) -> list[str]:
    seen = [r for r in results if r.get("canaries_seen")]
    if not seen:
        return []
    lines = [
        "## Canaries seen",
        "",
        "A transcript, an answer or an exit answer below holds the canary "
        "string of a scenario file: the agent read that file, or text made "
        "from it. Do not count these results until it is known how.",
        "",
    ]
    for result in seen:
        lines.append(
            f"- {result['id']} (rep {result.get('rep', 1)}): the canary of "
            f"{', '.join(result['canaries_seen'])}; transcript `{result['transcript']}`"
        )
    return [*lines, ""]


def summarize(report: Report) -> str:
    """The summary of one run. A run that holds both splits gives two
    summaries, one after the other: their numbers are never added."""
    results = t.cast("list[Result]", report["results"])
    parts = by_split(results)
    if len(parts) < 2:
        return _summarize(report, results, next(iter(parts), None))
    return "\n".join(_summarize(report, part, name) for name, part in parts.items())


def _summarize(report: Report, results: list[Result], split: str | None) -> str:
    run = report["run"]
    passed = [r for r in results if r["outcome"] == "correct"]
    tool = _command(run)
    title = f"# ASQL agent eval {run['id']}"
    if split:
        title += f": {_SPLIT_TITLES[split].lower()}"
    lines = [title, ""]
    described = run["agent"] + (f", model {run['model']}" if run.get("model") else "")
    models = sorted({r["usage"]["model"] for r in results if "model" in r["usage"]})
    if models and not run.get("model"):
        described += f", model {', '.join(models)} (the agent's default)"
    lines += [f"- Agent: {described}"]
    if run.get("arm"):
        lines.append(f"- Arm: {run['arm']}")
    reps = int(run.get("reps") or 1)
    scenarios = len({r["id"] for r in results})
    lines += [
        f"- Scenarios: {scenarios}"
        + (f", each run {reps} times ({len(results)} sessions)" if reps > 1 else ""),
        f"- ASQL: {run['asql_version']}",
        f"- Started: {run['started']}",
        f"- **Correct: {_rate(len(passed), len(results))}**",
        *_feature_line(results),
    ]
    repeated, disagree = _disagreeing(results)
    if repeated:
        rates = ", ".join(f"{rate:.0f}%" for rate in _rate_by_rep(results))
        lines += [
            f"- Correct by repetition: {rates}",
            f"- Scenarios whose repetitions disagree: {disagree}/{repeated}",
        ]
    lines.append("")
    lines += _canary_lines(results)

    lines += ["## Outcomes", "", "| Outcome | Scenarios |", "|---|---|"]
    counts = collections.Counter(r["outcome"] for r in results)
    lines += [f"| {outcome} | {counts[outcome]} |" for outcome in OUTCOMES]
    lines.append("")

    if results:
        calls = [r["tool_calls"] for r in results]
        seconds = [r["wall_seconds"] for r in results]
        # Only a scenario that compiled something can have met nothing: an
        # agent that crashed before its first call is not a clean run.
        compiled = [r for r in results if r["tool_checks"]]
        clean = sum(
            not r["diagnostics_hit"] and not r["uncoded_errors"] for r in compiled
        )
        checks = "`asql compile` or `asql check`" if tool == "asql" else "`sqlcheck`"
        lines += [
            "## Effort",
            "",
            f"- `{tool}` calls per scenario: {sum(calls) / len(calls):.1f} "
            f"on average, {max(calls)} at most",
            f"- Scenarios that compiled a query and met no error or warning: "
            f"{clean}/{len(compiled)}",
            f"- Scenarios that never ran {checks}: {len(results) - len(compiled)}",
            f"- Wall time per scenario: {sum(seconds) / len(seconds):.0f}s "
            f"on average, {max(seconds):.0f}s at most",
        ]
        for key, label in (
            ("output_tokens", "Output tokens"),
            ("turns", "Turns"),
            ("cost_usd", "Cost (USD)"),
        ):
            values = [r["usage"][key] for r in results if key in r.get("usage", {})]
            if values:
                lines.append(
                    f"- {label}: {sum(values):.4g} in total, "
                    f"{sum(values) / len(values):.4g} per scenario"
                )
        lines.append("")

    lines += ["## By category", "", "| Category | Correct |", "|---|---|"]
    by_category: dict[str, list[Result]] = collections.defaultdict(list)
    for result in results:
        by_category[result.get("category") or "-"].append(result)
    for category in sorted(by_category):
        group = by_category[category]
        ok = sum(r["outcome"] == "correct" for r in group)
        lines.append(f"| {category} | {_rate(ok, len(group))} |")
    lines.append("")

    lines += [
        "## By tag",
        "",
        '"Used the feature" counts the correct answers that match the '
        "scenario's `requires` patterns, out of the scenarios that have any: "
        "an answer can be right without the ASQL feature the tag names.",
        "",
        "| Tag | Correct | Correct and used the feature |",
        "|---|---|---|",
    ]
    by_tag: dict[str, list[Result]] = collections.defaultdict(list)
    for result in results:
        for tag in result["tags"]:
            by_tag[tag].append(result)
    for tag in sorted(by_tag):
        group = by_tag[tag]
        ok = sum(r["outcome"] == "correct" for r in group)
        checked = [r for r in group if _requires(r)]
        used = sum(r["outcome"] == "correct" and _used(r) for r in checked)
        feature = _rate(used, len(checked)) if checked else "-"
        lines.append(f"| {tag} | {_rate(ok, len(group))} | {feature} |")
    lines.append("")

    bugs = [r for r in results if r.get("compiler_bug") or r.get("asql_crashes")]
    if bugs:
        lines += [
            "## Compiler bugs",
            "",
            "ASQL raised an internal error instead of a diagnostic. Each is a "
            "bug in the compiler, whatever the query was.",
            "",
        ]
        for result in bugs:
            if result.get("compiler_bug"):
                lines += [f"- {result['id']}, final query:", ""]
                lines += _fence(result["detail"], "text") + [""]
            for crash in result.get("asql_crashes", []):
                lines += [f"- {result['id']}, along the way:", ""]
                lines += _fence(crash, "text") + [""]

    lines += ["## Diagnostics met along the way", ""]
    hits: collections.Counter[str] = collections.Counter()
    where: dict[str, set[str]] = collections.defaultdict(set)
    for result in results:
        for code in result["diagnostics_hit"]:
            hits[code] += 1
            where[code].add(result["id"])
    if hits:
        lines += ["| Code | Times shown | Scenarios |", "|---|---|---|"]
        for code, count in sorted(hits.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"| {code} | {count} | {', '.join(sorted(where[code]))} |")
    else:
        lines.append("None.")
    lines.append("")

    uncoded = [(r["id"], message) for r in results for message in r["uncoded_errors"]]
    if uncoded:
        heading = "Errors without a code:" if tool == "asql" else "Errors shown:"
        lines += [heading, ""]
        lines += [f"- {id_}: `{message}`" for id_, message in uncoded]
        lines.append("")

    expecting = [r for r in results if r["expected_diagnostics"]]
    if expecting:
        lines += [
            "## Scenarios built around a diagnostic",
            "",
            "| Scenario | Expected | Met | Outcome |",
            "|---|---|---|---|",
        ]
        for result in expecting:
            met = ", ".join(result["expected_diagnostics_met"]) or "no"
            lines.append(
                f"| {result['id']} | {', '.join(result['expected_diagnostics'])} "
                f"| {met} | {result['outcome']} |"
            )
        lines.append("")

    lines += ["## Failures", ""]
    failed = [r for r in results if r["outcome"] != "correct"]
    if not failed:
        lines += ["None.", ""]
    for result in failed:
        code = f" `{result['code']}`" if result["code"] else ""
        lines += [f"### {result['id']}: {result['outcome']}{code}", ""]
        if result["detail"]:
            lines += _fence(result["detail"], "text") + [""]
        if result.get("agent_error"):
            lines += [f"Agent: {result['agent_error']}", ""]
        if result["final_query"]:
            lines += ["The agent's final query:", ""]
            lines += _fence(result["final_query"], run.get("language", "asql")) + [""]
        if result.get("declined"):
            lines += ["The agent said the task cannot be answered:", ""]
            lines += _quote(result["declined"]) + [""]
        if result.get("transcript"):
            lines += [
                f"{result['tool_calls']} `{tool}` calls; "
                f"transcript: `{result['transcript']}`",
                "",
            ]

    around = [r for r in results if r["outcome"] == "correct" and _requires(r)]
    around = [r for r in around if not _used(r)]
    if around:
        lines += [
            "## Correct without the feature",
            "",
            "Right rows, but the query does not match the scenario's "
            "`requires` patterns (`used_feature: false`).",
            "",
        ]
        for result in around:
            lines += [f"### {result['id']}", ""]
            lines += _fence(result["final_query"] or "", "asql") + [""]

    answered = [r for r in results if r.get("survey")]
    if answered:
        lines += ["## Exit survey", "", "The questions:", ""]
        lines += _quote(report.get("survey_questions", "")) + [""]
        lines += ["The answers, as written:", ""]
        for result in answered:
            lines += [f"### {result['id']} ({result['outcome']})", ""]
            lines += _quote(result["survey"]) + [""]
    return "\n".join(lines).rstrip() + "\n"


# --- several runs: the arms compared ----------------------------------------


def bootstrap_interval(
    differences: t.Sequence[float],
    samples: int = BOOTSTRAP_SAMPLES,
    seed: int = BOOTSTRAP_SEED,
    level: float = 0.95,
) -> tuple[float, float]:
    """A percentile bootstrap interval for the mean of paired differences.

    The scenarios are resampled with replacement, `samples` times, by a
    generator seeded with `seed`: the same differences give the same interval.
    """
    values = list(differences)
    if not values:
        return (0.0, 0.0)
    generator = random.Random(seed)  # noqa: S311 - a statistic, not a secret
    size = len(values)
    means = sorted(
        sum(generator.choices(values, k=size)) / size for _ in range(samples)
    )
    tail = (1 - level) / 2
    low = means[int(tail * samples)]
    high = means[min(samples - 1, int((1 - tail) * samples))]
    return (low, high)


def _by_scenario(
    results: t.Sequence[Result], value: t.Callable[[Result], float | None]
) -> dict[str, float]:
    """One number per scenario: the mean of `value` over its repetitions."""
    found: dict[str, list[float]] = collections.defaultdict(list)
    for result in results:
        number = value(result)
        if number is not None:
            found[result["id"]].append(number)
    return {id_: statistics.fmean(numbers) for id_, numbers in found.items()}


def _correct(result: Result) -> float:
    return 1.0 if result["outcome"] == "correct" else 0.0


def _usage(key: str) -> t.Callable[[Result], float | None]:
    def read(result: Result) -> float | None:
        number = result.get("usage", {}).get(key)
        return float(number) if isinstance(number, (int, float)) else None

    return read


def _tool_calls(result: Result) -> float:
    return float(result.get("tool_calls", 0))


def _mean(values: t.Iterable[float]) -> str:
    numbers = list(values)
    return f"{statistics.fmean(numbers):.4g}" if numbers else "-"


def _paired(
    left: t.Mapping[str, float], right: t.Mapping[str, float]
) -> list[tuple[str, float]]:
    """(scenario, left minus right) for the scenarios both sides have."""
    return [(id_, left[id_] - right[id_]) for id_ in sorted(left) if id_ in right]


def _signed(number: float, digits: int = 1) -> str:
    return f"{number:+.{digits}f}"


def verdict(differences: t.Sequence[float]) -> str:
    """ "beats", "trails" or "ties": whether the interval for the mean paired
    difference in correctness lies above zero, below it, or holds it."""
    if not differences:
        return "ties"
    low, high = bootstrap_interval(differences)
    if low > 0:
        return "beats"
    if high < 0:
        return "trails"
    return "ties"


def _pool(reports: t.Sequence[Report]) -> dict[str, list[Result]]:
    """The results of every file, by arm; files of one arm are further
    repetitions of it, renumbered so that no two share a repetition."""
    pooled: dict[str, list[Result]] = {}
    for report in reports:
        arm = report["run"].get("arm") or "asql-skill"
        existing = pooled.setdefault(arm, [])
        offset = max((r.get("rep", 1) for r in existing), default=0)
        for result in report["results"]:
            existing.append({**result, "rep": result.get("rep", 1) + offset})
    return pooled


def compare_runs(reports: t.Sequence[Report]) -> str:
    """The comparison of several runs, one section per split present."""
    pooled = _pool(reports)
    models = sorted(
        {
            str(r["usage"]["model"])
            for results in pooled.values()
            for r in results
            if "model" in r.get("usage", {})
        }
        | {
            str(report["run"]["model"])
            for report in reports
            if report["run"].get("model")
        }
    )
    versions = sorted({str(report["run"]["asql_version"]) for report in reports})
    lines = [
        "# ASQL agent eval: arms compared",
        "",
        f"- Runs: {', '.join(str(report['run']['id']) for report in reports)}",
        f"- Models: {', '.join(models) or 'not reported'}",
        f"- ASQL: {', '.join(versions)}",
        "",
        "Every difference below is paired by scenario: a scenario's score in "
        "an arm is the share of its repetitions that were correct, and the "
        "difference between two arms is the mean over scenarios of one score "
        "minus the other, in percentage points. The interval is a 95% "
        f"percentile bootstrap over scenarios ({BOOTSTRAP_SAMPLES} resamples, "
        "fixed seed). An interval that holds 0 is a tie.",
        "",
    ]
    splits: dict[str, dict[str, list[Result]]] = {}
    for arm, results in pooled.items():
        for name, part in by_split(results).items():
            splits.setdefault(name, {})[arm] = part
    for name in _SPLIT_TITLES:
        if name in splits:
            lines += _compare_split(_SPLIT_TITLES[name], splits[name])
    return "\n".join(lines).rstrip() + "\n"


def _compare_split(title: str, arms: dict[str, list[Result]]) -> list[str]:
    names = sorted(arms, key=lambda arm: (arm == BASELINE_ARM, arm))
    scores = {arm: _by_scenario(arms[arm], _correct) for arm in names}
    lines = [f"## {title}", ""]

    if VERDICT_ARM in arms and BASELINE_ARM in arms:
        pairs = _paired(scores[VERDICT_ARM], scores[BASELINE_ARM])
        differences = [difference for _, difference in pairs]
        low, high = bootstrap_interval(differences)
        mean = statistics.fmean(differences) if differences else 0.0
        lines += [
            f"**ASQL {verdict(differences)} SQL**: `{VERDICT_ARM}` minus "
            f"`{BASELINE_ARM}` is {_signed(100 * mean)} points "
            f"(95% interval {_signed(100 * low)} to {_signed(100 * high)}) "
            f"over {len(pairs)} scenarios.",
            "",
        ]

    lines += [
        "### Arms",
        "",
        "| Arm | Scenarios | Repetitions | Correct | Turns | Output tokens "
        "| Checker calls | Cost (USD) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for arm in names:
        results = arms[arm]
        passed = sum(r["outcome"] == "correct" for r in results)
        reps = len({r.get("rep", 1) for r in results})
        costs = [v for v in (_usage("cost_usd")(r) for r in results) if v is not None]
        lines.append(
            f"| {arm} | {len(scores[arm])} | {reps} "
            f"| {_rate(passed, len(results))} "
            f"| {_mean(v for v in (_usage('turns')(r) for r in results) if v is not None)} "
            f"| {_mean(v for v in (_usage('output_tokens')(r) for r in results) if v is not None)} "
            f"| {_mean(_tool_calls(r) for r in results)} "
            f"| {f'{sum(costs):.2f}' if costs else '-'} |"
        )
    lines += [
        "",
        "Turns, output tokens and checker calls are means per session; cost "
        "is the total. A dash means the agent did not report the figure.",
        "",
    ]

    if len(names) > 1:
        lines += [
            "### Paired differences",
            "",
            "First arm minus second. Correct is in percentage points; the "
            "other columns are mean differences per scenario.",
            "",
            "| Pair | Scenarios | Correct | 95% interval | Result | Turns "
            "| Output tokens | Checker calls |",
            "|---|---|---|---|---|---|---|---|",
        ]
        differing: list[str] = []
        for first, second in itertools.combinations(names, 2):
            pairs = _paired(scores[first], scores[second])
            differences = [difference for _, difference in pairs]
            if not differences:
                continue
            low, high = bootstrap_interval(differences)
            cells = []
            for value in (_usage("turns"), _usage("output_tokens"), _tool_calls):
                other = _paired(
                    _by_scenario(arms[first], value), _by_scenario(arms[second], value)
                )
                cells.append(
                    f"{statistics.fmean(d for _, d in other):+.4g}" if other else "-"
                )
            lines.append(
                f"| {first} − {second} | {len(pairs)} "
                f"| {_signed(100 * statistics.fmean(differences))} "
                f"| {_signed(100 * low)} to {_signed(100 * high)} "
                f"| {verdict(differences)} | {' | '.join(cells)} |"
            )
            ahead = [id_ for id_, difference in pairs if difference > 0]
            behind = [id_ for id_, difference in pairs if difference < 0]
            if ahead:
                differing.append(
                    f"- {first} ahead of {second} ({len(ahead)}): {', '.join(ahead)}"
                )
            if behind:
                differing.append(
                    f"- {second} ahead of {first} ({len(behind)}): {', '.join(behind)}"
                )
        lines += ["", "Scenarios on which the two arms of a pair differ:", ""]
        lines += [*(differing or ["None."]), ""]

    lines += [
        "### Noise floor",
        "",
        "The same arm, the same scenarios, run again. A difference between "
        "arms that is no larger than an arm's own spread between repetitions "
        "is not a finding.",
        "",
        "| Arm | Correct by repetition | Spread (points) "
        "| Scenarios whose repetitions disagree |",
        "|---|---|---|---|",
    ]
    for arm in names:
        rates = _rate_by_rep(arms[arm])
        repeated, disagree = _disagreeing(arms[arm])
        if len(rates) < 2:
            lines.append(f"| {arm} | {rates[0]:.0f}% | one repetition: unknown | - |")
            continue
        lines.append(
            f"| {arm} | {', '.join(f'{rate:.0f}%' for rate in rates)} "
            f"| {max(rates) - min(rates):.1f} | {disagree}/{repeated} |"
        )
    lines.append("")

    categories = sorted({r.get("category") or "-" for rs in arms.values() for r in rs})
    lines += [
        "### By category",
        "",
        "Correct sessions out of sessions run.",
        "",
        "| Category | " + " | ".join(names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for category in categories:
        cells = []
        for arm in names:
            group = [r for r in arms[arm] if (r.get("category") or "-") == category]
            ok = sum(r["outcome"] == "correct" for r in group)
            cells.append(_rate(ok, len(group)) if group else "-")
        lines.append(f"| {category} | {' | '.join(cells)} |")
    lines.append("")

    flagged = [
        f"- {arm}: {r['id']} (rep {r.get('rep', 1)}) holds the canary of "
        f"{', '.join(r['canaries_seen'])}"
        for arm in names
        for r in arms[arm]
        if r.get("canaries_seen")
    ]
    lines += ["### Canaries", ""]
    lines += flagged or ["No transcript, answer or exit answer holds a canary."]
    lines.append("")
    return lines


def main(argv: t.Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or any(argument.startswith("-") for argument in arguments):
        print(
            "usage: python -m evals.report RESULTS_JSON [RESULTS_JSON ...]\n"
            "one file: its summary; several: the arms compared",
            file=sys.stderr,
        )
        return 2
    reports = [json.loads(Path(argument).read_text()) for argument in arguments]
    if len(reports) == 1:
        print(summarize(reports[0]), end="")
    else:
        print(compare_runs(reports), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
