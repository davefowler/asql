"""What the test modules share: compiling, comparing SQL by its tree, running
it on DuckDB, calling the playground's HTTP endpoints, and the docs site
(its nav and one build of it).

The helpers are plain functions (`from tests.conftest import compile_`); `db`
and `site` are fixtures. The collection hook at the end fails a run that has a module
which skips itself whatever the environment: such a module tests nothing and
says so only in a summary line nobody reads.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import typing as t
from pathlib import Path

import pytest
import sqlglot
import yaml

import asql

Row = tuple[t.Any, ...]


def compile_(query: str, write: str = "duckdb", **settings: t.Any) -> str:
    """The first statement `query` compiles to."""
    return asql.transpile(query, write=write, **settings)[0]


def compile_one(query: str, write: str = "duckdb", **settings: t.Any) -> str:
    """The one statement `query` compiles to; more than one is a failure."""
    (sql,) = asql.transpile(query, write=write, **settings)
    return sql


def tree(sql: str, dialect: str = "duckdb") -> sqlglot.exp.Expr:
    return sqlglot.parse_one(sql, read=dialect)


def same_sql(left: str, right: str, dialect: str = "duckdb") -> bool:
    """Two SQL texts that parse to the same tree."""
    return tree(left, dialect) == tree(right, dialect)


def run(sql: str, setup: str) -> list[Row]:
    """The rows `sql` returns on a fresh DuckDB seeded by `setup`."""
    import duckdb

    con = duckdb.connect()
    try:
        con.execute(setup)
        return con.execute(sql).fetchall()
    finally:
        con.close()


def rows(query: str, setup: str, **settings: t.Any) -> list[Row]:
    """The rows an ASQL `query` returns on a fresh DuckDB seeded by `setup`,
    in the order the database gave them."""
    return run(compile_(query, **settings), setup)


def unordered(result: t.Iterable[Row]) -> list[Row]:
    """Rows as a multiset: for a query that does not order its result."""
    return sorted(result, key=repr)


@pytest.fixture
def db() -> t.Iterator[t.Any]:
    """DuckDB with three users and four orders."""
    import duckdb

    con = duckdb.connect()
    con.execute(
        """
        create table users(id int, name text, region text, signup_date date);
        create table orders(
            id int, user_id int, amount int, status text, created_at timestamp
        );
        insert into users values
            (1, 'a', 'east', '2024-01-05'), (2, 'b', 'west', '2024-03-10'),
            (3, 'c', 'north', '2024-03-11');
        insert into orders values
            (1, 1, 10, 'paid', '2024-01-10'), (2, 1, 20, 'paid', '2024-03-02'),
            (3, 2, 5, 'open', '2024-03-20'), (4, 2, 7, 'paid', '2024-05-01');
        """
    )
    yield con
    con.close()


def db_rows(db: t.Any, query: str, **settings: t.Any) -> list[Row]:
    """What `query` returns on the `db` fixture, as a multiset."""
    return unordered(db.execute(compile_one(query, **settings)).fetchall())


# The playground over HTTP -----------------------------------------------------


def call(method: str, path: str, body: t.Any = None) -> tuple[int, t.Any]:
    """One request through the playground's ASGI app: (status, decoded JSON
    body). Routing, JSON decoding and the error handler are the real ones."""
    from asql.playground import app

    payload = b"" if body is None else json.dumps(body).encode()
    sent: list[dict[str, t.Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("test", 1),
        "server": ("test", 80),
    }

    async def receive() -> dict[str, t.Any]:
        return {"type": "http.request", "body": payload, "more_body": False}

    async def send(message: dict[str, t.Any]) -> None:
        sent.append(message)

    try:
        asyncio.run(app(scope, receive, send))
    except Exception:
        # Starlette answers 500 and then re-raises for the server's log.
        if not sent:
            raise
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    raw_answer = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    return status, json.loads(raw_answer)


def post(path: str, body: t.Any) -> t.Any:
    status, data = call("POST", path, body)
    assert status == 200, data
    return data


def get(path: str) -> t.Any:
    status, data = call("GET", path)
    assert status == 200, data
    return data


# The docs site ---------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SITE_URL = "https://analyticsql.com/"


def mkdocs_config() -> dict[str, t.Any]:
    """`mkdocs.yml`, read without importing the Markdown extensions it names."""

    class Loader(yaml.SafeLoader):
        pass

    Loader.add_multi_constructor("tag:yaml.org,2002:python/", lambda *_: None)
    config: dict[str, t.Any] = yaml.load(  # noqa: S506
        (ROOT / "mkdocs.yml").read_text(), Loader=Loader
    )
    return config


def docs_nav() -> list[str]:
    """The pages of the nav, in order, as paths under `docs/`."""

    def pages(nav: list[t.Any]) -> list[str]:
        found: list[str] = []
        for item in nav:
            value = next(iter(item.values())) if isinstance(item, dict) else item
            found.extend(pages(value) if isinstance(value, list) else [value])
        return found

    return pages(mkdocs_config()["nav"])


@pytest.fixture(scope="session")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The docs site, built once for the run."""
    pytest.importorskip("mkdocs")
    out = tmp_path_factory.mktemp("site")
    subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--quiet", "-d", str(out)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return out


# A module that skips itself --------------------------------------------------

_SKIPPED_MODULES: list[str] = []


def pytest_collectreport(report: pytest.CollectReport) -> None:
    if report.skipped and report.nodeid.endswith(".py"):
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else ""
        _SKIPPED_MODULES.append(f"{report.nodeid}: {reason}")


def pytest_sessionstart(session: pytest.Session) -> None:
    """A PostgreSQL that was asked for and cannot be reached is a failure:
    every test that needs it would skip, and the run would look green."""
    import os

    from asql.testing.executors import EXECUTORS

    if not os.environ.get("ASQL_TEST_POSTGRES_URL"):
        return
    try:
        EXECUTORS["postgres"]().teardown()
    except Exception as error:
        raise pytest.UsageError(
            "ASQL_TEST_POSTGRES_URL is set and the server cannot be used: "
            f"{type(error).__name__}: {error}"
        ) from error


def _skips_by_mark(module: pytest.Module) -> str | None:
    """Why `pytestmark` skips all of `module` in this run, if it does."""
    for mark in module.own_markers:
        if mark.name == "skip" or (
            mark.name == "skipif"
            and any(not isinstance(arg, str) and arg for arg in mark.args)
        ):
            return str(mark.kwargs.get("reason", mark.name))
    return None


def pytest_collection_finish(session: pytest.Session) -> None:
    """A module that skips whole (`pytest.skip(allow_module_level=True)`,
    `pytest.importorskip`, `pytestmark = pytest.mark.skip` or a `skipif` that
    holds) is a failure: everything a test module imports is in the dev
    extra, so a module that skips whole is one that never runs."""
    modules = {item.getparent(pytest.Module) for item in session.items}
    for module in sorted(filter(None, modules), key=lambda each: each.nodeid):
        reason = _skips_by_mark(module)
        if reason:
            _SKIPPED_MODULES.append(f"{module.nodeid}: {reason}")
    if _SKIPPED_MODULES:
        skipped = "\n  ".join(_SKIPPED_MODULES)
        _SKIPPED_MODULES.clear()
        raise pytest.UsageError(
            f"test modules skipped themselves, so none of their tests ran:\n  {skipped}\n"
            "Install what they import (`just install`) or remove the skip."
        )
