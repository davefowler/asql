"""The `asql` command.

    asql compile [FILE|-] --to DIALECT   print the SQL for an ASQL query
    asql check   [FILE|-] --to DIALECT   say whether it compiles, print no SQL
    asql skill   [NAME] [--list]         print the language guide for an AI agent
    asql init skills [--dir DIR]         install the pointer to that guide

Warnings and errors go to stderr in their text form (`error[CODE]: ...` with
`Fix:`, `At:` and `Docs:` lines when the diagnostic has a code). With `--json`
the result is one JSON object on stdout instead. The exit status is 0 when the
query compiles (warnings or not) and 1 when it does not; 2 is a usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import typing as t
from pathlib import Path

import sqlglot.errors

from asql.errors import ASQLError

if t.TYPE_CHECKING:
    from asql.schema import Schema

# What a query, a schema or a setting can get wrong; anything else is a bug in
# ASQL and is left to raise.
QUERY_ERRORS = (ASQLError, sqlglot.errors.SqlglotError, ValueError)
_ANSI_CODES = re.compile(r"\x1b\[[0-9;]*m")


def main(argv: t.Sequence[str] | None = None) -> int:
    """Run the command; returns the exit status."""
    parser = _parser()
    args = parser.parse_args(argv)
    if not getattr(args, "run", None):
        parser.print_help(sys.stderr)
        return 2
    return t.cast(int, args.run(args, parser))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="asql",
        description="ASQL: SQL written in pipeline order, compiled to SQL.",
    )
    commands = parser.add_subparsers(metavar="COMMAND")

    compile_ = commands.add_parser(
        "compile",
        help="print the SQL for an ASQL query",
        description="Compile an ASQL query and print the SQL.",
    )
    _query_arguments(compile_)
    compile_.add_argument(
        "--pretty", action="store_true", help="indent the SQL over several lines"
    )
    compile_.set_defaults(run=_compile, sql=True)

    check = commands.add_parser(
        "check",
        help="say whether a query compiles, without printing SQL",
        description="Compile an ASQL query and report only its errors and warnings.",
    )
    _query_arguments(check)
    check.set_defaults(run=_compile, sql=False, pretty=False)

    skill = commands.add_parser(
        "skill",
        help="print the ASQL guide for an AI agent (start here)",
        description="Print a page of the ASQL skill, rendered for the installed "
        "version and the plugins given. Without NAME: the language on one page.",
    )
    skill.add_argument("name", nargs="?", default="asql", metavar="NAME")
    skill.add_argument("--list", action="store_true", help="list the pages")
    _plugin_argument(skill)
    skill.set_defaults(run=_skill)

    init = commands.add_parser(
        "init",
        help="set a project up: `asql init skills`",
        description="Set a project up to use ASQL.",
    )
    things = init.add_subparsers(metavar="WHAT", required=True)
    init_skills = things.add_parser(
        "skills",
        help="install the ASQL skill pointer for AI agents",
        description="Write one short skill file that tells an agent to run "
        "`asql skill` before writing ASQL. Nothing else is copied, so nothing "
        "installed goes out of date.",
    )
    init_skills.add_argument(
        "--dir",
        default=".claude/skills",
        metavar="DIR",
        help="the agent's skills directory (default: .claude/skills); the file "
        "is DIR/asql/SKILL.md",
    )
    init_skills.add_argument(
        "--force", action="store_true", help="replace a file that was edited"
    )
    init_skills.set_defaults(run=_init_skills)
    return parser


def _query_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "file",
        nargs="?",
        default="-",
        metavar="FILE",
        help="the query file; `-` or nothing reads standard input",
    )
    command.add_argument(
        "--to",
        default="duckdb",
        metavar="DIALECT",
        help="target SQL dialect: duckdb (default), postgres, bigquery, snowflake, ...",
    )
    command.add_argument(
        "--schema",
        metavar="FILE",
        help="tables, columns and relationships: an asql_schema.yml file, or "
        "JSON in the form asql.compile(schema=...) takes",
    )
    _plugin_argument(command)
    command.add_argument(
        "--json",
        action="store_true",
        help="print one JSON object: ok, sql, diagnostics, and error/diagnostic "
        "when the query does not compile",
    )


def _plugin_argument(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--plugin",
        action="append",
        default=[],
        metavar="NAME",
        help="a plugin to load: a .asql file of definitions, module:attribute, "
        "or an installed plugin's name (repeatable)",
    )


def _compile(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    import asql

    source = _read(args.file, parser)
    schema = _schema(args.schema, parser)
    try:
        result = asql.compile(
            source,
            write=args.to,
            pretty=args.pretty,
            schema=schema,
            plugins=args.plugin,
        )
    except QUERY_ERRORS as error:
        return _failed(error, args)

    if args.json:
        report: dict[str, t.Any] = {"ok": True}
        if args.sql:
            report["sql"] = result.sql
        report["diagnostics"] = [d.to_dict() for d in result.diagnostics]
        print(json.dumps(report, indent=2))
        return 0
    for diagnostic in result.diagnostics:
        print(diagnostic.render(), file=sys.stderr)
    print(";\n\n".join(result.sql) if args.sql else "ok")
    return 0


def _failed(error: Exception, args: argparse.Namespace) -> int:
    diagnostic = getattr(error, "diagnostic", None)
    if not args.json:
        print(_plain(str(error)), file=sys.stderr)
        return 1
    report: dict[str, t.Any] = {"ok": False}
    if args.sql:
        report["sql"] = []
    report["diagnostics"] = []
    # The message alone: the code, fix and position are in `diagnostic`.
    report["error"] = _plain(diagnostic.message if diagnostic else str(error))
    if diagnostic is not None:
        report["diagnostic"] = diagnostic.to_dict()
    print(json.dumps(report, indent=2))
    return 1


def _skill(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from asql import skills
    from asql.plugins import load_all
    from asql.stdlib import REGISTRY

    if args.list:
        for name, (_, holds) in skills.PAGES.items():
            print(f"{name:<12} {holds}")
        return 0
    try:
        registry = REGISTRY.extended(load_all(args.plugin))
        print(skills.render(args.name, registry), end="")
    except (skills.SkillError, ValueError) as error:
        parser.error(str(error))
    return 0


def _init_skills(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from asql import skills

    try:
        path = skills.install_stub(args.dir, force=args.force)
    except FileExistsError as error:
        print(
            f"{error} exists and was edited; pass --force to replace it",
            file=sys.stderr,
        )
        return 1
    print(f"wrote {path}: it tells an agent to run `asql skill` first")
    return 0


def _plain(text: str) -> str:
    """Without sqlglot's terminal underlining."""
    return _ANSI_CODES.sub("", text)


def _read(name: str, parser: argparse.ArgumentParser) -> str:
    if name == "-":
        return sys.stdin.read()
    try:
        return Path(name).read_text()
    except OSError as error:
        parser.error(f"cannot read {name}: {error.strerror or error}")


def _schema(name: str | None, parser: argparse.ArgumentParser) -> Schema | None:
    if name is None:
        return None
    from asql.schema import Schema

    path = Path(name)
    try:
        if path.suffix.lower() == ".json":
            return Schema.from_dict(json.loads(path.read_text()))
        return Schema.from_yaml(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.error(f"cannot read schema {name}: {error}")


if __name__ == "__main__":
    raise SystemExit(main())
