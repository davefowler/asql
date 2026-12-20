"""Run agent evals: `just evals [args]`.

For each scenario: make a directory outside this checkout holding only what
the arm gives the agent (the ASQL skill stub, or `spec.md`, or nothing), the
schema file and, if the scenario has one, the query to start from; put the
arm's logged command first on PATH; ask the agent to write its answer file;
grade what it wrote; ask the exit questions. Results go to
`evals/results/<timestamp>/` as `results.json` and `summary.md`; with several
arms, to one directory per arm and a `comparison.md` beside them.

    just evals --dry-run                 no model: canned answers, the whole loop
    just evals --only recent-logins      one scenario with the default agent
    just evals --arm sql --reps 3        the plain-SQL baseline, three times
    just evals --arm asql-skill --arm sql --reps 3 --jobs 4
    just evals --split holdout           the held-out scenarios (default: tuning)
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
from evals import shim, sqlcheck
from evals.agents import (
    Agent,
    AgentRun,
    ClaudeAgent,
    CommandAgent,
    FakeAgent,
)
from evals.arms import (
    ARM_VARIABLE,
    ARMS,
    DECLINE_FILE,
    DEFAULT_ARM,
    SCHEMA_FILE,
    SKILL_DIR,
    SPEC_FILE,
    Arm,
)
from evals.grader import Grade, grade
from evals.report import compare_runs, summarize
from evals.scenarios import (
    CATEGORIES,
    SPLITS,
    Scenario,
    ScenarioError,
    Split,
    load_scenarios,
    select,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = Path(__file__).parent / "results"
SPEC_SOURCE = REPO_ROOT / "docs" / "spec.md"

# The same text in every arm. An arm fills in the language, the file names,
# its one command and what it was given to read (`Arm.introduction`).
PROMPT = """\
You are in a new, nearly empty project directory. Write one {language} query that
answers the task below and save it as `{answer}` in this directory.

{introduction}The `{command}` command is on PATH and is the only command you can
run: `{check}` says whether the query is accepted. There is no database here:
you cannot run the query. Write files with your file tool, not with a shell
redirect.

## Task

{task}

If the tables below do not hold what the task needs (a column or a table that
is not there), do not write a query and do not put something else in its
place: write one sentence saying what is missing to `{decline}` instead.

## How the answer is judged

`{answer}` is {judged}, and the rows it returns are compared with the expected
rows. Return exactly the columns the task names, in that order; what the
columns are called does not matter. The order of the rows does not matter
unless the task says it does. A date is returned as a date (or a timestamp at
midnight), not as text: `2024-11-01` as a string is a different answer.

## Tables

These are the tables, with each column's type and a note where there is one.
`{schema}` in this directory lists the same tables, columns and relationships
without the types and notes.

{tables}
{given}
When `{answer}` is written and `{check}` accepts it, reply with the single
word: done
"""

GIVEN_NOTE = """
`{given}` in this directory holds the query the task refers to.
"""

# Fixed questions, the same in every arm; the answers are stored and reported
# as written.
SURVEY = """\
The task is over and nothing you say now changes how it is graded. Answer
these three questions about the work you just did, numbered 1 to 3, in a few
sentences each. Be concrete: quote the sentence, the command or the message
you mean. Write "nothing" where nothing applies.

1. What in the material you were given to read (or in what the command printed
   about the language) was unclear, missing or wrong for this task?
2. Which error or warning message from the command did not help you fix the
   query, and what should it have said?
