"""The seeded dataset the scenarios run on.

One YAML file per dataset (`evals/datasets/<name>.yml`) holds the tables, their
rows and the relationships. From it come the DuckDB database a query is graded
on, the `schema.yml` an agent passes to `asql --schema`, and the description
of the tables that goes in the agent's prompt.
"""

from __future__ import annotations

import functools
import typing as t
from dataclasses import dataclass
from pathlib import Path

import yaml

if t.TYPE_CHECKING:
    import duckdb

    from asql.schema import Schema

DATASETS_DIR = Path(__file__).parent / "datasets"
_TYPES = {"INTEGER", "BIGINT", "DOUBLE", "VARCHAR", "DATE", "TIMESTAMP", "BOOLEAN"}


class DatasetError(ValueError):
    """A dataset file that cannot be used."""


@dataclass(frozen=True)
class ColumnSpec:
    name: str
    type: str
    note: str = ""


@dataclass(frozen=True)
class TableSpec:
    name: str
    note: str
    columns: tuple[ColumnSpec, ...]
    rows: tuple[tuple[t.Any, ...], ...]


@dataclass(frozen=True)
class Dataset:
    name: str
    tables: tuple[TableSpec, ...]
    relationships: tuple[tuple[str, str], ...]

    def connect(
        self, memory: str = "1GB", rows: bool = True
    ) -> duckdb.DuckDBPyConnection:
        """A new in-memory DuckDB database holding the tables and rows.

        With `rows=False` the tables are there and empty: what a query can be
        checked against without showing it any data.

        Queries run on it are an agent's, inside this process: once seeded,
        the database cannot read or write files, attach anything, spill to
        disk past its memory limit, or have a setting changed.
        """
        import duckdb

        connection = duckdb.connect(":memory:")
        connection.execute(f"SET memory_limit = '{memory}'")
        # No temp directory: what does not fit in memory fails, not spills.
        connection.execute("SET temp_directory = ''")
        connection.execute("SET max_temp_directory_size = '0MB'")
        for table in self.tables:
            columns = ", ".join(f'"{c.name}" {c.type}' for c in table.columns)
            connection.execute(f'CREATE TABLE "{table.name}" ({columns})')
            for row in table.rows if rows else ():
                values = ", ".join(
                    _literal(value, column.type)
                    for value, column in zip(row, table.columns, strict=True)
                )
                connection.execute(f'INSERT INTO "{table.name}" VALUES ({values})')
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
        return connection

    def schema_dict(self) -> dict[str, t.Any]:
        """The tables and relationships in the `asql_schema.yml` form."""
        return {
            "tables": {
                table.name: {"columns": [c.name for c in table.columns]}
                for table in self.tables
            },
            "relationships": [
                {"from": source, "to": target} for source, target in self.relationships
            ],
        }

    def schema_yaml(self) -> str:
        return yaml.safe_dump(self.schema_dict(), sort_keys=False)

    def schema(self) -> Schema:
        """The schema as `asql --schema schema.yml` reads it."""
        import tempfile

        from asql.schema import Schema

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "schema.yml"
            path.write_text(self.schema_yaml())
            return Schema.from_yaml(path)

    def describe(self) -> str:
        """The tables as text for a prompt: columns, types, notes, no rows."""
        lines: list[str] = []
        for table in self.tables:
            lines.append(f"{table.name}: {table.note}".rstrip(": "))
            for column in table.columns:
                note = f"  -- {column.note}" if column.note else ""
                lines.append(f"  {column.name} {column.type}{note}")
            lines.append("")
        lines.append("Relationships (many to one):")
        lines.extend(f"  {source} -> {target}" for source, target in self.relationships)
        return "\n".join(lines)


def _literal(value: t.Any, type_: str) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, dict):
        days = value.get("days_ago")
        if set(value) != {"days_ago"} or not isinstance(days, int):
            raise DatasetError(f"a relative date is {{days_ago: N}}, got {value!r}")
        day = f"(CURRENT_DATE - INTERVAL {days} DAY)"
        if type_ == "TIMESTAMP":
            return f"CAST({day} + INTERVAL 12 HOUR AS TIMESTAMP)"
        return f"CAST({day} AS DATE)"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value).replace("'", "''")
    return f"CAST('{text}' AS {type_})"


@functools.cache
def load_dataset(name: str) -> Dataset:
    path = DATASETS_DIR / f"{name}.yml"
    if not path.exists():
        known = sorted(p.stem for p in DATASETS_DIR.glob("*.yml"))
        raise DatasetError(f"no dataset named {name!r}; there is {', '.join(known)}")
    data = yaml.safe_load(path.read_text())
    tables: list[TableSpec] = []
    for table_name, spec in data["tables"].items():
        columns = tuple(
            ColumnSpec(c["name"], c["type"], c.get("note", "")) for c in spec["columns"]
        )
        for column in columns:
            if column.type not in _TYPES:
                raise DatasetError(
                    f"{name}: {table_name}.{column.name} has type {column.type}; "
                    f"use one of {', '.join(sorted(_TYPES))}"
                )
        rows = tuple(tuple(row) for row in spec.get("rows", []))
        for row in rows:
            if len(row) != len(columns):
                raise DatasetError(
                    f"{name}: a row of {table_name} has {len(row)} values for "
                    f"{len(columns)} columns: {row!r}"
                )
        tables.append(TableSpec(table_name, spec.get("note", ""), columns, rows))
    names = {
        f"{table.name}.{column.name}" for table in tables for column in table.columns
    }
    relationships: list[tuple[str, str]] = []
    for relationship in data.get("relationships", []):
        source, target = relationship["from"], relationship["to"]
        for end in (source, target):
            if end not in names:
                raise DatasetError(f"{name}: relationship names {end}, not a column")
        relationships.append((source, target))
    return Dataset(data.get("name", name), tuple(tables), tuple(relationships))
