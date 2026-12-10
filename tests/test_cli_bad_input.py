"""Whatever the `asql` command is given, it answers; it never shows a traceback.

One table of bad inputs, for every argument and for standard input, run on
every subcommand that takes the argument, in text form and with `--json`:

- exit status 2 when the command cannot run as given, 1 when the query does
  not compile, 70 for a fault inside ASQL;
- text form: nothing on stdout, and on stderr a last line `asql: error: ...`
  (exit 2) or the error (exit 1);
- `--json`: exactly one JSON object on stdout and nothing on stderr.
"""

from __future__ import annotations

import io
import json
import os
import sys
import typing as t
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

from asql.cli import main

from .schema_shapes import MALFORMED

QUERY = "from users where active"
COMPILES = ("compile", "check")


@dataclass
class Case:
    """One bad input. `make(tmp_path)` returns the arguments that follow the
    command; `stdin` is what standard input holds (the query, by default)."""

    name: str
    commands: tuple[str, ...]
    make: t.Callable[[Path], list[str]]
    exit: int = 2
    word: str = ""
    stdin: bytes = QUERY.encode()
    query_from_stdin: bool = field(default=True)


def _file(tmp_path: Path, name: str, content: bytes | None, mode: int | None = None):
    path = tmp_path / name
    if content is not None:
        path.write_bytes(content)
    if mode is not None:
        path.chmod(mode)
    return str(path)


def _schema_file(form: str, data: t.Any) -> t.Callable[[Path], str]:
    text = json.dumps(data) if form == "json" else yaml.safe_dump(data)
    return lambda tmp: _file(tmp, f"shape.{form}", text.encode())


def _directory(tmp_path: Path, name: str) -> str:
    (tmp_path / name).mkdir()
    return str(tmp_path / name)


def _module(tmp_path: Path, name: str, source: str) -> str:
    (tmp_path / f"{name}.py").write_text(source)
    return name


def _argument(option: str, commands: tuple[str, ...], kinds: dict[str, t.Any]):
    """Cases for an option that takes a file: each kind of bad file."""
    return [
        Case(
            f"{option} {kind}",
            commands,
            _after(option, make),
            word=word,
        )
        for kind, (make, word) in kinds.items()
    ]


def _after(option: str, make: t.Any) -> t.Any:
    return lambda tmp: [option, make(tmp)]