3. What did you have to guess?
"""


def build_prompt(scenario: Scenario, arm: Arm | None = None) -> str:
    arm = arm or ARMS[DEFAULT_ARM]
    return PROMPT.format(
        language=arm.language_name,
        answer=arm.answer_file,
        introduction=arm.introduction,
        command=arm.command,
        check=arm.check_command(arm.answer_file),
        judged=arm.judged,
        decline=DECLINE_FILE,
        schema=SCHEMA_FILE,
        task=scenario.task_text(arm.given_file),
        tables=scenario.dataset.describe(),
        given=GIVEN_NOTE.format(given=arm.given_file) if scenario.given else "",
    )


def prepare_workdir(scenario: Scenario, workdir: Path, arm: Arm | None = None) -> None:
    """What the agent starts with: the arm's material, the schema, the given query."""
    arm = arm or ARMS[DEFAULT_ARM]
    if arm.materials == "skill":
        skills.install_stub(workdir / SKILL_DIR)
    elif arm.materials == "spec":
        shutil.copyfile(SPEC_SOURCE, workdir / SPEC_FILE)
    (workdir / SCHEMA_FILE).write_text(scenario.dataset.schema_yaml())
    given = scenario.given if arm.language == "asql" else scenario.given_sql
    if given:
        (workdir / arm.given_file).write_text(given + "\n")


def _scratch() -> Path:
    """A new directory for one agent, which must not be inside this checkout.

    From inside the checkout a relative path reaches `evals/scenarios/`, where
    the references are.
    """
    scratch = Path(tempfile.mkdtemp(prefix="project-")).resolve()
    if scratch.is_relative_to(REPO_ROOT):
        shutil.rmtree(scratch, ignore_errors=True)
        raise RuntimeError(
            "the temporary directory is inside the repository checkout; point "
            "TMPDIR somewhere else, so the agent's directory has no path to "
            "the scenarios"
        )
    return scratch


def canaries_in(text: str, canaries: t.Mapping[str, str]) -> list[str]:
    """The scenarios whose canary string is in the text."""
    return sorted(id_ for canary, id_ in canaries.items() if canary in text)


def run_scenario(
    scenario: Scenario,
    agent: Agent,
    out_dir: Path,
    survey: bool = True,
    keep_workdir: bool = False,
    *,
    arm: Arm | None = None,
    rep: int = 1,
    reps: int = 1,
    canaries: t.Mapping[str, str] | None = None,
) -> dict[str, t.Any]:
    """Run one scenario once and return its result record.

    Files for the scenario (prompt, transcript, final query, the command log,
    survey) are written to `out_dir/<id>/`, or `out_dir/<id>/rep-<n>/` when
    the scenario is run several times; paths in the record are relative to
    `out_dir`.
    """
    arm = arm or ARMS[DEFAULT_ARM]
    out_dir = out_dir.resolve()
    files = out_dir / scenario.id
    if reps > 1:
        files = files / f"rep-{rep}"
    files.mkdir(parents=True)
    log = files / "tool-log.jsonl"
    # Outside the agent's directory, so it cannot read its own log or wrapper.
    scratch = _scratch()
    workdir = scratch / "project"
    workdir.mkdir()
    try:
        prepare_workdir(scenario, workdir, arm)
        env = {
            **os.environ,
            "PATH": f"{scratch / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
            shim.LOG_VARIABLE: str(log),
            ARM_VARIABLE: arm.name,
        }
        if arm.language == "asql":
            shim.install(scratch / "bin", REPO_ROOT)
            if arm.materials != "skill":
                env[shim.NO_SKILL_VARIABLE] = "1"
        else:
            sqlcheck.install(scratch / "bin", REPO_ROOT)
            env[sqlcheck.DATASET_VARIABLE] = scenario.dataset.name
        prompt = build_prompt(scenario, arm)
        (files / "prompt.txt").write_text(prompt)
        started = time.monotonic()
        try:
            solved = agent.solve(scenario, workdir, prompt, env)
        except Exception as error:  # noqa: BLE001 - one agent crash is one result
            solved = AgentRun(error=f"{type(error).__name__}: {error}")
        seconds = time.monotonic() - started

        # Whatever the answer does to the reader, the compiler or the
        # grader, it is one result and the run goes on.
        candidate: str | None = None
        declined = ""
        try:
            answer = workdir / arm.answer_file
            if answer.is_file():
                candidate = answer.read_text(errors="replace")
            decline = workdir / DECLINE_FILE
            if decline.is_file():
                declined = decline.read_text(errors="replace").strip()
            graded = grade(
                scenario, candidate, language=arm.language, declined=bool(declined)
            )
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
            (files / arm.answer_file).write_text(candidate)
        if declined:
            (files / DECLINE_FILE).write_text(declined + "\n")
        if answers:
            (files / "survey.txt").write_text(answers + "\n")
        if keep_workdir:
            shutil.copytree(workdir, files / "workdir")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    calls = shim.read_log(log)
    hit = [code for call in calls for code in call["codes"]]
    said = "\n".join([solved.output, candidate or "", declined, answers])
    return {
        **_blank(scenario, arm, rep),
        "outcome": graded.outcome,
        "code": graded.code,
        "detail": graded.detail,
        "compiler_bug": graded.compiler_bug,
        "used_feature": graded.used_feature,
        "final_warnings": list(graded.warnings),
        "final_query": candidate,
        "declined": declined or None,
        "tool_calls": len(calls),
        "tool_checks": sum(call["command"] in ("compile", "check") for call in calls),
        "tool_commands": [" ".join([arm.command, *call["argv"]]) for call in calls],
        "diagnostics_hit": hit,
        "uncoded_errors": [
            call["uncoded_error"] for call in calls if call["uncoded_error"]
        ],
        "asql_crashes": [call["crash"] for call in calls if call.get("crash")],
        "expected_diagnostics_met": [
            code for code in scenario.expect_diagnostics if code in hit
        ],
        "canaries_seen": canaries_in(said, canaries or {}),
        "wall_seconds": round(seconds, 1),
        "agent_error": solved.error,
        "usage": solved.usage,
        "transcript": str(transcript.relative_to(out_dir)),
        "survey": answers,
    }


