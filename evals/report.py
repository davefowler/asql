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
import math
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
# No verdict is given over fewer paired scenarios than this, or when an arm
# lost more than this share of its sessions to agent or harness errors.
MIN_PAIRED = 20
MAX_LOST_SHARE = 0.02
# The category reported apart: each language starts from its own broken query.
APART = "fix-query"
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


def sign_test(wins: int, losses: int) -> float:
    """The exact two-sided sign test: the chance of a split at least this
    uneven between `wins` and `losses` scenarios if either were as likely.
    Scenarios on which the two arms are level say nothing and are left out."""
    total = wins + losses
    if total == 0:
        return 1.0
    tail = sum(math.comb(total, k) for k in range(min(wins, losses) + 1))
    return min(1.0, 2 * tail / 2**total)


def lost(result: Result) -> bool:
    """Whether the session says nothing about the answer: the agent failed
    (a timeout, a refused call, a crash of the agent) or the harness did."""
    return bool(result.get("agent_error")) or result["outcome"] == "grader_error"


def _scored(results: t.Sequence[Result]) -> list[Result]:
    return [result for result in results if not lost(result)]


def _result_word(differences: t.Sequence[float]) -> str:
    found = verdict(differences)
    return "no difference detected" if found == "ties" else found


class ReportError(ValueError):
    """The files given cannot be compared."""


def _reported_models(report: Report) -> set[str]:
    """The models the sessions reported; the one asked for when none did."""
    models = {
        str(result["usage"]["model"])
        for result in report["results"]
        if "model" in result.get("usage", {})
    }
    if not models and report["run"].get("model"):
        models = {str(report["run"]["model"])}
    return models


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


def _not_comparable(reports: t.Sequence[Report]) -> list[str]:
    """Why the arms of these files were not run alike; empty when they were."""
    problems: list[str] = []
    by_arm: dict[str, set[str]] = collections.defaultdict(set)
    versions: dict[str, set[str]] = collections.defaultdict(set)
    for report in reports:
        arm = report["run"].get("arm") or "asql-skill"
        by_arm[arm] |= _reported_models(report)
        versions[arm].add(str(report["run"].get("asql_version")))
    if len({frozenset(models) for models in by_arm.values()}) > 1:
        shown = "; ".join(
            f"{arm}: {', '.join(sorted(models)) or 'not reported'}"
            for arm, models in sorted(by_arm.items())
        )
        problems.append(f"the arms did not run on the same model ({shown})")
    if len({frozenset(found) for found in versions.values()}) > 1:
        shown = "; ".join(
            f"{arm}: {', '.join(sorted(found))}"
            for arm, found in sorted(versions.items())
        )
        problems.append(f"the arms did not run on the same ASQL version ({shown})")
    return problems


def compare_runs(reports: t.Sequence[Report]) -> str:
    """The comparison of several runs, one section per split present."""
    for index, report in enumerate(reports):
        if any(report == other for other in reports[:index]):
            raise ReportError(
                f"the run {report['run'].get('id')!r} was given twice: its "
                "sessions would count as further repetitions of themselves"
            )
    pooled = _pool(reports)
    problems = _not_comparable(reports)
    models = sorted(set().union(*(_reported_models(report) for report in reports)))
    versions = sorted({str(report["run"]["asql_version"]) for report in reports})
    lines = [
        "# ASQL agent eval: arms compared",
        "",
        f"- Runs: {', '.join(str(report['run']['id']) for report in reports)}",
        f"- Models: {', '.join(models) or 'not reported'}",
        f"- ASQL: {', '.join(versions)}",
        "",
    ]
    for problem in problems:
        lines += [f"**WARNING: {problem}.** No verdict is given.", ""]
    lines += [
        "Every difference below is paired by scenario: a scenario's score in "
        "an arm is the share of its repetitions that were correct, and the "
        "difference between two arms is the mean over scenarios of one score "
        "minus the other, in percentage points. The interval is a 95% "
        f"percentile bootstrap ({BOOTSTRAP_SAMPLES} resamples, fixed seed) "
        "that resamples scenarios, not repetitions: it says how the "
        "difference would move with another draw of scenarios like these, "
        "and nothing about another draw of repetitions (the noise floor is "
        'for that). An interval that holds 0 is "no difference detected", '
        'which is not the same as "the arms are equal". Sessions lost to an '
        "agent or harness error are not wrong answers and are left out of "
        "every score.",
        "",
    ]
    splits: dict[str, dict[str, list[Result]]] = {}
    for arm, results in pooled.items():
        for name, part in by_split(results).items():
            splits.setdefault(name, {})[arm] = part
    for name in _SPLIT_TITLES:
        if name in splits:
            lines += _compare_split(_SPLIT_TITLES[name], splits[name], problems)
    return "\n".join(lines).rstrip() + "\n"


