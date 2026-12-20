"""The command the `sql` arm's agent runs: `sqlcheck query.sql`.

It is to plain SQL what the logged `asql check` is to ASQL: it says whether
the query would be accepted, and no more. The query is bound by DuckDB
against the dataset's tables with their column types and **no rows**, so a
syntax error, an unknown table or column and a type error are reported with
DuckDB's own message, and nothing about the data can be learned from it.

    sqlcheck query.sql        prints ok, or the error (exit 1)

The check stops after `SECONDS` seconds: with no rows a query is bound in
milliseconds, and one that is still running (a `range()` of a billion rows,
a recursion that never ends) is refused instead of holding the agent up. The
script the runner installs starts Python with `-P`, so a file in the agent's
directory named like a module (`evals/`, `duckdb.py`) is not imported.

Each call appends one line to the file named by `ASQL_EVAL_LOG`, in the form
`evals/shim.py` writes for `asql`. The dataset is named by
`ASQL_EVAL_DATASET`, which the runner sets.
"""

from __future__ import annotations

import os
import shlex
import sys
import threading
import typing as t
from pathlib import Path

from evals import shim

if t.TYPE_CHECKING:
    import duckdb

    from evals.dataset import Dataset

COMMAND = "sqlcheck"
DATASET_VARIABLE = "ASQL_EVAL_DATASET"
# DuckDB errors that mean "this is not a query the database accepts", as
# opposed to one that fails while it runs.
# How long a check may take.
SECONDS = 10.0
_STATIC_ERRORS = ("ParserException", "BinderException", "CatalogException")


class SqlRefused(ValueError):
    """The text is not one query, or DuckDB does not accept it."""


def single_query(text: str) -> str:
    """The text, when it is one query; `SqlRefused` saying what it is otherwise."""
    import duckdb

    try:
        statements = duckdb.extract_statements(text)
    except duckdb.Error as error:
        raise SqlRefused(str(error).strip()) from error
    # DuckDB splits `PIVOT ... ON col` without a list of values into a
    # statement that collects the values and the query itself; neither
    # carries text. That is still one query as written.
    expanded = len(statements) > 1 and not any(s.query for s in statements)
    if len(statements) != 1 and not expanded:
        raise SqlRefused(
            f"expected one query, found {len(statements)} statements; "
            "write a single SELECT (WITH ... is fine)"
        )
    kind = statements[-1].type.name
    if kind != "SELECT":
        raise SqlRefused(
            f"expected a query (SELECT ...), found {kind.replace('_', ' ')}"
        )
    return text.strip()


def is_static(error: duckdb.Error) -> bool:
    """Whether the checker would have shown this error: it needs no rows."""
    return type(error).__name__ in _STATIC_ERRORS


def check(text: str, dataset: Dataset, seconds: float = SECONDS) -> None:
    """Raise `SqlRefused` unless DuckDB accepts the query over empty tables
    within `seconds`."""
    import duckdb

    query = single_query(text)
    connection = dataset.connect(rows=False)
    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        connection.interrupt()

    timer = threading.Timer(seconds, stop)
    timer.start()
    try:
        connection.execute(query)
    except duckdb.Error as error:
        if timed_out.is_set():
            raise SqlRefused(
                f"the check did not finish in {seconds:g} seconds; with no "
                "rows in the tables, a query that takes this long makes its "
                "own rows"
            ) from error
        raise SqlRefused(str(error).strip()) from error
    finally:
        timer.cancel()
        connection.close()


def _inside_working_directory(name: str) -> bool:
    here = Path.cwd().resolve()
    return Path(name).resolve().is_relative_to(here)


def main(argv: t.Sequence[str] | None = None) -> int:
    from evals.dataset import DatasetError, load_dataset

    arguments = list(sys.argv[1:] if argv is None else argv)
    status, message = 0, "ok"
    if len(arguments) != 1 or arguments[0].startswith("-"):
        status, message = 2, f"usage: {COMMAND} FILE"
    elif not _inside_working_directory(arguments[0]):
        status, message = 2, f"{COMMAND} reads files in this directory only"
    else:
        try:
            text = Path(arguments[0]).read_text(errors="replace")
            check(text, load_dataset(os.environ.get(DATASET_VARIABLE, "")))
        except OSError as error:
            status, message = 2, f"cannot read {arguments[0]}: {error.strerror}"
        except DatasetError as error:
            status, message = 2, f"{COMMAND} is not set up: {error}"
        except SqlRefused as error:
            status, message = 1, f"error: {error}"
    print(message, file=sys.stdout if status == 0 else sys.stderr)
    shim.append_log(
        {
            "argv": arguments,
            "command": "check",
            "exit": status,
            "codes": [],
            "uncoded_error": shim.first_line(message) if status == 1 else None,
        }
    )
    return status


def install(directory: Path, repo_root: Path) -> Path:
    """Write the `sqlcheck` script into `directory` and return its path."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / COMMAND
    root, python = shlex.quote(str(repo_root)), shlex.quote(sys.executable)
    script.write_text(
        f'#!/bin/sh\nPYTHONPATH={root} exec {python} -P -m evals.sqlcheck "$@"\n'
    )
    script.chmod(0o755)
    return script


if __name__ == "__main__":
    raise SystemExit(main())