def _blank(
    scenario: Scenario, arm: Arm | None = None, rep: int = 1
) -> dict[str, t.Any]:
    """A result record with nothing in it: every key the report reads."""
    arm = arm or ARMS[DEFAULT_ARM]
    return {
        "id": scenario.id,
        "arm": arm.name,
        "rep": rep,
        "category": scenario.category,
        "holdout": scenario.holdout,
        "tags": list(scenario.tags),
        "outcome": "grader_error",
        "code": None,
        "detail": "",
        "compiler_bug": False,
        "used_feature": None,
        "final_warnings": [],
        "final_query": None,
        "declined": None,
        "tool_calls": 0,
        "tool_checks": 0,
        "tool_commands": [],
        "diagnostics_hit": [],
        "uncoded_errors": [],
        "asql_crashes": [],
        "expected_diagnostics": (
            list(scenario.expect_diagnostics) if arm.language == "asql" else []
        ),
        "expected_diagnostics_met": [],
        "canaries_seen": [],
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
    arm: str = DEFAULT_ARM,
    reps: int = 1,
    split: Split = "all",
    model: str | None = None,
    survey: bool = True,
    jobs: int = 1,
    keep_workdirs: bool = False,
    progress: t.Callable[[dict[str, t.Any]], None] | None = None,
) -> dict[str, t.Any]:
    """Run the scenarios in one arm, `reps` times each; write `results.json`
    and `summary.md`; return the report."""
    the_arm = ARMS[arm]
    # Absolute: the agent's command runs in another directory and logs here.
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=False)
    started = datetime.datetime.now(datetime.UTC)
    # Every scenario's canary, not only those being run: a transcript that
    # holds any of them has seen a scenario file.
    canaries = {scenario.canary: scenario.id for scenario in load_scenarios()}
    canaries.update({scenario.canary: scenario.id for scenario in scenarios})

    def one(job: tuple[Scenario, int]) -> dict[str, t.Any]:
        scenario, rep = job
        try:
            result = run_scenario(
                scenario,
                agent,
                out_dir,
                survey,
                keep_workdirs,
                arm=the_arm,
                rep=rep,
                reps=reps,
                canaries=canaries,
            )
        except Exception as error:  # noqa: BLE001 - the other results still count
            result = {
                **_blank(scenario, the_arm, rep),
                "detail": f"the harness failed: {type(error).__name__}: {error}",
            }
        if progress:
            progress(result)
        return result

    todo = [(scenario, rep) for rep in range(1, reps + 1) for scenario in scenarios]
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        results = list(pool.map(one, todo))
    report = {
        "run": {
            "id": out_dir.name,
            "started": started.isoformat(timespec="seconds"),
            "agent": agent.name,
            "model": model,
            "arm": the_arm.name,
            "language": the_arm.language,
            "split": split,
            "reps": reps,
            "asql_version": asql.__version__,
            "scenarios": len(scenarios),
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
        "the CLI and the error messages alone, and how that compares with the "
        "same agent writing plain SQL.",
    )
    parser.add_argument(
        "--arm",
        action="append",
        default=[],
        choices=sorted(ARMS),
        metavar="NAME",
        help="what the agent is given (repeatable; default asql-skill): "
        + "; ".join(f"{arm.name}: {arm.summary}" for arm in ARMS.values()),
    )
    parser.add_argument(
        "--reps",
        type=int,
        default=1,
        metavar="N",
        help="run each scenario N times (1); the disagreement between "
        "repetitions is the noise floor",
    )
    parser.add_argument(
        "--split",
        choices=SPLITS,
        default="tuning",
        help="which scenarios: tuning (default), holdout, or all (reported "
        "one split at a time, never mixed)",
    )
    parser.add_argument(
        "--only", action="append", default=[], metavar="ID", help="a scenario id"
    )
    parser.add_argument(
        "--tag", action="append", default=[], metavar="TAG", help="scenarios with a tag"
    )
    parser.add_argument(
        "--category",
        action="append",
        default=[],
        metavar="NAME",
        help=f"scenarios of a category ({', '.join(CATEGORIES)})",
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
        help="with --dry-run: a directory of <id>.asql (or <id>.sql) files "
        "to answer with",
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
    if args.reps < 1:
        parser.error("--reps must be at least 1")
    # Each arm once, in the order given.
    args.arm = list(dict.fromkeys(args.arm)) or [DEFAULT_ARM]
    return args


def main(argv: t.Sequence[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        scenarios = select(
            load_scenarios(), args.only, args.tag, args.split, args.category
        )
    except ScenarioError as error:
        print(error, file=sys.stderr)
        return 2
    if args.list:
        for scenario in scenarios:
            print(
                f"{scenario.id:<38} {scenario.split:<8} {scenario.category:<19} "
                f"{', '.join(scenario.tags)}"
            )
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
    several = len(args.arm) > 1

    def progress(result: dict[str, t.Any]) -> None:
        note = f" [{result['code']}]" if result["code"] else ""
        if result["compiler_bug"]:
            note += " [compiler bug]"
        if result["outcome"] == "correct" and result["used_feature"] is False:
            note += " [without the feature]"
        if result["canaries_seen"]:
            note += " [CANARY]"
        rep = f" #{result['rep']}" if args.reps > 1 else ""
        print(
            f"{result['outcome']:<16}{result['id']}{rep}{note}  "
            f"({result['tool_calls']} {ARMS[result['arm']].command} calls, "
            f"{result['wall_seconds']}s)",
            flush=True,
        )

    reports = []
    for name in args.arm:
        arm_dir = out_dir / name if several else out_dir
        if several:
            print(f"\n== {name} ==", flush=True)
        report = run(
            scenarios,
            agent,
            arm_dir,
            arm=name,
            reps=args.reps,
            split=args.split,
            model=args.model,
            survey=not args.no_survey,
            jobs=args.jobs,
            keep_workdirs=args.keep_workdirs,
            progress=progress,
        )
        reports.append(report)
        passed = sum(r["outcome"] == "correct" for r in report["results"])
        print(f"\n{passed}/{len(report['results'])} correct")
        print(f"summary: {_shown(arm_dir / 'summary.md')}")
    if several:
        comparison = out_dir / "comparison.md"
        comparison.write_text(compare_runs(reports))
        print(f"\ncomparison: {_shown(comparison)}")
    return 0


def _shown(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd()))
    except ValueError:
        return str(path)


if __name__ == "__main__":
    raise SystemExit(main())