CASES: list[Case] = [
    # -- the query: FILE -------------------------------------------------------
    *[
        Case(f"FILE {kind}", COMPILES, make, exit=status, word=word, stdin=b"")
        for kind, make, status, word in [
            ("missing", lambda t: [_file(t, "no.asql", None)], 2, "no.asql"),
            ("a directory", lambda t: [_directory(t, "d.asql")], 2, "d.asql"),
            ("unreadable", lambda t: [_file(t, "x.asql", b"from t", 0)], 2, "x.asql"),
            ("not UTF-8", lambda t: [_file(t, "b.asql", b"\xff\xfe")], 2, "UTF-8"),
            ("empty", lambda t: [_file(t, "e.asql", b"")], 1, "empty"),
            ("only a comment", lambda t: [_file(t, "c.asql", b"-- x\n")], 1, "empty"),
            ("malformed", lambda t: [_file(t, "m.asql", b"from t where")], 1, ""),
            (
                "a bad SET value",
                lambda t: [_file(t, "s.asql", b"SET week_start = 'tuesday';\nfrom t")],
                1,
                "week_start",
            ),
            (
                "an unknown warning ignored",
                lambda t: [
                    _file(t, "i.asql", b"SET ignore_diagnostics = 'WARN-NOPE';\nfrom t")
                ],
                1,
                "WARN-NOPE",
            ),
            (
                "a number that is not whole",
                lambda t: [
                    _file(t, "r.asql", b"from employees recurse(manager_id, 2.5)")
                ],
                1,
                "number",
            ),
        ]
    ],
    # -- the query: standard input ---------------------------------------------
    Case("stdin not UTF-8", COMPILES, lambda t: ["-"], word="UTF-8", stdin=b"\xff\xfe"),
    Case("stdin not UTF-8, no FILE", COMPILES, lambda t: [], stdin=b"\xff"),
    Case("stdin empty", COMPILES, lambda t: ["-"], exit=1, word="empty", stdin=b""),
    Case("stdin malformed", COMPILES, lambda t: [], exit=1, stdin=b"from t where"),
    # -- --schema --------------------------------------------------------------
    *_argument(
        "--schema",
        COMPILES,
        {
            "missing": (lambda t: _file(t, "no.yml", None), "no.yml"),
            "a directory": (lambda t: _directory(t, "d.yml"), "d.yml"),
            "unreadable": (lambda t: _file(t, "x.yml", b"tables: {}", 0), "x.yml"),
            "unreadable JSON": (lambda t: _file(t, "x.json", b"{}", 0), "x.json"),
            "not UTF-8": (lambda t: _file(t, "b.yml", b"\xff\xfe"), "b.yml"),
            "not UTF-8 JSON": (lambda t: _file(t, "b.json", b"\xff\xfe"), "b.json"),
            "empty JSON": (lambda t: _file(t, "e.json", b""), "e.json"),
            "malformed YAML": (lambda t: _file(t, "m.yml", b"tables: ["), "m.yml"),
            "malformed JSON": (lambda t: _file(t, "m.json", b"{"), "m.json"),
            "a list": (lambda t: _file(t, "l.yml", b"- a\n- b\n"), "l.yml"),
            "a JSON list": (lambda t: _file(t, "l.json", b"[1]"), "l.json"),
            "a scalar": (lambda t: _file(t, "s.yml", b"just text\n"), "s.yml"),
            "tables a number": (lambda t: _file(t, "t.yml", b"tables: 5\n"), "tables"),
            "a table a number": (
                lambda t: _file(t, "u.yml", b"tables:\n  orders: 5\n"),
                "orders",
            ),
            "columns a number": (
                lambda t: _file(t, "c.json", b'{"tables": {"orders": {"columns": 5}}}'),
                "orders",
            ),
            "relationships text": (
                lambda t: _file(t, "r.yml", b"tables: {}\nrelationships: nope\n"),
                "relationships",
            ),
            "a relationship without its tables": (
                lambda t: _file(
                    t, "k.json", b'{"tables": {}, "relationships": [{"x": 1}]}'
                ),
                "relationship",
            ),
            "a YAML relationship without its ends": (
                lambda t: _file(t, "k.yml", b"relationships:\n  - from: 5\n"),
                "relationship",
            ),
            # The four of the third review: each was "a fault in ASQL".
            "YAML tables with nothing under it": (
                lambda t: _file(t, "n.yml", b"tables:\n"),
                "tables must be",
            ),
            "JSON tables null": (
                lambda t: _file(t, "n.json", b'{"tables": null}'),
                "tables must be",
            ),
            "JSON relationships null": (
                lambda t: _file(t, "o.json", b'{"tables": {}, "relationships": null}'),
                "relationships must be",
            ),
            "a column name a number": (
                lambda t: _file(
                    t, "p.json", b'{"tables": {"t": {"columns": [{"name": 5}]}}}'
                ),
                "tables.t.columns[0].name must be a string, got 5",
            ),
        },
    ),
    # Every malformed shape of a schema, as a JSON file and as a YAML one.
    *_argument(
        "--schema",
        ("check",),
        {
            f"{form} {name}": (_schema_file(form, data), f"{path} must be")
            for name, (data, path) in MALFORMED.items()
            for form in ("json", "yml")
            if not (form == "yml" and data is None)  # an empty YAML file is no tables
        },
    ),
    # -- --plugin --------------------------------------------------------------
    *_argument(
        "--plugin",
        (*COMPILES, "skill"),
        {
            "missing file": (lambda t: _file(t, "no.asql", None), "no.asql"),
            "a directory": (lambda t: _directory(t, "d.asql"), "d.asql"),
            "unreadable": (lambda t: _file(t, "x.asql", b"def f(a) = a", 0), "x.asql"),
            "not UTF-8": (lambda t: _file(t, "b.asql", b"\xff\xfe"), "b.asql"),
            "not def statements": (lambda t: _file(t, "q.asql", b"from users"), "def"),
            "a syntax error": (lambda t: _file(t, "s.asql", b"def f(x) = ("), "s"),
            "a definition that calls itself": (
                lambda t: _file(t, "r.asql", b"def f(x) = f(x)"),
                "f",
            ),
            "unknown name": (lambda t: "no_such_plugin", "no_such_plugin"),
            "module not found": (lambda t: "no_such_module_xyz:plugin", "no_such"),
            "module without the attribute": (lambda t: "json:plugin", "json:plugin"),
            "not a Plugin": (lambda t: "json:dumps", "json:dumps"),
            "module that raises on import": (
                lambda t: (
                    _module(t, "asql_bad_plugin_a", "raise RuntimeError('boom')")
                    + ":plugin"
                ),
                "boom",
            ),
            "factory that raises": (
                lambda t: (
                    _module(
                        t,
                        "asql_bad_plugin_b",
                        "def plugin():\n    raise KeyError('k')\n",
                    )
                    + ":plugin"
                ),
                "asql_bad_plugin_b",
            ),
            "a plugin that redefines the language": (
                lambda t: (
                    _module(
                        t,
                        "asql_bad_plugin_c",
                        "import asql\nplugin = asql.Plugin('c')\n"
                        "plugin.setting('week_start', 'monday')\n",
                    )
                    + ":plugin"
                ),
                "week_start",
            ),
        },
    ),
    # -- --to ------------------------------------------------------------------
    Case("--to unknown", COMPILES, lambda t: ["--to", "nodialect"], word="nodialect"),
    Case("--to empty", COMPILES, lambda t: ["--to", ""], word="--to"),
    Case(
        "--to with settings sqlglot refuses", COMPILES, lambda t: ["--to", "duckdb, x"]
    ),
    # -- the command line itself (argparse) ------------------------------------
    Case("unknown option", (*COMPILES, "skill"), lambda t: ["--bogus"], word="--bogus"),
    Case("option without its value", COMPILES, lambda t: ["--to"], word="--to"),
    Case("two query files", COMPILES, lambda t: ["a.asql", "b.asql"], word="b.asql"),
    Case("check --pretty", ("check",), lambda t: ["--pretty"], word="--pretty"),
    # -- skill, init -------------------------------------------------------------
    Case("skill unknown page", ("skill",), lambda t: ["nope"], word="nope"),
    Case("init without what", ("init",), lambda t: []),
    Case("init unknown", ("init",), lambda t: ["nope"], word="nope"),
    Case(
        "init skills --dir a file",
        ("init",),
        lambda t: ["skills", "--dir", _file(t, "f.txt", b"x")],
        word="f.txt",
    ),
    Case("no such command", ("frobnicate",), lambda t: [], word="frobnicate"),
]

