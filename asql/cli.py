"""The `asql` command.

    asql compile [FILE|-] --to DIALECT   print the SQL for an ASQL query
    asql check   [FILE|-] --to DIALECT   say whether it compiles, print no SQL
    asql skill   [NAME] [--list]         print the language guide for an AI agent
    asql init skills [--dir DIR]         install the pointer to that guide

`compile`, `check` and `skill` read `asql.config.yaml` (found in the working
directory or one above it, as `ASQLConfig.load()` finds it; `--config FILE`
names one, `--no-config` reads none): its `plugins` are loaded before those
given with `--plugin`, its `compile:` settings apply, and its `dialect` is
the target when there is no `--to`.

Warnings and errors go to stderr in their text form (`error[CODE]: ...` with
`Fix:`, `At:` and `Docs:` lines when the diagnostic has a code); an error is
followed by a `Guide:` line that names `asql skill`. With `--json`
anywhere on the command line, `compile` and `check` print one JSON object on
stdout instead and nothing on stderr, whatever happens: a mistyped option
included.

Exit status, for every command:

- 0: done (for `compile` and `check`: the query compiles, warnings or not);
- 1: the query does not compile (an empty query included);
- 2: the command could not be run as given: an unknown command, option,
  dialect, plugin or page, or a schema, plugin, config or query file that
  cannot be read, a schema or plugin that cannot be loaded, a config file
  with an unknown key or a refused value, a path that cannot be written;
- 70: a fault inside ASQL. One line says so; `--debug` (or `ASQL_DEBUG=1`)
  adds the traceback.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback
import typing as t
from pathlib import Path

import sqlglot.errors

from asql.core.settings import SettingError
from asql.errors import ASQLError, ASQLSyntaxError

if t.TYPE_CHECKING:
    from asql.config import ASQLConfig
    from asql.core import Plugin
    from asql.schema import Schema

# What the text of a query can get wrong. Any other exception from the
# compiler (a bare ValueError from inside a pass, say) is a fault in ASQL and
# is reported as one.
QUERY_ERRORS = (ASQLError, sqlglot.errors.SqlglotError, SettingError)
ISSUES_URL = "https://github.com/davefowler/asql/issues"
EXIT_QUERY, EXIT_USAGE, EXIT_INTERNAL = 1, 2, 70
_ANSI_CODES = re.compile(r"\x1b\[[0-9;]*m")
# The last line of a query error in its text form, laid out as the `Fix:`
# and `Docs:` lines above it are.
SKILL_HINT = "  Guide: `asql skill` prints the language on one page"


def main(argv: t.Sequence[str] | None = None) -> int:
    """Run the command; returns the exit status."""
    argv = list(sys.argv[1:] if argv is None else argv)
    # Known before the arguments are parsed, so that a mistake in them is
    # answered in the form that was asked for.
    command = next((word for word in argv if not word.startswith("-")), None)
    asked = argparse.Namespace(
        json="--json" in argv and command in ("compile", "check"),
        sql=command == "compile",
        debug="--debug" in argv or bool(os.environ.get("ASQL_DEBUG")),
    )
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        if not getattr(args, "run", None):
            raise _UsageError("a command is required", parser.format_help())
        return t.cast(int, args.run(args))
    except _UsageError as error:
        if asked.json:
            print(json.dumps(_report(asked, ok=False, error=str(error)), indent=2))
        else:
            print(f"{error.usage}asql: error: {error}", file=sys.stderr)
        return EXIT_USAGE
    except Exception as error:  # noqa: BLE001 - the last line of defence
        said = (
            f"internal error ({type(error).__name__}: {_plain(str(error))}): this "
            f"is a fault in ASQL, not in the query; please report it at {ISSUES_URL}"
        )
        if asked.debug:
            traceback.print_exc(file=sys.stderr)
        elif not asked.json:
            said += " (run again with --debug for the traceback)"
        if asked.json:
            print(json.dumps(_report(asked, ok=False, error=said), indent=2))
        else:
            print(f"asql: {said}", file=sys.stderr)
        return EXIT_INTERNAL


class _UsageError(Exception):
    """The command cannot be run as given (exit status 2)."""

    def __init__(self, message: str, usage: str = "") -> None:
        super().__init__(message)
        self.usage = usage


class _Parser(argparse.ArgumentParser):
    """argparse, reporting a mistake to `main` and not exiting on its own:
    `main` answers it as text or, with `--json`, as the JSON object."""

    def error(self, message: str) -> t.NoReturn:
        raise _UsageError(message, self.format_usage())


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
    parser = _Parser(
        prog="asql",
        description="ASQL: SQL written in pipeline order, compiled to SQL.",
    )
    _debug_argument(parser)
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
    _debug_argument(skill)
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
        default=None,
        metavar="DIALECT",
        help="target SQL dialect: postgres, bigquery, snowflake, ... (default: "
        "the config file's `dialect`, else duckdb)",
    )
    command.add_argument(
        "--schema",
        metavar="FILE",
        help="tables, columns and relationships: an asql_schema.yml file, or "
        "JSON in the form asql.compile(schema=...) takes",
    )
    _plugin_argument(command)
    _debug_argument(command)
    command.add_argument(
        "--json",
        action="store_true",
        help="print one JSON object, whatever happens: ok, diagnostics, sql "
        "(compile only), and error (with diagnostic, when it has a code) when "
        "the query does not compile or the command cannot run",
    )


def _debug_argument(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--debug",
        action="store_true",
        default=argparse.SUPPRESS,
        help="show the traceback of a fault inside ASQL (also: ASQL_DEBUG=1)",
    )


def _plugin_argument(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--plugin",
        action="append",
        default=[],
        metavar="NAME",
        help="a plugin to load: a .asql file of definitions, module:attribute, "
        "or an installed plugin's name (repeatable); added to the config file's",
    )
    config = command.add_mutually_exclusive_group()
    config.add_argument(
        "--config",
        metavar="FILE",
        help="the config file (default: asql.config.yaml in the working "
        "directory or one above it, when there is one)",
    )
    config.add_argument("--no-config", action="store_true", help="read no config file")


def _config(args: argparse.Namespace) -> ASQLConfig | None:
    """The config file in force, or None: the one named, else the one
    `ASQLConfig.load()` finds from the working directory."""
    import yaml

    from asql.config import ASQLConfig

    if args.no_config:
        return None
    path = Path(args.config) if args.config else ASQLConfig._find_config_file()
    if path is None:
        return None
    try:
        # Read here, so that a file that cannot be read is told apart from
        # one whose contents are refused.
        path.read_bytes().decode("utf-8")
        return ASQLConfig.load(path)
    except OSError as error:
        why = str(error.strerror or error)
    except UnicodeDecodeError:
        why = "it is not UTF-8 text"
    except (yaml.YAMLError, json.JSONDecodeError) as error:
        why = " ".join(str(error).split("\n")[0].split())
    except ValueError as error:
        # An unknown key or preset: the message names the file already.
        text = str(error)
        raise _UsageError(text if str(path) in text else f"{path}: {text}") from error
    raise _UsageError(f"cannot read config {path}: {why}")


def _settings(config: ASQLConfig | None) -> dict[str, t.Any]:
    """The config file's `compile:` section, checked."""
    if config is None:
        return {}
    try:
        return config.compile_kwargs()
    except ValueError as error:
        raise _UsageError(str(error)) from error


