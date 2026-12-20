"""The `asql` command an agent under evaluation runs: the real one, logged.

The runner puts a script named `asql` first on the agent's PATH. It calls
`main()` here, which runs `asql.cli.main` unchanged (same output, same exit
status) and appends one JSON line per call to the file named by the
`ASQL_EVAL_LOG` environment variable:

    {"argv": [...], "command": "check", "exit": 1,
     "codes": ["ERR-WINDOW-NEEDS-ORDER"], "uncoded_error": null}

`codes` are the diagnostic codes the call showed, errors and warnings alike.
`uncoded_error` is the first line of an error that has no code. A call that
dies with an internal error is logged too, with `crash` holding the exception.
Nothing is added to the shipped CLI for this.

Two calls are refused before they reach the real command (exit 2, logged with
`refused`), because an evaluation must not be able to read its own answers:

- an argument that names a file or directory outside the working directory:
  the agent's file tools are confined to its directory, and its one command
  is too;
- `asql skill` and `asql init` when `ASQL_EVAL_NO_SKILL` is set, which the
  runner does for the arms that are given no skill.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import sys
import traceback
import typing as t
from pathlib import Path

LOG_VARIABLE = "ASQL_EVAL_LOG"
NO_SKILL_VARIABLE = "ASQL_EVAL_NO_SKILL"
_SKILL_COMMANDS = ("skill", "init")
_SHOWN = re.compile(r"^(?:error|warning)\[((?:ERR|WARN)-[A-Z0-9-]+)\]", re.MULTILINE)
_COMPILING = ("compile", "check")


class _Tee(io.TextIOBase):
    """Writes through to a stream and keeps a copy."""

    def __init__(self, stream: t.TextIO) -> None:
        self.stream = stream
        self.copy = io.StringIO()

    def write(self, text: str) -> int:
        self.copy.write(text)
        return self.stream.write(text)

    def flush(self) -> None:
        self.stream.flush()


def main(argv: t.Sequence[str] | None = None) -> int:
    from asql.cli import main as asql_main

    arguments = list(sys.argv[1:] if argv is None else argv)
    refusal = refused(arguments)
    if refusal:
        print(refusal, file=sys.stderr)
        append_log({**describe(arguments, 2, "", ""), "refused": refusal})
        return 2
    out, err = _Tee(sys.stdout), _Tee(sys.stderr)
    real_out, real_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    crash: str | None = None
    try:
        status = asql_main(arguments)
    except SystemExit as exit_:  # argparse reports usage errors this way
        code = exit_.code
        status = code if isinstance(code, int) else (0 if code is None else 2)
    except Exception as error:  # noqa: BLE001 - an internal error of asql
        # What the agent sees is what the real command shows: the traceback
        # and status 1. The call is logged all the same.
        traceback.print_exc()
        status = 1
        crash = f"{type(error).__name__}: {error}"[:300]
    finally:
        sys.stdout, sys.stderr = real_out, real_err
    entry = describe(arguments, status, out.copy.getvalue(), err.copy.getvalue())
    if crash:
        entry["crash"] = crash
        entry["uncoded_error"] = f"internal error: {crash}"
    append_log(entry)
    return status


def refused(arguments: t.Sequence[str]) -> str | None:
    """Why this call is not passed on to `asql`; None when it is."""
    command = next((a for a in arguments if not a.startswith("-")), "")
    if os.environ.get(NO_SKILL_VARIABLE) and command in _SKILL_COMMANDS:
        return f"asql {command} is not available here"
    here = Path.cwd().resolve()
    for argument in arguments:
        # `--schema=path` names a file as much as `--schema path` does.
        name = argument.partition("=")[2] if argument.startswith("-") else argument
        if not name or name == "-" or not Path(name).exists():
            continue
        if not Path(name).resolve().is_relative_to(here):
            return "asql reads files in this directory only"
    return None


def append_log(entry: dict[str, t.Any]) -> None:
    """Add one call to the log named by `ASQL_EVAL_LOG`, if there is one.

    Logging must never change what the agent sees: a log that cannot be
    written is a hole in the record, not an error of the command.
    """
    log = os.environ.get(LOG_VARIABLE)
    if not log:
        return
    try:
        with Path(log).open("a") as file:
            file.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def describe(
    arguments: t.Sequence[str], status: int, stdout: str, stderr: str
) -> dict[str, t.Any]:
    """The log entry for one call."""
    command = next((a for a in arguments if not a.startswith("-")), "")
    codes: list[str] = []
    uncoded: str | None = None
    if command in _COMPILING:
        if "--json" in arguments:
            codes, uncoded = _from_json(stdout)
        else:
            codes = _SHOWN.findall(stderr)
            if status == 1 and not any(code.startswith("ERR-") for code in codes):
                uncoded = first_line(stderr)
    return {
        "argv": list(arguments),
        "command": command,
        "exit": status,
        "codes": codes,
        "uncoded_error": uncoded,
    }


def _from_json(stdout: str) -> tuple[list[str], str | None]:
    try:
        report = json.loads(stdout)
    except ValueError:
        return [], None
    if not isinstance(report, dict):
        return [], None
    codes = [d["code"] for d in report.get("diagnostics", []) if d.get("code")]
    error = report.get("diagnostic")
    if isinstance(error, dict) and error.get("code"):
        codes.append(error["code"])
        return codes, None
    if report.get("ok") is False:
        return codes, first_line(str(report.get("error", "")))
    return codes, None


def first_line(text: str) -> str | None:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:300]
    return None


def read_log(path: Path) -> list[dict[str, t.Any]]:
    """The entries of a log file; none if the agent never ran `asql`."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def install(directory: Path, repo_root: Path) -> Path:
    """Write the `asql` script into `directory` and return its path.

    It runs under the interpreter the runner is running under, which is the
    one that has this checkout's `asql` installed.
    """
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "asql"
    root, python = shlex.quote(str(repo_root)), shlex.quote(sys.executable)
    script.write_text(
        "#!/bin/sh\n"
        f'PYTHONPATH={root}${{PYTHONPATH:+:$PYTHONPATH}} exec {python} -m evals.shim "$@"\n'
    )
    script.chmod(0o755)
    return script


if __name__ == "__main__":
    raise SystemExit(main())