PARAMS = [
    pytest.param(case, command, id=f"{command}: {case.name}")
    for case in CASES
    for command in case.commands
]


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delenv("ASQL_DEBUG", raising=False)

    def run(case: Case, command: str, *extra: str) -> tuple[int, str, str]:
        if "unreadable" in case.name and os.geteuid() == 0:
            pytest.skip("root reads every file")
        argv = [command, *case.make(tmp_path), *extra]
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(case.stdin)))
        try:
            status = main(argv)
        except SystemExit as stopped:  # only argparse's own --help may do this
            pytest.fail(f"SystemExit({stopped.code}) from {argv}")
        out, err = capsys.readouterr()
        assert "Traceback" not in out + err
        return status, out, err

    return run


@pytest.mark.parametrize(("case", "command"), PARAMS)
def test_text(case: Case, command: str, run) -> None:
    status, out, err = run(case, command)
    assert status == case.exit, err
    assert out == ""
    assert case.word in err
    last = err.strip().splitlines()[-1]
    if case.exit == 2:
        assert last.startswith("asql: error: "), err
    else:
        assert not err.startswith("asql: internal error")
        assert err.strip()


@pytest.mark.parametrize(
    ("case", "command"), [p for p in PARAMS if p.values[1] in COMPILES]
)
def test_json(case: Case, command: str, run) -> None:
    status, out, err = run(case, command, "--json")
    assert status == case.exit, out + err
    assert err == ""
    report = json.loads(out)  # one object, and nothing else
    assert report["ok"] is False
    assert isinstance(report["error"], str)
    assert report["error"]
    assert report["diagnostics"] == []
    assert case.word in report["error"] or case.word in json.dumps(report)
    assert ("sql" in report) == (command == "compile")
    assert set(report) <= {"ok", "sql", "diagnostics", "error", "diagnostic"}
    if "diagnostic" in report:
        assert report["diagnostic"]["code"].startswith("ERR-")


