"""Run agent evals: `just evals [args]`.

For each scenario: make an empty directory holding only the ASQL skill stub
(`asql init skills`), the schema file and, if the scenario has one, the query
to start from; put a logged `asql` first on PATH; ask the agent to write
`query.asql`; grade what it wrote; ask the exit questions. Results go to
`evals/results/<timestamp>/` as `results.json` and `summary.md`.

    just evals --dry-run                 no model: canned answers, the whole loop
    just evals --only recent-logins      one scenario with the default agent
    just evals --tag fanout --model sonnet
    just evals --agent-cmd 'my-agent --prompt-file {prompt_file}'
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
import tempfile
import time
import typing as t
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import asql
from asql import skills
from evals import shim
from evals.agents import (
    ANSWER_FILE,
    GIVEN_FILE,
    SCHEMA_FILE,
    Agent,
    AgentRun,
    ClaudeAgent,
    CommandAgent,
    FakeAgent,
)
from evals.grader import Grade, grade
from evals.report import summarize
from evals.scenarios import Scenario, ScenarioError, load_scenarios, select

REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = Path(__file__).parent / "results"
SKILL_DIR = ".claude/skills"

PROMPT = """\
You are in a new, nearly empty project directory. Write one ASQL query that
answers the task below and save it as `{answer}` in this directory.

ASQL is not SQL and you have not seen it before. This project has the ASQL
skill installed at `{skill}/asql/SKILL.md`: read it first and do what it
says. The `asql` command is on PATH and is the only command you can run. There
is no database here: you can compile the query but not run it.

## Task

{task}

## How the answer is judged

`{answer}` is compiled with `asql compile {answer} --to duckdb --schema
{schema}` and run on DuckDB, and the rows it returns are compared with the
expected rows. Return exactly the columns the task names, in that order; what
the columns are called does not matter. The order of the rows does not matter
unless the task says it does.

## Tables

`{schema}` in this directory lists these tables and relationships for the
`--schema` option (it has no types or notes).

{tables}
{given}
When `{answer}` is written and `asql check` accepts it, reply with the single
word: done
"""

GIVEN_NOTE = """
`{given}` in this directory holds the query the task refers to.
"""

# Fixed questions; the answers are stored and reported as written.
SURVEY = """\
The task is over and nothing you say now changes how it is graded. Answer
these three questions about the work you just did, numbered 1 to 3, in a few
sentences each. Be concrete: quote the sentence, the command or the message
you mean. Write "nothing" where nothing applies.

1. What in the skill (SKILL.md, or the pages `asql skill` printed) was unclear,
   missing or wrong for this task?
2. Which error or warning message from `asql` did not help you fix the query,
   and what should it have said?
