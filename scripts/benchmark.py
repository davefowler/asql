"""Time what a host program pays for: importing asql, and compiling queries.

    uv run --all-extras --locked python scripts/benchmark.py [--rounds N]

Prints, in milliseconds:

- import: `import asql` in a fresh interpreter (best of five);
- first compile: the first `asql.transpile` after the import;
- steady state: the mean per query over the playground examples, compiled
  for DuckDB `--rounds` times, with and without a plugin;
- written back: the same queries written as ASQL and as the visual JSON, and
  their DuckDB SQL read and written as ASQL (a writer reads what it wrote
  where a step is written by its spelling: `asql.dialect.reads_back`);
- with_plugins: `ASQL.with_plugins([plugin])` the first time (the dialect is
  built) and after (it is looked up);
- plugin defs: the per-query cost of a plugin that carries `def` statements.

The numbers are for comparing one checkout with another on the same machine.
Nothing asserts on them.
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "asql" / "playground" / "examples" / "asql"


def _fresh(code: str) -> float:
    """Best of five runs of `code` in a new interpreter; it prints seconds."""
    runs = [
        float(
            subprocess.run(
                [sys.executable, "-c", code],
                check=True,
                capture_output=True,
                text=True,
                cwd=ROOT,
            ).stdout
        )
        for _ in range(5)
    ]
    return min(runs) * 1000


def _queries() -> list[str]:
    queries: list[str] = []
    for path in sorted(EXAMPLES.glob("*.json")):
        data = json.loads(path.read_text())
        entries = data if isinstance(data, list) else data.get("examples", [])
        for entry in entries:
            query = (
                entry.get("asql") or entry.get("query")
                if isinstance(entry, dict)
                else None
            )
            if isinstance(query, str):
                queries.append(query)
    return queries


def _compilable(queries: list[str], **kwargs: object) -> list[str]:
    import asql
    from asql.errors import ASQLError

    kept = []
    for query in queries:
        try:
            asql.transpile(query, **kwargs)  # type: ignore[arg-type]
        except ASQLError:  # an example that needs a schema; a crash is not one
            continue
        kept.append(query)
    return kept


def _steady(queries: list[str], rounds: int, **kwargs: object) -> float:
    import asql

    per_round = []
    for _ in range(rounds):
        started = time.perf_counter()
        for query in queries:
            asql.transpile(query, **kwargs)  # type: ignore[arg-type]
        per_round.append((time.perf_counter() - started) / len(queries))
    return statistics.median(per_round) * 1000


def _from_sql(queries: list[str], rounds: int) -> float:
    """The DuckDB SQL of `queries`, read as SQL and written as ASQL."""
    import sqlglot

    import asql
    from asql.errors import ASQLError

    statements = []
    for query in queries:
        for sql in asql.transpile(query, infer_join_keys=True):
            try:
                sqlglot.transpile(sql, read="duckdb", write="asql")
            except ASQLError:  # SQL that ASQL has no spelling for
                continue
            statements.append(sql)
    per_round = []
    for _ in range(rounds):
        started = time.perf_counter()
        for sql in statements:
            sqlglot.transpile(sql, read="duckdb", write="asql")
        per_round.append((time.perf_counter() - started) / len(statements))
    return statistics.median(per_round) * 1000


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rounds", type=int, default=5)
    rounds = parser.parse_args().rounds

    print(
        f"import asql                  {_fresh('import time; s = time.perf_counter(); import asql; print(time.perf_counter() - s)'):8.1f} ms"
    )
    first = (
        "import time, asql; s = time.perf_counter(); "
        "asql.transpile('from users where active'); print(time.perf_counter() - s)"
    )
    print(f"first compile                {_fresh(first):8.1f} ms")
    first_plugin = (
        "import time, asql; p = asql.Plugin('b'); p.macro('half(a)', 'a / 2'); "
        "s = time.perf_counter(); asql.ASQL.with_plugins([p]); "
        "print(time.perf_counter() - s)"
    )
    print(f"with_plugins, first call     {_fresh(first_plugin):8.1f} ms")

    import asql

    queries = _compilable(_queries(), infer_join_keys=True)
    plain = _steady(queries, rounds, infer_join_keys=True)
    print(f"steady state, {len(queries)} queries     {plain:8.3f} ms/query")
    for write in ("asql", "visual_asql"):
        written = _steady(queries, rounds, infer_join_keys=True, write=write)
        print(f"written as {write:<18} {written:8.3f} ms/query")
    print(f"SQL written as asql          {_from_sql(queries, rounds):8.3f} ms/query")

    plugin = asql.Plugin("bench")
    plugin.macro("half(a)", "a / 2")
    asql.ASQL.with_plugins([plugin])
    started = time.perf_counter()
    for _ in range(1000):
        asql.ASQL.with_plugins([plugin])
    print(
        f"with_plugins, later calls    {(time.perf_counter() - started):8.3f} ms/call"
    )
    with_plugin = _steady(queries, rounds, infer_join_keys=True, plugins=[plugin])
    print(f"steady state, one plugin     {with_plugin:8.3f} ms/query")

    defs = asql.Plugin("bench_defs")
    defs.define(
        "\n".join(f"def f{i}(a, b) = (a - b) / nullif(a, 0)" for i in range(20))
    )
    with_defs = _steady(queries, rounds, infer_join_keys=True, plugins=[defs])
    print(f"steady state, 20 plugin defs {with_defs:8.3f} ms/query")


if __name__ == "__main__":
    main()