@pytest.mark.parametrize("query", ["SET week_start = 'tuesday';\nfrom t"])
def test_a_bad_set_value_has_a_code(query, tmp_path, capsys) -> None:
    path = _file(tmp_path, "q.asql", query.encode())
    assert main(["check", path, "--json"]) == 1
    diagnostic = json.loads(capsys.readouterr().out)["diagnostic"]
    assert diagnostic["code"] == "ERR-SETTING-VALUE"
    assert "'monday' or 'sunday'" in diagnostic["message"]
    assert diagnostic["span"]["line"] == 1


class TestInternalError:
    """A fault inside ASQL is said as one: one line, exit status 70, and the
    traceback only when asked for."""

    @pytest.fixture(autouse=True)
    def broken(self, monkeypatch):
        import asql

        def compile(*args, **kwargs):
            raise KeyError("a bug inside a pass")

        monkeypatch.setattr(asql, "compile", compile)
        monkeypatch.delenv("ASQL_DEBUG", raising=False)

    def test_text(self, tmp_path, capsys):
        assert main(["compile", _file(tmp_path, "q.asql", b"from t")]) == 70
        out, err = capsys.readouterr()
        assert out == ""
        (line,) = err.strip().splitlines()
        assert line.startswith("asql: internal error (KeyError: 'a bug inside a pass')")
        assert "github.com/davefowler/asql/issues" in line
        assert "--debug" in line

    def test_json(self, tmp_path, capsys):
        assert main(["check", _file(tmp_path, "q.asql", b"from t"), "--json"]) == 70
        out, err = capsys.readouterr()
        assert err == ""
        report = json.loads(out)
        assert report["ok"] is False
        assert report["error"].startswith("internal error (KeyError")

    @pytest.mark.parametrize("how", ["flag", "flag first", "environment"])
    def test_traceback_when_asked(self, how, tmp_path, capsys, monkeypatch):
        argv = ["compile", _file(tmp_path, "q.asql", b"from t")]
        if how == "flag":
            argv.append("--debug")
        elif how == "flag first":
            argv.insert(0, "--debug")
        else:
            monkeypatch.setenv("ASQL_DEBUG", "1")
        assert main(argv) == 70
        err = capsys.readouterr().err
        assert "Traceback (most recent call last)" in err
        assert "a bug inside a pass" in err
        assert err.strip().splitlines()[-1].startswith("asql: internal error")

    def test_a_value_error_from_the_compiler_is_internal_too(
        self, tmp_path, capsys, monkeypatch
    ):
        import asql

        def compile(*args, **kwargs):
            raise ValueError("not about the query")

        monkeypatch.setattr(asql, "compile", compile)
        assert main(["compile", _file(tmp_path, "q.asql", b"from t")]) == 70


def test_help_exits_0(capsys) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["compile", "--help"])
    assert stopped.value.code == 0
    assert "--schema" in capsys.readouterr().out