def _compile(args: argparse.Namespace) -> int:
    import asql

    source = _read(args.file)
    schema = _schema(args.schema)
    config = _config(args)
    plugins = _plugins(args.plugin, config)
    settings = _settings(config)
    target = _dialect(args.to, config)
    try:
        result = asql.compile(
            source,
            write=target,
            pretty=args.pretty,
            schema=schema,
            plugins=plugins,
            **settings,
        )
        if not result.sql:
            # `SET` or `def` lines and no statement: no SQL to print or check.
            from asql.stdlib.diagnostics.syntax import EMPTY_QUERY

            raise ASQLSyntaxError.from_code(EMPTY_QUERY)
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
        print(SKILL_HINT, file=sys.stderr)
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
    plugins = _plugins(args.plugin, _config(args))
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
    try:
        if name == "-":
            # Bytes, so that text that is not UTF-8 is refused here and not
            # by the stream, wherever it is first read.
            stream = getattr(sys.stdin, "buffer", None)
            return stream.read().decode("utf-8") if stream else sys.stdin.read()
        return Path(name).read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        what = "standard input" if name == "-" else name
        raise _UsageError(f"cannot read {what}: it is not UTF-8 text") from error
    except OSError as error:
        raise _UsageError(f"cannot read {name}: {error.strerror or error}") from error