3. What did you have to guess?
"""


def build_prompt(scenario: Scenario) -> str:
    return PROMPT.format(
        answer=ANSWER_FILE,
        skill=SKILL_DIR,
        schema=SCHEMA_FILE,
        task=scenario.task,
        tables=scenario.dataset.describe(),
        given=GIVEN_NOTE.format(given=GIVEN_FILE) if scenario.given else "",
    )


def prepare_workdir(scenario: Scenario, workdir: Path) -> None:
    """What the agent starts with: the skill stub, the schema, the given query."""
    skills.install_stub(workdir / SKILL_DIR)
    (workdir / SCHEMA_FILE).write_text(scenario.dataset.schema_yaml())
    if scenario.given:
        (workdir / GIVEN_FILE).write_text(scenario.given + "\n")


def run_scenario(
    scenario: Scenario,
    agent: Agent,
    out_dir: Path,
    survey: bool = True,
    keep_workdir: bool = False,
) -> dict[str, t.Any]:
    """Run one scenario and return its result record.

    Files for the scenario (transcript, final query, the `asql` log, survey)
    are written to `out_dir/<id>/`; paths in the record are relative to
    `out_dir`.
    """
    out_dir = out_dir.resolve()
    files = out_dir / scenario.id
    files.mkdir(parents=True)
    log = files / "asql-log.jsonl"
    # Outside the agent's directory, so it cannot read its own log or wrapper.
    scratch = Path(tempfile.mkdtemp(prefix="project-")).resolve()
    workdir = scratch / "project"
    workdir.mkdir()
    try:
        prepare_workdir(scenario, workdir)
        shim.install(scratch / "bin", REPO_ROOT)
        env = {
            **os.environ,
            "PATH": f"{scratch / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
            shim.LOG_VARIABLE: str(log),
        }
        prompt = build_prompt(scenario)
        started = time.monotonic()
        try:
            solved = agent.solve(scenario, workdir, prompt, env)
        except Exception as error:  # noqa: BLE001 - one agent crash is one result
            solved = AgentRun(error=f"{type(error).__name__}: {error}")
        seconds = time.monotonic() - started

        # Whatever the answer does to the reader, the compiler or the
        # grader, it is one result and the run goes on.
        candidate: str | None = None
        try:
            answer = workdir / ANSWER_FILE
            if answer.is_file():
                candidate = answer.read_text(errors="replace")
            graded = grade(scenario, candidate)
        except Exception as error:  # noqa: BLE001
            graded = Grade("grader_error", detail=f"{type(error).__name__}: {error}")

        answers = ""
        if survey:
            # The survey must not add to the count of the agent's own calls.
            quiet = {k: v for k, v in env.items() if k != shim.LOG_VARIABLE}
            try:
                answers = agent.survey(scenario, workdir, SURVEY, quiet, solved)
            except Exception as error:  # noqa: BLE001
                answers = f"(no answer: {type(error).__name__}: {error})"

        transcript = files / f"transcript.{solved.format}"
        transcript.write_text(solved.output)
        if candidate is not None:
            (files / ANSWER_FILE).write_text(candidate)
        if answers:
            (files / "survey.txt").write_text(answers + "\n")
        if keep_workdir:
            shutil.copytree(workdir, files / "workdir")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    calls = shim.read_log(log)
    hit = [code for call in calls for code in call["codes"]]
    return {
        **_blank(scenario),
        "outcome": graded.outcome,
        "code": graded.code,
        "detail": graded.detail,
        "compiler_bug": graded.compiler_bug,
        "used_feature": graded.used_feature,
        "final_warnings": list(graded.warnings),
        "final_query": candidate,
        "asql_invocations": len(calls),
        "asql_compiles": sum(call["command"] in ("compile", "check") for call in calls),
        "asql_commands": [" ".join(["asql", *call["argv"]]) for call in calls],
        "diagnostics_hit": hit,
        "uncoded_errors": [
            call["uncoded_error"] for call in calls if call["uncoded_error"]
        ],
        "asql_crashes": [call["crash"] for call in calls if call.get("crash")],
        "expected_diagnostics_met": [
            code for code in scenario.expect_diagnostics if code in hit
        ],
        "wall_seconds": round(seconds, 1),
        "agent_error": solved.error,
        "usage": solved.usage,
        "transcript": str(transcript.relative_to(out_dir)),
        "survey": answers,
    }


def _blank(scenario: Scenario) -> dict[str, t.Any]:
    """A result record with nothing in it: every key the report reads."""
    return {
        "id": scenario.id,
        "tags": list(scenario.tags),
        "outcome": "grader_error",
        "code": None,
        "detail": "",
        "compiler_bug": False,
        "used_feature": None,
        "final_warnings": [],
        "final_query": None,
        "asql_invocations": 0,
        "asql_compiles": 0,
        "asql_commands": [],
        "diagnostics_hit": [],
        "uncoded_errors": [],
        "asql_crashes": [],
        "expected_diagnostics": list(scenario.expect_diagnostics),
        "expected_diagnostics_met": [],
        "wall_seconds": 0.0,
        "agent_error": None,
        "usage": {},
        "transcript": None,
        "survey": "",
    }


def run(
    scenarios: t.Sequence[Scenario],
    agent: Agent,
    out_dir: Path,
    *,
    model: str | None = None,
    survey: bool = True,
    jobs: int = 1,
    keep_workdirs: bool = False,
    progress: t.Callable[[dict[str, t.Any]], None] | None = None,
) -> dict[str, t.Any]:
    """Run the scenarios, write `results.json` and `summary.md`, return the report."""
    # Absolute: the agent's `asql` runs in another directory and logs here.
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=False)
    started = datetime.datetime.now(datetime.UTC)

    def one(scenario: Scenario) -> dict[str, t.Any]:
        try:
            result = run_scenario(scenario, agent, out_dir, survey, keep_workdirs)
        except Exception as error:  # noqa: BLE001 - the other results still count
            result = {
                **_blank(scenario),
                "detail": f"the harness failed: {type(error).__name__}: {error}",
            }
        if progress:
            progress(result)
        return result

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        results = list(pool.map(one, scenarios))
    report = {
        "run": {
            "id": out_dir.name,
            "started": started.isoformat(timespec="seconds"),
            "agent": agent.name,
            "model": model,
            "asql_version": asql.__version__,
            "scenarios": len(results),
        },
        "survey_questions": SURVEY,
        "results": results,
    }
    (out_dir / "results.json").write_text(json.dumps(report, indent=2) + "\n")
    (out_dir / "summary.md").write_text(summarize(report))
    return report


def _arguments(argv: t.Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="just evals",
        description="Measure how well an agent writes ASQL from the skill, "
        "the CLI and the error messages alone.",
    )
    parser.add_argument(
        "--only", action="append", default=[], metavar="ID", help="a scenario id"
    )
    parser.add_argument(
        "--tag", action="append", default=[], metavar="TAG", help="scenarios with a tag"
    )
    parser.add_argument("--list", action="store_true", help="list the scenarios")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="no model: a fake agent writes canned answers (each scenario's "
        "solution, or the files in --answers)",
    )
    parser.add_argument(
        "--answers",
        type=Path,
        metavar="DIR",
        help="with --dry-run: a directory of <id>.asql files to answer with",
    )
    parser.add_argument(
        "--agent-cmd",
        metavar="COMMAND",
        help="the agent to run instead of `claude -p`; {prompt_file} is replaced "
        "by a file holding the prompt, {workdir} by the agent's directory",
    )
    parser.add_argument("--model", help="passed to `claude --model`")
    parser.add_argument(
        "--timeout", type=float, default=600, help="seconds per agent call (600)"
    )
    parser.add_argument(
        "--jobs", type=int, default=1, help="scenarios to run at the same time (1)"
    )
    parser.add_argument("--no-survey", action="store_true", help="skip the exit survey")
    parser.add_argument(
        "--keep-workdirs",
        action="store_true",
        help="copy each agent's directory into the results",
    )
    parser.add_argument(
        "--out",
        type=Path,
        metavar="DIR",
        help="where to write results (default: evals/results/<timestamp>)",
    )
    args = parser.parse_args(argv)
    if args.answers and not args.dry_run:
        parser.error("--answers needs --dry-run")
    if args.dry_run and args.agent_cmd:
        parser.error("--dry-run and --agent-cmd are two different agents")
    return args


def main(argv: t.Sequence[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        scenarios = select(load_scenarios(), args.only, args.tag)
    except ScenarioError as error:
        print(error, file=sys.stderr)
        return 2
    if args.list:
        for scenario in scenarios:
            print(f"{scenario.id:<32} {', '.join(scenario.tags)}")
        return 0

    agent: Agent
    if args.dry_run:
        agent = FakeAgent(args.answers)
    elif args.agent_cmd:
        agent = CommandAgent(args.agent_cmd, args.timeout)
    else:
        if shutil.which("claude") is None:
            print(
                "`claude` is not on PATH; pass --agent-cmd, or --dry-run to "
                "run without a model",
                file=sys.stderr,
            )
            return 2
        agent = ClaudeAgent(args.model, args.timeout)

    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = args.out or RESULTS_DIR / stamp

    def progress(result: dict[str, t.Any]) -> None:
        note = f" [{result['code']}]" if result["code"] else ""
        if result["compiler_bug"]:
            note += " [compiler bug]"
        if result["outcome"] == "correct" and result["used_feature"] is False:
            note += " [without the feature]"
        print(
            f"{result['outcome']:<16}{result['id']}{note}  "
            f"({result['asql_invocations']} asql calls, {result['wall_seconds']}s)",
            flush=True,
        )

    report = run(
        scenarios,
        agent,
        out_dir,
        model=args.model,
        survey=not args.no_survey,
        jobs=args.jobs,
        keep_workdirs=args.keep_workdirs,
        progress=progress,
    )
    passed = sum(r["outcome"] == "correct" for r in report["results"])
    print(f"\n{passed}/{len(report['results'])} correct")
    print(f"summary: {_shown(out_dir / 'summary.md')}")
    return 0


def _shown(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd()))
    except ValueError:
        return str(path)


if __name__ == "__main__":
    raise SystemExit(main())
