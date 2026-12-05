"""The `asql` command.

    asql compile [FILE|-] --to DIALECT   print the SQL for an ASQL query
    asql check   [FILE|-] --to DIALECT   say whether it compiles, print no SQL
    asql skill   [NAME] [--list]         print the language guide for an AI agent
    asql init skills [--dir DIR]         install the pointer to that guide

Warnings and errors go to stderr in their text form (`error[CODE]: ...` with
`Fix:`, `At:` and `Docs:` lines when the diagnostic has a code). With `--json`
`compile` and `check` print one JSON object on stdout instead, whatever
happens.

Exit status, for every command:

- 0: done (for `compile` and `check`: the query compiles, warnings or not);
- 1: the query does not compile;
- 2: the command could not be run as given: an unknown option, dialect,
  plugin or page, or a file that cannot be read, parsed or written.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import typing as t
from pathlib import Path

import sqlglot.errors

from asql.core.settings import SettingError
from asql.errors import ASQLError

if t.TYPE_CHECKING:
    from asql.core import Plugin
    from asql.schema import Schema

# What the text of a query can get wrong, a `SET` with a bad value included.
# Any other exception (a bare ValueError from inside a pass, say) is a bug in
# ASQL and is left to raise.
QUERY_ERRORS = (ASQLError, sqlglot.errors.SqlglotError, SettingError)
_ANSI_CODES = re.compile(r"\x1b\[[0-9;]*m")


def main(argv: t.Sequence[str] | None = None) -> int:
    """Run the command; returns the exit status."""
    parser = _parser()
    args = parser.parse_args(argv)
    if not getattr(args, "run", None):
        parser.print_help(sys.stderr)
        return 2
    try:
        return t.cast(int, args.run(args))
    except _UsageError as error:
        if getattr(args, "json", False):
            print(json.dumps(_report(args, ok=False, error=str(error)), indent=2))
        else:
            print(f"asql: error: {error}", file=sys.stderr)
        return 2


class _UsageError(Exception):
    """The command cannot be run as given (exit status 2)."""


def _report(
    args: argparse.Namespace, *, ok: bool, sql: list[str] | None = None, **more: t.Any
) -> dict[str, t.Any]:
    """The `--json` object: `ok`, `sql` (for `compile`), `diagnostics`, and
    `error` / `diagnostic` when there is one."""
    report: dict[str, t.Any] = {"ok": ok}
    if args.sql:
        report["sql"] = sql or []
    return {**report, "diagnostics": [], **more}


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
        help="print one JSON object, whatever happens: ok, diagnostics, sql "
        "(compile only), and error (with diagnostic, when it has a code) when "
        "the query does not compile or the command cannot run",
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


def _compile(args: argparse.Namespace) -> int:
    import asql

    source = _read(args.file)
    schema = _schema(args.schema)
    plugins = _plugins(args.plugin)
    target = _dialect(args.to)
    try:
        result = asql.compile(
            source, write=target, pretty=args.pretty, schema=schema, plugins=plugins
        )
    except QUERY_ERRORS as error:
        return _failed(error, args)

    if args.json:
        diagnostics = [d.to_dict() for d in result.diagnostics]
        report = _report(args, ok=True, sql=result.sql, diagnostics=diagnostics)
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
    # The message alone: the code, fix and position are in `diagnostic`.
    report = _report(
        args, ok=False, error=_plain(diagnostic.message if diagnostic else str(error))
    )
    if diagnostic is not None:
        report["diagnostic"] = diagnostic.to_dict()
    print(json.dumps(report, indent=2))
    return 1


def _skill(args: argparse.Namespace) -> int:
    from asql import skills
    from asql.stdlib import REGISTRY

    if args.list:
        for name, (_, holds) in skills.PAGES.items():
            print(f"{name:<12} {holds}")
        return 0
    plugins = _plugins(args.plugin)
    try:
        page = skills.render(args.name, REGISTRY.extended(plugins))
    except skills.SkillError as error:
        raise _UsageError(str(error)) from error
    print(page, end="")
    return 0


def _init_skills(args: argparse.Namespace) -> int:
    from asql import skills

    try:
        path = skills.install_stub(args.dir, force=args.force)
    except skills.StubEdited as error:
        raise _UsageError(
            f"{error} exists and was edited; pass --force to replace it"
        ) from error
    except OSError as error:
        where = error.filename or args.dir
        raise _UsageError(f"cannot write {where}: {error.strerror or error}") from error
    print(f"wrote {path}: it tells an agent to run `asql skill` first")
    return 0


def _plain(text: str) -> str:
    """Without sqlglot's terminal underlining."""
    return _ANSI_CODES.sub("", text)


def _read(name: str) -> str:
    if name == "-":
        return sys.stdin.read()
    try:
        return Path(name).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise _UsageError(f"cannot read {name}: it is not UTF-8 text") from error
    except OSError as error:
        raise _UsageError(f"cannot read {name}: {error.strerror or error}") from error


def _schema(name: str | None) -> Schema | None:
    if name is None:
        return None
    import yaml

    from asql.schema import Schema

    path = Path(name)
    try:
        if path.suffix.lower() == ".json":
            return Schema.from_dict(json.loads(path.read_text(encoding="utf-8")))
        return Schema.from_yaml(path)
    except OSError as error:
        raise _UsageError(
            f"cannot read schema {name}: {error.strerror or error}"
        ) from error
    except UnicodeDecodeError as error:
        raise _UsageError(f"cannot read schema {name}: not UTF-8 text") from error
    except (yaml.YAMLError, ValueError) as error:
        # A parser's message spans lines; the first says what and where.
        first = " ".join(str(error).split("\n")[0].split())
        raise _UsageError(f"cannot read schema {name}: {first}") from error
    except (KeyError, TypeError, AttributeError) as error:
        raise _UsageError(
            f"cannot read schema {name}: not in the form of a schema "
            "(tables with their columns, and relationships)"
        ) from error


def _plugins(names: list[str]) -> list[Plugin]:
    """The plugins named, loaded and checked against the language's own."""
    from asql.plugins import load_all
    from asql.stdlib import REGISTRY

    try:
        plugins = load_all(names)
        REGISTRY.extended(plugins)
    except ValueError as error:
        raise _UsageError(str(error)) from error
    return plugins


def _dialect(name: str) -> str:
    from sqlglot.dialects.dialect import Dialect

    from asql.transpile import _WRITE_ALIASES

    name = _WRITE_ALIASES.get(name.lower(), name)
    try:
        Dialect.get_or_raise(name)
    except ValueError as error:
        raise _UsageError(
            f"unknown dialect {name!r} for --to: use duckdb, postgres, bigquery, "
            "snowflake or another dialect sqlglot knows"
        ) from error
    return name


if __name__ == "__main__":
    raise SystemExit(main())