def _schema(name: str | None) -> Schema | None:
    if name is None:
        return None
    import yaml

    from asql.schema import Schema, SchemaError

    try:
        if Path(name).suffix.lower() != ".json":
            return Schema.from_yaml(name)
        return Schema.from_dict(json.loads(Path(name).read_bytes().decode("utf-8")))
    except OSError as error:
        why = str(error.strerror or error)
    except UnicodeDecodeError:
        why = "it is not UTF-8 text"
    except SchemaError as error:
        why = str(error)
    except (yaml.YAMLError, json.JSONDecodeError) as error:
        # A parser's message spans lines; the first says what and where.
        why = " ".join(str(error).split("\n")[0].split())
    raise _UsageError(f"cannot read schema {name}: {why}")


def _plugins(names: list[str], config: ASQLConfig | None = None) -> list[Plugin]:
    """The plugins named, the config file's first: loaded, checked against
    the language's own, and their `def` statements parsed, so that nothing
    about a plugin is left to go wrong while the query is compiled."""
    from asql.dialect import ASQL
    from asql.plugins import load

    # A relative `.asql` path in the config file is relative to that file.
    base = config.path.parent if config is not None and config.path else None
    listed = [(name, base) for name in (config.plugins if config else [])]
    plugins: list[Plugin] = []
    for name, relative_to in [*listed, *((name, None) for name in names)]:
        try:
            try:
                plugin = load(name, relative_to)
            except (OSError, ValueError):
                raise
            except Exception as error:  # noqa: BLE001 - a plugin is the user's code
                raise ValueError(f"{type(error).__name__}: {error}") from error
            # Registering it and parsing its `def` statements raises one of
            # these for a plugin that is wrong; anything else is ASQL's fault.
            ASQL.with_plugins([*plugins, plugin])
        except OSError as error:
            raise _UsageError(
                f"cannot load plugin {name}: {error.strerror or error}"
            ) from error
        except (
            ValueError,
            sqlglot.errors.SqlglotError,
            ASQLError,
            ImportError,
        ) as error:
            # The first line: a coded error's Fix and Docs lines are about
            # queries, and a parser's message underlines text over two lines.
            first = _plain(str(error)).split("\n")[0].strip()
            text = first or type(error).__name__
            if name not in text:
                text = f"cannot load plugin {name}: {text}"
            raise _UsageError(text) from error
        plugins.append(plugin)
    return plugins


def _dialect(name: str | None, config: ASQLConfig | None = None) -> str:
    from sqlglot.dialects.dialect import Dialect

    from asql.transpile import _WRITE_ALIASES

    source = "--to"
    if name is None:
        # The file's own choice, not the default of a file that makes none.
        if config is not None and "dialect" in config.given:
            name, source = str(config.dialect), f"`dialect` in {config.path}"
        else:
            name = "duckdb"
    name = _WRITE_ALIASES.get(name.lower(), name)
    try:
        if not name.strip():
            raise ValueError("no dialect named")
        Dialect.get_or_raise(name)
    except ValueError as error:
        raise _UsageError(
            f"unknown dialect {name!r} for {source}: use duckdb, postgres, "
            "bigquery, snowflake or another dialect sqlglot knows"
        ) from error
    return name


if __name__ == "__main__":
    raise SystemExit(main())
