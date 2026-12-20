"""Arms: what the agent is given. Each differs from `asql-skill` in one thing.

    asql-skill    the skill stub `asql init skills` installs, and the `asql` command
    asql-nodocs   the `asql` command and its messages, nothing to read
    asql-spec     the language reference (`docs/spec.md`) in the directory, no skill
    sql           no ASQL at all: the agent writes DuckDB SQL, with a checker
                  that binds it against the empty tables

The scenarios, the prompt (apart from the sentences below), the grader and
the rows an answer is compared with are the same in every arm.
"""

from __future__ import annotations

import typing as t
from dataclasses import dataclass

from evals import sqlcheck

Language = t.Literal["asql", "sql"]
Materials = t.Literal["skill", "spec", "none"]

SCHEMA_FILE = "schema.yml"
SKILL_DIR = ".claude/skills"
SPEC_FILE = "spec.md"
# What an agent writes in place of a query when the tables cannot answer.
DECLINE_FILE = "cannot_answer.txt"
# The environment variable that tells an agent which arm it is run in.
ARM_VARIABLE = "ASQL_EVAL_ARM"

_NEW_LANGUAGE = "ASQL is not SQL and you have not seen it before. "


@dataclass(frozen=True)
class Arm:
    name: str
    language: Language
    materials: Materials
    # One line for `--help` and the reports.
    summary: str

    @property
    def language_name(self) -> str:
        return "ASQL" if self.language == "asql" else "DuckDB SQL"

    @property
    def answer_file(self) -> str:
        return f"query.{self.language}"

    @property
    def given_file(self) -> str:
        return f"given.{self.language}"

    @property
    def command(self) -> str:
        """The one command the agent may run."""
        return "asql" if self.language == "asql" else sqlcheck.COMMAND

    def check_command(self, file: str) -> str:
        if self.language == "asql":
            return f"asql check {file} --schema {SCHEMA_FILE}"
        return f"{sqlcheck.COMMAND} {file}"

    @property
    def introduction(self) -> str:
        """What the agent is told about the language and what it can read."""
        if self.language == "sql":
            return ""
        if self.materials == "skill":
            return (
                f"{_NEW_LANGUAGE}This project has the ASQL skill installed at "
                f"`{SKILL_DIR}/asql/SKILL.md`: read it first and do what it says. "
            )
        if self.materials == "spec":
            return (
                f"{_NEW_LANGUAGE}Its reference is `{SPEC_FILE}` in this "
                "directory: read it first. "
            )
        return _NEW_LANGUAGE

    @property
    def judged(self) -> str:
        """How the answer file becomes rows."""
        if self.language == "asql":
            return (
                f"compiled with `asql compile {self.answer_file} --to duckdb "
                f"--schema {SCHEMA_FILE}` and run on DuckDB"
            )
        return "run on DuckDB as it is written"


ARMS: dict[str, Arm] = {
    arm.name: arm
    for arm in (
        Arm("asql-skill", "asql", "skill", "ASQL with the installed skill stub"),
        Arm("asql-nodocs", "asql", "none", "ASQL with the command alone, no docs"),
        Arm("asql-spec", "asql", "spec", "ASQL with spec.md in the directory"),
        Arm("sql", "sql", "none", "plain DuckDB SQL with a checker: the baseline"),
    )
}
DEFAULT_ARM = "asql-skill"
