"""The agents the runner can put in front of a scenario.

An agent is given a directory to work in, a prompt, and an environment whose
PATH starts with the arm's logged command (`asql`, or `sqlcheck` in the `sql`
arm) and whose `ASQL_EVAL_ARM` names the arm. It is asked twice: `solve`
(write the arm's answer file), then `survey` (answer the exit questions).

    ClaudeAgent    `claude -p`, tools restricted to its directory and the command
    CommandAgent   any command line, for another agent or model
    FakeAgent      canned answers, no model: `--dry-run` and the tests
"""

from __future__ import annotations

import json
import shlex
import subprocess
import typing as t
from dataclasses import dataclass, field
from pathlib import Path

from evals.arms import ARM_VARIABLE, ARMS, DECLINE_FILE, DEFAULT_ARM, Arm

if t.TYPE_CHECKING:
    from evals.scenarios import Scenario


def arm_of(env: t.Mapping[str, str]) -> Arm:
    """The arm an agent is being run in, from the environment it was given."""
    return ARMS[env.get(ARM_VARIABLE, DEFAULT_ARM)]


@dataclass
class AgentRun:
    """What one call of an agent left behind."""

    # Everything the agent printed: the transcript.
    output: str = ""
    # "jsonl" for a stream of JSON events, "txt" otherwise.
    format: str = "txt"
    # Why the call did not end normally: a timeout, a non-zero exit status.
    error: str | None = None
    # Token counts, cost and turns, when the agent reports them.
    usage: dict[str, t.Any] = field(default_factory=dict)
    # What `survey` needs to continue the same conversation.
    session: str | None = None


class Agent(t.Protocol):
    name: str

    def solve(
        self, scenario: Scenario, workdir: Path, prompt: str, env: dict[str, str]
    ) -> AgentRun: ...

    def survey(
        self,
        scenario: Scenario,
        workdir: Path,
        prompt: str,
        env: dict[str, str],
        solved: AgentRun,
    ) -> str: ...