def _statement(
    first: dict[str, float], second: dict[str, float], subject: str = "ASQL"
) -> str:
    """One sentence: the paired difference, its interval, wins and losses."""
    pairs = _paired(first, second)
    differences = [difference for _, difference in pairs]
    low, high = bootstrap_interval(differences)
    mean = statistics.fmean(differences) if differences else 0.0
    wins = sum(difference > 0 for difference in differences)
    losses = sum(difference < 0 for difference in differences)
    found = verdict(differences)
    said = (
        f"{subject} ties SQL (no difference detected)"
        if found == "ties"
        else f"{subject} {found} SQL"
    )
    return (
        f"**{said}**: `{VERDICT_ARM}` minus `{BASELINE_ARM}` is "
        f"{_signed(100 * mean)} points (95% interval {_signed(100 * low)} to "
        f"{_signed(100 * high)}) over {len(pairs)} scenarios; ahead on {wins}, "
        f"behind on {losses}, level on {len(pairs) - wins - losses} "
        f"(exact sign test p = {sign_test(wins, losses):.2f})."
    )


def _headline(arms: dict[str, list[Result]], problems: t.Sequence[str]) -> list[str]:
    """The verdict about ASQL and SQL, or why none is given."""
    if VERDICT_ARM not in arms or BASELINE_ARM not in arms:
        return []
    pair = {arm: arms[arm] for arm in (VERDICT_ARM, BASELINE_ARM)}
    scores = {arm: _by_scenario(_scored(rs), _correct) for arm, rs in pair.items()}
    reasons = list(problems)
    for arm, other in ((VERDICT_ARM, BASELINE_ARM), (BASELINE_ARM, VERDICT_ARM)):
        missing = sorted(set(scores[other]) - set(scores[arm]))
        if missing:
            reasons.append(
                f"`{arm}` has no scored session for {len(missing)} "
                f"scenarios that `{other}` has ({', '.join(missing)})"
            )
    for arm, results in pair.items():
        gone = sum(lost(result) for result in results)
        if gone > MAX_LOST_SHARE * len(results):
            reasons.append(
                f"`{arm}` lost {gone} of {len(results)} sessions to agent or "
                f"harness errors, more than {MAX_LOST_SHARE:.0%}"
            )
    paired = len(_paired(scores[VERDICT_ARM], scores[BASELINE_ARM]))
    if paired < MIN_PAIRED:
        reasons.append(
            f"{paired} paired scenarios are too few (fewer than {MIN_PAIRED})"
        )
    lines: list[str] = []
    reps = {arm: len({r.get("rep", 1) for r in rs}) for arm, rs in pair.items()}
    if len(set(reps.values())) > 1:
        lines += [
            "**WARNING: the arms were not repeated the same number of times** "
            f"({', '.join(f'{arm}: {n}' for arm, n in reps.items())}); a "
            "scenario's score is coarser in the arm with fewer.",
            "",
        ]
    if reasons:
        lines += ["**No verdict about ASQL and SQL**, because:", ""]
        lines += [f"- {reason}" for reason in reasons]
        return [*lines, ""]

    lines += [_statement(scores[VERDICT_ARM], scores[BASELINE_ARM]), ""]
    if any(lost(result) for results in pair.values() for result in results):
        wrong = {arm: _by_scenario(rs, _correct) for arm, rs in pair.items()}
        lines += [
            "Counting every lost session as a wrong answer: "
            + _statement(wrong[VERDICT_ARM], wrong[BASELINE_ARM]),
            "",
        ]
    else:
        lines += ["No session was lost to an agent or harness error.", ""]
    special = {
        r["id"] for rs in pair.values() for r in rs if r.get("category") == APART
    }
    if special:
        without = {
            arm: {id_: score for id_, score in found.items() if id_ not in special}
            for arm, found in scores.items()
        }
        lines += [
            f"Without the `{APART}` category, where the two languages do not "
            "start from the same broken query: "
            + _statement(without[VERDICT_ARM], without[BASELINE_ARM]),
            "",
        ]
    return lines


