"""The Markdown summary of a run, computed from `results.json` alone.

Counts and verbatim text only: nothing here interprets what an agent said.

    python -m evals.report evals/results/<run>/results.json   # print it again
"""

from __future__ import annotations

import collections
import json
import sys
import typing as t
from pathlib import Path

from evals.grader import OUTCOMES

Result = dict[str, t.Any]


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


def summarize(report: dict[str, t.Any]) -> str:
    run, results = report["run"], t.cast("list[Result]", report["results"])
    passed = [r for r in results if r["outcome"] == "correct"]
    lines = [f"# ASQL agent eval {run['id']}", ""]
    described = run["agent"] + (f", model {run['model']}" if run.get("model") else "")
    models = sorted({r["usage"]["model"] for r in results if "model" in r["usage"]})
    if models and not run.get("model"):
        described += f", model {', '.join(models)} (the agent's default)"
    lines += [
        f"- Agent: {described}",
        f"- ASQL: {run['asql_version']}",
        f"- Started: {run['started']}",
        f"- **Correct: {_rate(len(passed), len(results))}**",
        *_feature_line(results),
        "",
    ]

    lines += ["## Outcomes", "", "| Outcome | Scenarios |", "|---|---|"]
    counts = collections.Counter(r["outcome"] for r in results)
    lines += [f"| {outcome} | {counts[outcome]} |" for outcome in OUTCOMES]
    lines.append("")

    if results:
        calls = [r["asql_invocations"] for r in results]
        seconds = [r["wall_seconds"] for r in results]
        # Only a scenario that compiled something can have met nothing: an
        # agent that crashed before its first call is not a clean run.
        compiled = [r for r in results if r["asql_compiles"]]
        clean = sum(
            not r["diagnostics_hit"] and not r["uncoded_errors"] for r in compiled
        )
        lines += [
            "## Effort",
            "",
            f"- `asql` calls per scenario: {sum(calls) / len(calls):.1f} "
            f"on average, {max(calls)} at most",
            f"- Scenarios that compiled a query and met no error or warning: "
            f"{clean}/{len(compiled)}",
            f"- Scenarios that never ran `asql compile` or `asql check`: "
            f"{len(results) - len(compiled)}",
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
        lines += ["Errors without a code:", ""]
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
            lines += _fence(result["final_query"], "asql") + [""]
        if result.get("transcript"):
            lines += [
                f"{result['asql_invocations']} `asql` calls; "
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


def main(argv: t.Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print("usage: python -m evals.report RESULTS_JSON", file=sys.stderr)
        return 2
    print(summarize(json.loads(Path(arguments[0]).read_text())), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