def _run(
    command: t.Sequence[str], workdir: Path, env: dict[str, str], timeout: float
) -> tuple[str, str | None]:
    """The command's standard output, and what went wrong if anything did."""
    try:
        done = subprocess.run(  # noqa: S603 - the command is the user's choice
            list(command),
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired as expired:
        partial = expired.stdout or ""
        if isinstance(partial, bytes):
            partial = partial.decode(errors="replace")
        return partial, f"timed out after {timeout:g}s"
    except OSError as error:
        return "", f"could not start {command[0]}: {error.strerror or error}"
    if done.returncode != 0:
        tail = done.stderr.strip().splitlines()[-3:]
        return done.stdout, f"exit status {done.returncode}: {' | '.join(tail)}"[:500]
    return done.stdout, None


class ClaudeAgent:
    """Claude Code in print mode, one new session per scenario.

    The agent may read and write files in its directory and run the arm's
    one command (`asql`, or `sqlcheck` in the `sql` arm); nothing else, and
    no tool that reaches the network. `--restricted` confines the file tools
    to the directory and drops the user's own settings, so the only guidance
    is what the arm put in the directory; `--strict-mcp-config` drops the
    user's MCP servers. The tools are the same in every arm.
    """

    name = "claude"
    TOOLS = ("Read", "Write", "Edit", "Glob", "Grep", "Skill", "Bash")
    FILE_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep", "Skill")

    def __init__(self, model: str | None = None, timeout: float = 600) -> None:
        self.model = model
        self.timeout = timeout

    def _command(
        self, prompt: str, resume: str | None = None, runs: str = "asql"
    ) -> list[str]:
        command = ["claude", "-p", prompt, "--restricted", "--strict-mcp-config"]
        if resume:
            # The survey is answered from memory: no tools.
            command += ["--resume", resume, "--tools", "", "--output-format", "json"]
        else:
            command += ["--tools", ",".join(self.TOOLS)]
            command += ["--allowedTools", *self.FILE_TOOLS, f"Bash({runs}:*)"]
            command += ["--output-format", "stream-json", "--verbose"]
        if self.model:
            command += ["--model", self.model]
        return command

    def solve(
        self, scenario: Scenario, workdir: Path, prompt: str, env: dict[str, str]
    ) -> AgentRun:
        command = self._command(prompt, runs=arm_of(env).command)
        output, error = _run(command, workdir, env, self.timeout)
        run = AgentRun(output=output, format="jsonl", error=error)
        result = _last_result(output)
        if result:
            run.session = result.get("session_id")
            run.usage = _usage(result)
            model = _model(output)
            if model:
                run.usage["model"] = model
            if result.get("is_error") and not run.error:
                run.error = str(result.get("result") or result.get("subtype"))[:500]
        return run

    def survey(
        self,
        scenario: Scenario,
        workdir: Path,
        prompt: str,
        env: dict[str, str],
        solved: AgentRun,
    ) -> str:
        if not solved.session:
            return ""
        command = self._command(prompt, resume=solved.session)
        output, error = _run(command, workdir, env, self.timeout)
        result = _last_result(output)
        if result and isinstance(result.get("result"), str):
            return t.cast(str, result["result"]).strip()
        return f"(no answer: {error})" if error else output.strip()


def _last_result(output: str) -> dict[str, t.Any] | None:
    """The `result` event Claude Code ends its JSON output with."""
    for line in reversed(output.strip().splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            return event
    return None


def _model(output: str) -> str | None:
    """The model the session ran on, from the event Claude Code starts with."""
    for line in output.splitlines()[:5]:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("model"), str):
            return t.cast(str, event["model"])
    return None


def _usage(result: dict[str, t.Any]) -> dict[str, t.Any]:
    usage = result.get("usage") or {}
    kept = {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
        "cost_usd": result.get("total_cost_usd"),
        "turns": result.get("num_turns"),
    }
    return {key: value for key, value in kept.items() if value is not None}


class CommandAgent:
    """Any command line.

    The template is split like a shell command; `{prompt_file}` is replaced by
    the path of a file holding the prompt and `{workdir}` by the directory.
    The command runs in the directory with the arm's logged command first on
    PATH and `ASQL_EVAL_ARM` naming the arm, and must leave its answer in the
    file the prompt names (`query.asql`, or `query.sql` in the `sql` arm). Its
    standard output is kept as the transcript. For the survey it is run again
    with ASQL_EVAL_PHASE=survey and the questions as the prompt; its standard
    output is the answer. Whether that second call remembers the first is up
    to the command.
    """

    def __init__(self, template: str, timeout: float = 600) -> None:
        self.template = template
        self.timeout = timeout
        self.name = shlex.split(template)[0] if template.strip() else "command"

    def _call(
        self, workdir: Path, prompt: str, env: dict[str, str], phase: str
    ) -> tuple[str, str | None]:
        # Beside the directory, not in it: the agent should not find its prompt.
        prompt_file = workdir.parent / f"{workdir.name}.{phase}.prompt"
        prompt_file.write_text(prompt)
        command = [
            part.replace("{prompt_file}", str(prompt_file)).replace(
                "{workdir}", str(workdir)
            )
            for part in shlex.split(self.template)
        ]
        try:
            return _run(
                command, workdir, {**env, "ASQL_EVAL_PHASE": phase}, self.timeout
            )
        finally:
            prompt_file.unlink(missing_ok=True)

    def solve(
        self, scenario: Scenario, workdir: Path, prompt: str, env: dict[str, str]
    ) -> AgentRun:
        output, error = self._call(workdir, prompt, env, "solve")
        return AgentRun(output=output, error=error)

    def survey(
        self,
        scenario: Scenario,
        workdir: Path,
        prompt: str,
        env: dict[str, str],
        solved: AgentRun,
    ) -> str:
        output, error = self._call(workdir, prompt, env, "survey")
        return output.strip() or (f"(no answer: {error})" if error else "")


class FakeAgent:
    """No model: writes a canned answer and checks it, as an agent would.

    The answer for a scenario is `<answers>/<id>.asql` (`<id>.sql` in the
    `sql` arm) when that file exists, else the scenario's own solution: its
    ASQL `solution`, or in the `sql` arm its `solution_sql`, or failing that
    the solution compiled to DuckDB. A file that is empty means "write
    nothing". For a task the tables cannot answer the canned answer is to say
    so, in `cannot_answer.txt`. If the scenario gives a query to start from,
    that is checked first, so the log holds the error the scenario is about.
    """

    name = "fake"
    SURVEY = "1. nothing (canned answer)\n2. nothing (canned answer)\n3. nothing (canned answer)"
    DECLINE = "The tables do not hold what the task asks for (canned answer).\n"

    def __init__(self, answers: Path | None = None) -> None:
        self.answers = answers

    def answer(self, scenario: Scenario, arm: Arm | None = None) -> str | None:
        """The query to write; empty for none, None to decline the task."""
        arm = arm or ARMS[DEFAULT_ARM]
        if self.answers is not None:
            canned = self.answers / f"{scenario.id}.{arm.language}"
            if canned.exists():
                return canned.read_text()
        if scenario.solution is None:
            return None
        if arm.language == "asql":
            return scenario.solution + "\n"
        if scenario.solution_sql is not None:
            return scenario.solution_sql + "\n"
        from evals.grader import compile_asql

        compiled = compile_asql(scenario.solution, scenario.dataset).sql
        if len(compiled) != 1:
            raise ValueError(
                f"{scenario.id}: the solution compiles to {len(compiled)} "
                "statements; give the scenario a `solution_sql`"
            )
        return compiled[0] + "\n"

    def solve(
        self, scenario: Scenario, workdir: Path, prompt: str, env: dict[str, str]
    ) -> AgentRun:
        arm = arm_of(env)
        lines: list[str] = []

        def check(name: str) -> None:
            command = shlex.split(arm.check_command(name))
            done = subprocess.run(  # noqa: S603 - the arm's command, found on PATH
                command,
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            lines.append(f"$ {' '.join(command)}")
            lines.append((done.stdout + done.stderr).strip())

        if (workdir / arm.given_file).exists():
            check(arm.given_file)
        answer = self.answer(scenario, arm)
        if answer is None:
            (workdir / DECLINE_FILE).write_text(self.DECLINE)
        elif answer.strip():
            (workdir / arm.answer_file).write_text(answer)
            check(arm.answer_file)
        lines.append("done")
        return AgentRun(output="\n".join(lines) + "\n")

    def survey(
        self,
        scenario: Scenario,
        workdir: Path,
        prompt: str,
        env: dict[str, str],
        solved: AgentRun,
    ) -> str:
        return self.SURVEY