def _compare_split(
    title: str, arms: dict[str, list[Result]], problems: t.Sequence[str] = ()
) -> list[str]:
    names = sorted(arms, key=lambda arm: (arm == BASELINE_ARM, arm))
    scored = {arm: _scored(arms[arm]) for arm in names}
    scores = {arm: _by_scenario(scored[arm], _correct) for arm in names}
    lines = [f"## {title}", "", *_headline(arms, problems)]

    lines += [
        "### Arms",
        "",
        "| Arm | Scenarios | Repetitions | Lost | Correct | Turns | Output tokens "
        "| Checker calls | Cost (USD) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for arm in names:
        results = scored[arm]
        passed = sum(r["outcome"] == "correct" for r in results)
        reps = len({r.get("rep", 1) for r in arms[arm]})
        costs = [v for v in (_usage("cost_usd")(r) for r in arms[arm]) if v is not None]
        turns = [v for v in (_usage("turns")(r) for r in results) if v is not None]
        tokens = [
            v for v in (_usage("output_tokens")(r) for r in results) if v is not None
        ]
        lines.append(
            f"| {arm} | {len({r['id'] for r in arms[arm]})} | {reps} "
            f"| {len(arms[arm]) - len(results)} "
            f"| {_rate(passed, len(results))} "
            f"| {_mean(turns)} | {_mean(tokens)} "
            f"| {_mean(_tool_calls(r) for r in results)} "
            f"| {f'{sum(costs):.2f}' if costs else '-'} |"
        )
    lines += [
        "",
        "Lost is the number of sessions that ended in an agent or harness "
        "error; they are in no other column but cost. Turns, output tokens "
        "and checker calls are means per session; cost is the total. A dash "
        "means the agent did not report the figure.",
        "",
    ]

    if len(names) > 1:
        lines += [
            "### Paired differences",
            "",
            "First arm minus second. Correct is in percentage points; ahead, "
            "behind and level count scenarios, and p is the exact two-sided "
            "sign test on ahead against behind. The last three columns are "
            "mean differences per scenario.",
            "",
            "| Pair | Scenarios | Correct | 95% interval | Result "
            "| Ahead / behind / level | p | Turns | Output tokens | Checker calls |",
            "|---|---|---|---|---|---|---|---|---|---|",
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
                    _by_scenario(scored[first], value),
                    _by_scenario(scored[second], value),
                )
                cells.append(
                    f"{statistics.fmean(d for _, d in other):+.4g}" if other else "-"
                )
            ahead = [id_ for id_, difference in pairs if difference > 0]
            behind = [id_ for id_, difference in pairs if difference < 0]
            lines.append(
                f"| {first} − {second} | {len(pairs)} "
                f"| {_signed(100 * statistics.fmean(differences))} "
                f"| {_signed(100 * low)} to {_signed(100 * high)} "
                f"| {_result_word(differences)} "
                f"| {len(ahead)} / {len(behind)} / "
                f"{len(pairs) - len(ahead) - len(behind)} "
                f"| {sign_test(len(ahead), len(behind)):.2f} "
                f"| {' | '.join(cells)} |"
            )
            if ahead:
                differing.append(
                    f"- {first} ahead of {second} ({len(ahead)}): {', '.join(ahead)}"
                )
            if behind:
                differing.append(
                    f"- {second} ahead of {first} ({len(behind)}): {', '.join(behind)}"
                )
            unpaired = sorted(set(scores[first]) ^ set(scores[second]))
            if unpaired:
                differing.append(
                    f"- in only one of {first} and {second}, and so not "
                    f"compared ({len(unpaired)}): {', '.join(unpaired)}"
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
        rates = _rate_by_rep(scored[arm])
        repeated, disagree = _disagreeing(scored[arm])
        if not rates:
            lines.append(f"| {arm} | - | no scored session | - |")
        elif len(rates) < 2:
            lines.append(f"| {arm} | {rates[0]:.0f}% | one repetition: unknown | - |")
        else:
            lines.append(
                f"| {arm} | {', '.join(f'{rate:.0f}%' for rate in rates)} "
                f"| {max(rates) - min(rates):.1f} | {disagree}/{repeated} |"
            )
    lines.append("")

    categories = sorted({r.get("category") or "-" for rs in arms.values() for r in rs})
    lines += [
        "### By category",
        "",
        "Correct sessions out of sessions scored.",
        "",
        "| Category | " + " | ".join(names) + " |",
        "|---|" + "---|" * len(names),
    ]
    for category in categories:
        cells = []
        for arm in names:
            group = [r for r in scored[arm] if (r.get("category") or "-") == category]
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
    paths = [Path(argument).resolve() for argument in arguments]
    twice = sorted({str(path) for path in paths if paths.count(path) > 1})
    if twice:
        print(f"given twice: {', '.join(twice)}", file=sys.stderr)
        return 2
    reports = [json.loads(path.read_text()) for path in paths]
    if len(reports) == 1:
        print(summarize(reports[0]), end="")
        return 0
    try:
        print(compare_runs(reports), end="")
    except ReportError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
