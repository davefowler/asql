"""ASQL Schema System.

This module provides schema support for ASQL:
1. Column/Table metadata from databases or config files
2. Relationship mapping (explicit from config, inferred from conventions)
3. Schema loading from dbt schema.yml and asql_schema.yml

The schema enables smart join inference when only table names are provided.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pluralizer import Pluralizer

if TYPE_CHECKING:
    from asql.semantic import SemanticGraph

# The one inflector, built once: a table of rules (a port of JavaScript's
# `pluralize`) that imports in a few milliseconds. The package is typed, but
# its `__init__` has no return annotation.
_INFLECTOR = Pluralizer()  # type: ignore[no-untyped-call]

# Where the rules give a table name the wrong form, the right one, as
# (singular, plural); a word with the same form for both is written twice.
# This is the only place such corrections go.
_IRREGULAR: tuple[tuple[str, str], ...] = (
    # English has `datum`, but a table named `data` is keyed `data_id`.
    ("data", "data"),
    # Likewise, and no rule knows the word at all (`metadatum`).
    ("metadata", "metadata"),
    # The rules strip the s (`specie`); the word is its own plural.
    ("species", "species"),
    # The rules take a final s for a plural: `bia`, and `biase` from `biases`.
    ("bias", "biases"),
    # The same: `len`, `lense`.
    ("lens", "lenses"),
    # `axi`; and `axes` is read as the plural of `axe`.
    ("axis", "axes"),
    # `-ches` loses its e as in `matches`: `cach`.
    ("cache", "caches"),
    # A consonant before `-us` marks a singular (`status`, `bonus`), so these
    # plurals are left alone and pluralized again (`skuses`).
    ("sku", "skus"),
    ("cpu", "cpus"),
    ("gpu", "gpus"),
    # `-chies` is read as the plural of `-chie` (`techies`): `hierarchie`.
    ("hierarchy", "hierarchies"),
    # The rules give the Latin `viri`.
    ("virus", "viruses"),
    # The rules give the Greek `schemata`; a table of schemas is `schemas`.
    ("schema", "schemas"),
)
_SINGULARS: dict[str, str] = {
    **{form: one for one, many in _IRREGULAR for form in (one, many)},
    # Already singular (the rules give `basi`). Not a pair above: its plural
    # `bases` is far more often the plural of `base`, which the rules get right.
    "basis": "basis",
}
_PLURALS: dict[str, str] = {
    **{form: many for one, many in _IRREGULAR for form in (one, many)},
    # `mediums` is English too, but a `medium_id` column points at a table
    # named `media` (which is its own singular: the key of `media` is
    # `media_id`).
    "medium": "media",
}

# The rules also inflect pronouns and verbs (`us` to `me`, `is` to `are`,
# `this` to `these`). A table or alias spelled like one is a name, not that
# word, and keeps its form.
_NOT_NOUNS: frozenset[str] = frozenset(
    [
        "i",
        "we",
        "me",
        "us",
        "he",
        "she",
        "they",
        "them",
        "myself",
        "ourselves",
        "yourself",
        "yourselves",
        "itself",
        "herself",
        "himself",
        "themself",
        "themselves",
        "is",
        "are",
        "was",
        "were",
        "has",
        "have",
        "this",
        "these",
        "that",
        "those",
        "my",
        "our",
        "its",
        "their",
        "his",
        "her",
        "thou",
        "you",
    ]
)


def _inflect(word: str, overrides: dict[str, str], rule: Callable[[str], str]) -> str:
    """`word` with its last snake_case part put through `overrides`, else
    `rule`: `order_items` is inflected as `items`, so `sales_people` and
    `event_data` follow `people` and `data`. Case is kept."""
    head, sep, noun = word.rpartition("_")
    lower = noun.lower()
    if not lower or lower in _NOT_NOUNS:
        return word
    if lower in overrides:
        form = overrides[lower]
        if noun.isupper():
            form = form.upper()
        elif noun[0].isupper():
            form = form.capitalize()
    else:
        # A one-letter alias `s` is not a plural with nothing before the s.
        form = rule(noun) or noun
    return f"{head}{sep}{form}"


@lru_cache(maxsize=1000)
def pluralize(word: str) -> str:
    """The plural of a table or key name: `user` → `users`, `person` →
    `people`, `order_item` → `order_items`. A plural is returned as it is."""
    return _inflect(word, _PLURALS, _INFLECTOR.plural)


@lru_cache(maxsize=1000)
def singularize(word: str) -> str:
    """The singular of a table or key name: `users` → `user`, `categories` →
    `category`, `people` → `person`. A singular is returned as it is
    (`status`, `analysis`, `address`)."""
    return _inflect(word, _SINGULARS, _INFLECTOR.singular)


class SchemaError(ValueError):
    """A schema description (the dict `Schema.from_dict` takes, or an
    asql_schema.yml file) that is not in the form of one. The message names
    the path that is wrong and what is expected there:
    `tables.t.columns[0].name must be a string, got 5`."""


def _refuse(path: str, wanted: str, got: Any) -> SchemaError:
    import json

    try:
        shown = json.dumps(got)
    except (TypeError, ValueError):
        shown = repr(got)
    if len(shown) > 60:
        shown = shown[:57] + "..."
    return SchemaError(f"{path} must be {wanted}, got {shown}")


def _text(value: Any, path: str, wanted: str = "a string") -> None:
    if not isinstance(value, str) or not value:
        raise _refuse(path, wanted, value)


def _checked(data: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The tables and relationships of a schema description, after checking
    every part of it that `Schema.from_dict` reads. A key left out is fine;
    one that is there must have the right form (null included)."""
    if not isinstance(data, dict):
        raise _refuse("the schema", "a mapping with `tables` and `relationships`", data)
    tables = data.get("tables", {})
    if not isinstance(tables, dict):
        raise _refuse("tables", "a mapping of table name to columns", tables)
    for name, table in tables.items():
        _text(name, "a name in tables", "a string")
        here = f"tables.{name}"
        # A table, or its `columns`, left null is a table with no columns.
        columns = [] if table is None else table
        if isinstance(table, dict):
            columns = table.get("columns")
            columns = [] if columns is None else columns
            here += ".columns"
            for key, value in table.items():
                if key == "columns":
                    continue
                if isinstance(value, dict) and "distinct_values" in value:
                    _values(value["distinct_values"], f"tables.{name}.{key}")
        elif table is not None and not isinstance(table, list):
            raise _refuse(here, "a list of columns or a mapping with `columns`", table)
        if isinstance(columns, dict):
            for column, kind in columns.items():
                _text(column, f"a name in {here}")
                if isinstance(kind, dict):
                    _column({"name": column, **kind}, f"{here}.{column}")
                elif kind is not None:
                    _text(
                        kind,
                        f"{here}.{column}",
                        "a type name, a mapping with `type`, or null",
                    )
        elif isinstance(columns, list):
            for index, column in enumerate(columns):
                _column(column, f"{here}[{index}]")
        else:
            raise _refuse(
                here, "a list of columns or a mapping of column name to type", columns
            )

    relationships = data.get("relationships", [])
    if not isinstance(relationships, list):
        raise _refuse("relationships", "a list", relationships)
    for index, relationship in enumerate(relationships):
        here = f"relationships[{index}]"
        if not isinstance(relationship, dict):
            raise _refuse(
                here,
                "a mapping with `from_table`, `from_column`, `to_table`",
                relationship,
            )
        if "from" in relationship or "to" in relationship:
            for end in ("from", "to"):
                value = relationship.get(end)
                if not isinstance(value, str) or not all(value.rpartition(".")[::2]):
                    raise _refuse(f"{here}.{end}", "`table.column`", value)
        else:
            for end in ("from_table", "from_column", "to_table"):
                _text(relationship.get(end), f"{here}.{end}")
            if "to_column" in relationship:
                _text(relationship["to_column"], f"{here}.to_column")
        if relationship.get("alias") is not None:
            _text(relationship["alias"], f"{here}.alias", "a string or null")
        if relationship.get("source", "explicit") not in ("explicit", "inferred"):
            raise _refuse(
                f"{here}.source", "'explicit' or 'inferred'", relationship["source"]
            )
    return tables, relationships


def _column(column: Any, here: str) -> None:
    if isinstance(column, str):
        _text(column, here, "a column name or a mapping with `name`")
        return
    if not isinstance(column, dict):
        raise _refuse(here, "a column name or a mapping with `name`", column)
    _text(column.get("name"), f"{here}.name")
    if column.get("type") is not None:
        _text(column["type"], f"{here}.type", "a type name or null")
    for flag in ("primary_key", "unique"):
        if flag in column and not isinstance(column[flag], bool):
            raise _refuse(f"{here}.{flag}", "true or false", column[flag])
    if column.get("distinct_values") is not None:
        _values(column["distinct_values"], here)


def _values(values: Any, here: str) -> None:
    if not isinstance(values, list):
        raise _refuse(f"{here}.distinct_values", "a list", values)


@dataclass
class Column:
    """Represents a table column."""

    name: str
    type: str | None = None
    primary_key: bool = False
    unique: bool = False  # declared-unique; a primary key is implicitly unique
    distinct_values: list[str] | None = None  # For dynamic pivot support

    def __post_init__(self) -> None:
        # Normalize column name to lowercase for case-insensitive matching
        self.name = self.name.lower()


@dataclass
class Table:
    """Represents a database table with its columns."""

    name: str
    columns: dict[str, Column] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Normalize table name to lowercase for case-insensitive matching
        self.name = self.name.lower()

    def has_column(self, name: str) -> bool:
        """Check if table has a column (case-insensitive)."""
        return name.lower() in self.columns

    def get_column(self, name: str) -> Column | None:
        """Get a column by name (case-insensitive)."""
        return self.columns.get(name.lower())

    def is_column_unique(self, name: str) -> bool:
        """Whether a column is declared unique (a primary key is implicitly unique)."""
        col = self.get_column(name)
        return bool(col and (col.unique or col.primary_key))

    def get_distinct_values(self, column_name: str) -> list[str] | None:
        """Get distinct values for a column (for dynamic pivot support).

        Args:
            column_name: Column name to look up

        Returns:
            List of distinct values if available, None otherwise
        """
        col = self.get_column(column_name)
        if col:
            return col.distinct_values
        return None

    def add_column(self, column: Column) -> None:
        """Add a column to the table."""
        self.columns[column.name.lower()] = column

    @classmethod
    def from_column_list(cls, name: str, columns: list[str]) -> Table:
        """Create a table from a list of column names."""
        table = cls(name=name)
        for col_name in columns:
            # Mark 'id' as primary key by convention
            is_pk = col_name.lower() == "id"
            table.add_column(Column(name=col_name, primary_key=is_pk))
        return table

    def get_primary_key(self) -> str | None:
        """Get the primary key column name for this table.

        Checks in order:
        1. Columns explicitly marked as primary_key=True
        2. Convention: 'id'
        3. Convention: 'pk'
        4. Convention: '{singular_table_name}_id' (e.g., users.user_id)

        Returns:
            The primary key column name, or None if not found
        """
        # 1. Check for explicitly marked primary key
        for col in self.columns.values():
            if col.primary_key:
                return col.name

        # 2. Check for 'id' convention
        if self.has_column("id"):
            return "id"

        # 3. Check for 'pk' convention
        if self.has_column("pk"):
            return "pk"

        # 4. Check for '{singular}_id' convention (e.g., users.user_id)
        singular = singularize(self.name)
        singular_id = f"{singular}_id"
        if self.has_column(singular_id):
            return singular_id

        return None


@dataclass
class Relationship:
    """Represents a foreign key relationship between tables.

    Attributes:
        from_table: Source table name (e.g., "orders")
        from_column: Source column name (e.g., "user_id")
        to_table: Target table name (e.g., "users")
        to_column: Target column name (e.g., "id")
        alias: Optional alias for FK traversal (e.g., "user" enables .user.)
        source: Whether relationship is explicit (from config) or inferred (from naming)
    """

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    alias: str | None = None
    source: Literal["explicit", "inferred"] = "inferred"

    def __post_init__(self) -> None:
        # Normalize all names to lowercase
        self.from_table = self.from_table.lower()
        self.from_column = self.from_column.lower()
        self.to_table = self.to_table.lower()
        self.to_column = self.to_column.lower()
        if self.alias:
            self.alias = self.alias.lower()

    def matches(self, from_table: str, to_table: str) -> bool:
        """Check if this relationship connects the given tables."""
        return (
            self.from_table == from_table.lower() and self.to_table == to_table.lower()
        )

    def get_join_condition(self) -> str:
        """Generate the ON clause for this relationship."""
        return (
            f"{self.from_table}.{self.from_column} = {self.to_table}.{self.to_column}"
        )


@dataclass
class Schema:
    """Complete schema with tables and relationships.

    The schema has two layers:
    1. Tables: Raw column metadata from DB, dbt, or config files
    2. Relationships: Both explicit (from config) and inferred (from naming conventions)

    Usage:
        # Load from dbt
        schema = Schema.from_dbt("path/to/dbt/models")

        # Load from ASQL config
        schema = Schema.from_yaml("asql_schema.yml")

        # Find relationship for join inference
        rel = schema.find_relationship("orders", "users")
        if rel:
            on_clause = rel.get_join_condition()
    """

    tables: dict[str, Table] = field(default_factory=dict)
    relationships: list[Relationship] = field(default_factory=list)
    graph: SemanticGraph | None = None

    def add_table(self, table: Table) -> None:
        """Add a table to the schema."""
        self.tables[table.name.lower()] = table

    def get_table(self, name: str) -> Table | None:
        """Get a table by name (case-insensitive)."""
        return self.tables.get(name.lower())

    def has_table(self, name: str) -> bool:
        """Check if schema has a table (case-insensitive)."""
        return name.lower() in self.tables

    def add_relationship(self, rel: Relationship) -> None:
        """Add a relationship to the schema."""
        self.relationships.append(rel)

    def find_relationship(self, from_table: str, to_table: str) -> Relationship | None:
        """Find a relationship between two tables.

        Explicit relationships take precedence over inferred ones.

        Args:
            from_table: Source table name
            to_table: Target table name

        Returns:
            The matching Relationship, or None if not found
        """
        from_table_lower = from_table.lower()
        to_table_lower = to_table.lower()

        # First, look for explicit relationships
        for rel in self.relationships:
            if (
                rel.matches(from_table_lower, to_table_lower)
                and rel.source == "explicit"
            ):
                return rel

        # Then, look for inferred relationships
        for rel in self.relationships:
            if (
                rel.matches(from_table_lower, to_table_lower)
                and rel.source == "inferred"
            ):
                return rel

        return None

    def find_all_relationships(
        self, from_table: str, to_table: str
    ) -> list[Relationship]:
        """Find all relationships between two tables.

        Returns explicit relationships first, then inferred.
        """
        from_table_lower = from_table.lower()
        to_table_lower = to_table.lower()

        explicit = []
        inferred = []

        for rel in self.relationships:
            if rel.matches(from_table_lower, to_table_lower):
                if rel.source == "explicit":
                    explicit.append(rel)
                else:
                    inferred.append(rel)

        return explicit + inferred

    def infer_relationships(self) -> None:
        """Infer relationships from column naming conventions.

        Scans all tables for columns ending in '_id' and attempts to find
        a corresponding target table using multiple strategies.

        Supported patterns:
        - user_id -> users.id (alias: user)
        - users_id -> users.id (alias: users) - plural form
        - customer_id -> customers.id (alias: customer)
        - owner_user_id -> users.id (alias: owner) - named relationship
        - created_by_user_id -> users.id (alias: created_by) - multi-underscore alias

        The algorithm progressively splits the column name to find a matching table,
        supporting both simple FKs and named/aliased relationships.
        """
        for table_name, table in self.tables.items():
            for col_name, _column in table.columns.items():
                # Only process columns ending in _id
                if not col_name.endswith("_id"):
                    continue

                # Remove the _id suffix
                base_name = col_name[
                    :-3
                ]  # e.g., "user" from "user_id", "owner_user" from "owner_user_id"

                if not base_name:
                    continue

                # Try to find a matching table and determine alias
                result = self._find_fk_target(base_name)
                if not result:
                    continue

                target_table, alias = result

                # Get the primary key of the target table
                target = self.get_table(target_table)
                if not target:
                    continue

                pk_col = target.get_primary_key()
                if not pk_col:
                    continue

                # Check if this relationship already exists
                existing = self.find_relationship(table_name, target_table)
                if existing and existing.from_column == col_name:
                    continue  # Already have this relationship

                # Create inferred relationship
                rel = Relationship(
                    from_table=table_name,
                    from_column=col_name,
                    to_table=target_table,
                    to_column=pk_col,
                    alias=alias,
                    source="inferred",
                )
                self.add_relationship(rel)

    def _find_fk_target(self, base_name: str) -> tuple[str, str] | None:
        """Find the target table for a FK column base name.

        Uses progressive splitting to handle multi-underscore patterns like:
        - "user" -> users table, alias "user"
        - "users" -> users table, alias "users"
        - "owner_user" -> first try "owner_user(s)" table, then "user(s)" with alias "owner"
        - "created_by_user" -> try progressively: "created_by_user(s)", "by_user(s)", "user(s)"

        Args:
            base_name: The column name without the _id suffix (e.g., "user", "owner_user")

        Returns:
            Tuple of (target_table_name, alias) or None if no match found
        """
        # Try the full base_name first (including all underscores)
        target = self._find_table_by_name(base_name)
        if target:
            return (target, base_name)

        # Progressive split: try removing underscore segments from the left
        # For "owner_user", try: "owner_user", then "user" with alias "owner"
        # For "created_by_user", try: "created_by_user", "by_user", "user"
        parts = base_name.split("_")

        for i in range(1, len(parts)):
            # Alias is everything before the split point
            alias = "_".join(parts[:i])
            # Table candidate is everything after
            table_candidate = "_".join(parts[i:])

            target = self._find_table_by_name(table_candidate)
            if target:
                return (target, alias)

        return None

    def _find_table_by_name(self, name: str) -> str | None:
        """Find a table by name, trying multiple variants.

        Tries:
        1. Exact match (case-insensitive)
        2. Plural form (`pluralize`)
        3. Singular form (`singularize`)

        A form is a candidate only: it is returned when a table has that name.

        Args:
            name: The table name to search for

        Returns:
            The actual table name if found, or None
        """
        name_lower = name.lower()

        # 1. Try exact match
        if self.has_table(name_lower):
            return name_lower

        # 2. Try plural form
        plural = pluralize(name_lower)
        if plural != name_lower and self.has_table(plural):
            return plural

        # 3. Try singular form (in case input was plural)
        singular = singularize(name_lower)
        if singular != name_lower and self.has_table(singular):
            return singular

        return None

    @classmethod
    def from_graph(cls, graph: SemanticGraph) -> Schema:
        """Project a semantic graph (dbt-metrics ``graph.yaml``) into a schema.

        A model whose grain is a single entity with a single-field key gets that
        key column marked primary key. Each relationship from model M to entity E
        becomes an explicit M -> T relationship for every other model T whose grain
        is exactly E, aliased by the relationship name; T's grain proves the join is
        many-to-one. Compound grains, compound keys, and predicate keys contribute
        no relationship, since ``Relationship`` is a single-column equi-join.
        """
        schema = cls(graph=graph)
        for model in graph.models.values():
            grain = model.single_grain()
            grain_keys = (
                set(grain.key.values())
                if grain and isinstance(grain.key, dict) and len(grain.key) == 1
                else set()
            )
            table = Table(name=model.name)
            for column, dtype in model.schema.items():
                table.add_column(
                    Column(name=column, type=dtype, primary_key=column in grain_keys)
                )
            schema.add_table(table)

        for model in graph.models.values():
            for rel in model.relationships.values():
                if not isinstance(rel.key, dict) or len(rel.key) != 1:
                    continue
                ((field_name, column),) = rel.key.items()
                for target in graph.models.values():
                    target_grain = target.single_grain()
                    if (
                        target is model
                        or target_grain is None
                        or target_grain.entity != rel.entity
                        or not isinstance(target_grain.key, dict)
                    ):
                        continue
                    schema.add_relationship(
                        Relationship(
                            from_table=model.name,
                            from_column=column,
                            to_table=target.name,
                            to_column=target_grain.key[field_name],
                            alias=rel.name,
                            source="explicit",
                        )
                    )
        return schema

    @classmethod
    def from_yaml(cls, path: str | Path, infer_relationships: bool = True) -> Schema:
        """Load schema from asql_schema.yml format.

        Expected format:
        ```yaml
        tables:
          orders:
            columns: [id, user_id, amount, created_at]
          users:
            columns: [id, name, email]

        relationships:
          - from: orders.user_id
            to: users.id
            alias: user
        ```

        Args:
            path: Path to the YAML file

        Returns:
            Schema instance with tables and relationships
        """
        import yaml

        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"Schema file not found: {path}")

        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        # An empty file is a schema of no tables.
        schema = cls.from_dict({} if data is None else data)

        # Infer additional relationships from naming conventions
        if infer_relationships:
            schema.infer_relationships()

        return schema

    @classmethod
    def from_dbt(cls, path: str | Path, infer_relationships: bool = True) -> Schema:
        """Load schema from dbt project.

        Supports multiple dbt artifacts (in order of preference):
        1. manifest.json - Best source, contains all refs and compiled metadata
        2. schema.yml / _models.yml files - Relationship tests and column info

        Expected YAML format:
        ```yaml
        models:
          - name: orders
            columns:
              - name: user_id
                tests:
                  - relationships:
                      to: ref('users')
                      field: id
        ```

        Args:
            path: Path to dbt project, target/ directory, or models/ directory

        Returns:
            Schema instance with tables and relationships
        """
        import yaml

        path = Path(path)

        # Try manifest.json first (best source for relationships)
        manifest_path = None
        if (path / "target" / "manifest.json").exists():
            manifest_path = path / "target" / "manifest.json"
        elif (path / "manifest.json").exists():
            manifest_path = path / "manifest.json"

        if manifest_path:
            return cls._from_dbt_manifest(
                manifest_path, infer_relationships=infer_relationships
            )

        # Find all schema.yml files
        if path.is_file():
            schema_files = [path]
        else:
            # Search for schema.yml, schema.yaml, and _schema.yml files
            schema_files = list(path.glob("**/schema.yml"))
            schema_files.extend(path.glob("**/schema.yaml"))
            schema_files.extend(path.glob("**/*_schema.yml"))
            schema_files.extend(path.glob("**/*_schema.yaml"))

        schema = cls()

        for schema_file in schema_files:
            with open(schema_file) as f:
                data = yaml.safe_load(f) or {}

            # Process models (dbt uses "models" key)
            models = data.get("models", [])
            for model in models:
                if not isinstance(model, dict):
                    continue

                model_name = model.get("name", "")
                if not model_name:
                    continue

                # Extract columns
                table = Table(name=model_name)
                columns = model.get("columns", [])

                for col_info in columns:
                    if isinstance(col_info, str):
                        col_name = col_info
                        col_type = None
                        is_pk = col_name.lower() == "id"
                        is_unique = False
                        tests = []
                    elif isinstance(col_info, dict):
                        col_name = col_info.get("name", "")
                        col_type = col_info.get("data_type")
                        is_pk = col_info.get("primary_key", col_name.lower() == "id")
                        is_unique = col_info.get("unique", False)
                        tests = col_info.get("tests", [])
                    else:
                        continue

                    if not col_name:
                        continue

                    table.add_column(
                        Column(
                            name=col_name,
                            type=col_type,
                            primary_key=is_pk,
                            unique=is_unique,
                        )
                    )

                    # Extract relationships from tests
                    for test in tests:
                        if isinstance(test, dict) and "relationships" in test:
                            rel_info = test["relationships"]
                            to_ref = rel_info.get("to", "")
                            to_field = rel_info.get("field", "id")

                            # Parse ref('table_name') format
                            ref_match = re.search(
                                r"ref\s*\(\s*['\"]([^'\"]+)['\"]\s*\)", to_ref
                            )
                            if ref_match:
                                to_table = ref_match.group(1)
                            else:
                                # Try using the value directly
                                to_table = to_ref.strip("'\"")

                            if to_table:
                                # Derive alias from column name
                                # user_id -> user, owner_user_id -> owner
                                alias = None
                                col_lower = col_name.lower()
                                if col_lower.endswith("_id"):
                                    alias = col_lower[:-3]  # Remove _id

                                rel = Relationship(
                                    from_table=model_name,
                                    from_column=col_name,
                                    to_table=to_table,
                                    to_column=to_field,
                                    alias=alias,
                                    source="explicit",
                                )
                                schema.add_relationship(rel)

                schema.add_table(table)

            # Also check for "sources" (dbt sources format)
            sources = data.get("sources", [])
            for source in sources:
                if not isinstance(source, dict):
                    continue

                source_tables = source.get("tables", [])
                for table_info in source_tables:
                    if isinstance(table_info, dict):
                        table_name = table_info.get("name", "")
                        if table_name:
                            columns = table_info.get("columns", [])
                            table = Table(name=table_name)
                            for col in columns:
                                if isinstance(col, dict):
                                    col_name = col.get("name", "")
                                    if col_name:
                                        table.add_column(Column(name=col_name))
                                elif isinstance(col, str):
                                    table.add_column(Column(name=col))
                            schema.add_table(table)

        # Infer additional relationships from naming conventions
        if infer_relationships:
            schema.infer_relationships()

        return schema

    @classmethod
    def _from_dbt_manifest(
        cls, manifest_path: Path, infer_relationships: bool = True
    ) -> Schema:
        """Load schema from dbt manifest.json.

        The manifest.json is the best source for relationships because:
        1. It's always generated when dbt runs
        2. It contains all parsed refs (model dependencies)
        3. It has column metadata and relationship tests

        Args:
            manifest_path: Path to manifest.json

        Returns:
            Schema instance with tables and relationships
        """
        import json

        with open(manifest_path) as f:
            manifest = json.load(f)

        schema = cls()

        # Extract nodes (models, sources, seeds)
        nodes = manifest.get("nodes", {})
        sources = manifest.get("sources", {})

        # Process models
        for _node_id, node in nodes.items():
            if node.get("resource_type") not in ("model", "seed"):
                continue

            model_name = node.get("name", "")
            if not model_name:
                continue

            table = Table(name=model_name)

            # Extract columns
            columns = node.get("columns", {})
            for col_name, col_info in columns.items():
                is_pk = col_name.lower() == "id"
                col_type = (
                    col_info.get("data_type") if isinstance(col_info, dict) else None
                )
                table.add_column(
                    Column(name=col_name, type=col_type, primary_key=is_pk)
                )

            schema.add_table(table)

            # Extract relationships from depends_on.nodes (refs)
            depends_on = node.get("depends_on", {})
            ref_nodes = depends_on.get("nodes", [])

            for ref_id in ref_nodes:
                # ref_id format: "model.project.table_name" or "source.project.source.table"
                parts = ref_id.split(".")
                if len(parts) >= 3 and parts[0] == "model":
                    to_table = parts[-1]

                    # Try to find the FK column in this model
                    # Look for {to_table_singular}_id pattern
                    to_singular = singularize(to_table)
                    fk_col = f"{to_singular}_id"

                    if table.has_column(fk_col):
                        rel = Relationship(
                            from_table=model_name,
                            from_column=fk_col,
                            to_table=to_table,
                            to_column="id",
                            alias=to_singular,
                            source="explicit",  # From dbt refs
                        )
                        schema.add_relationship(rel)

        # Process sources
        for _source_id, source_node in sources.items():
            source_name = source_node.get("name", "")
            if source_name:
                table = Table(name=source_name)
                columns = source_node.get("columns", {})
                for col_name, col_info in columns.items():
                    col_type = (
                        col_info.get("data_type")
                        if isinstance(col_info, dict)
                        else None
                    )
                    table.add_column(Column(name=col_name, type=col_type))
                schema.add_table(table)

        # Also check for relationship tests in the manifest
        # These are in the "nodes" with resource_type="test"
        for _node_id, node in nodes.items():
            if node.get("resource_type") != "test":
                continue

            test_metadata = node.get("test_metadata", {})
            if test_metadata.get("name") != "relationships":
                continue

            # Extract relationship test info
            kwargs = test_metadata.get("kwargs", {})
            to_ref = kwargs.get("to", "")
            to_field = kwargs.get("field", "id")
            column_name = kwargs.get("column_name", "")

            # Get the model this test is on
            depends_on = node.get("depends_on", {})
            ref_nodes = depends_on.get("nodes", [])

            from_model = None
            to_model = None

            for ref_id in ref_nodes:
                parts = ref_id.split(".")
                if len(parts) >= 3:
                    model_name = parts[-1]
                    # Parse ref('model') from to field
                    if (
                        f"ref('{model_name}')" in to_ref
                        or f'ref("{model_name}")' in to_ref
                    ):
                        to_model = model_name
                    else:
                        from_model = model_name

            if from_model and to_model and column_name:
                alias = (
                    column_name[:-3] if column_name.lower().endswith("_id") else None
                )
                rel = Relationship(
                    from_table=from_model,
                    from_column=column_name,
                    to_table=to_model,
                    to_column=to_field,
                    alias=alias,
                    source="explicit",
                )
                schema.add_relationship(rel)

        # Infer additional relationships from naming conventions
        if infer_relationships:
            schema.infer_relationships()

        return schema

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Schema:
        """Create schema from a dictionary.

        Useful for programmatic schema definition.

        Supports two schema formats for column metadata:

        Format 1 - Simple column list:
        ```python
        {"tables": {"users": {"columns": ["id", "name", "email"]}}}
        ```

        Format 2 - Column metadata with distinct_values (for dynamic pivot):
        ```python
        {
            "tables": {
                "sales": {
                    "columns": ["id", "amount", "category"],
                    "category": {"distinct_values": ["A", "B", "C"]}
                }
            }
        }
        ```

        A relationship is `{"from_table", "from_column", "to_table"}` (with
        `to_column`, default `id`, and `alias`), or the form asql_schema.yml
        uses: `{"from": "orders.user_id", "to": "users.id"}`.

        Args:
            data: Dictionary with 'tables' and 'relationships' keys

        Returns:
            Schema instance

        Raises:
            SchemaError: `data` is not in that form. The message names the
                part that is wrong and the form it takes.
        """
        tables, relationships = _checked(data)
        schema = cls()
        for table_name, table_info in tables.items():
            if isinstance(table_info, dict):
                columns = table_info.get("columns") or []
            else:
                columns = table_info or []

            table = Table(name=table_name)
            if isinstance(columns, dict):
                # Dict format: {'id': 'INT', 'name': 'VARCHAR'}
                # or {'id': {'type': 'INT', 'unique': True}}
                columns = [
                    {"name": col_name, **described}
                    if isinstance(described, dict)
                    else {"name": col_name, "type": described}
                    for col_name, described in columns.items()
                ]
            for col in columns:
                if isinstance(col, str):
                    table.add_column(Column(name=col, primary_key=col.lower() == "id"))
                else:
                    # Column dict format: {"name": "category", "distinct_values": [...]}
                    col_name = col["name"]
                    table.add_column(
                        Column(
                            name=col_name,
                            type=col.get("type"),
                            primary_key=col.get(
                                "primary_key", col_name.lower() == "id"
                            ),
                            unique=col.get("unique", False),
                            distinct_values=col.get("distinct_values"),
                        )
                    )

            # Check for per-column metadata as top-level keys
            # Format: {"columns": [...], "category": {"distinct_values": [...]}}
            if isinstance(table_info, dict):
                for key, value in table_info.items():
                    if key == "columns" or key == "relationships":
                        continue
                    if isinstance(value, dict) and "distinct_values" in value:
                        # This is column metadata with distinct_values
                        existing = table.get_column(key)
                        if existing:
                            existing.distinct_values = value["distinct_values"]
                        else:
                            # Column not in columns list, add it
                            table.add_column(
                                Column(
                                    name=key, distinct_values=value["distinct_values"]
                                )
                            )

            schema.add_table(table)

        for rel_info in relationships:
            if "from" in rel_info:
                # The form of asql_schema.yml: `from: orders.user_id`.
                from_table, from_column = rel_info["from"].rsplit(".", 1)
                to_table, to_column = rel_info["to"].rsplit(".", 1)
            else:
                from_table, from_column = (
                    rel_info["from_table"],
                    rel_info["from_column"],
                )
                to_table, to_column = (
                    rel_info["to_table"],
                    rel_info.get("to_column", "id"),
                )
            schema.add_relationship(
                Relationship(
                    from_table=from_table,
                    from_column=from_column,
                    to_table=to_table,
                    to_column=to_column,
                    alias=rel_info.get("alias"),
                    source=rel_info.get("source", "explicit"),
                )
            )

        return schema

    def to_dict(self) -> dict[str, Any]:
        """Convert schema to dictionary for serialization."""
        tables_dict = {}
        for name, table in self.tables.items():
            table_dict: dict[str, Any] = {
                "columns": [
                    {
                        "name": col.name,
                        "type": col.type,
                        "primary_key": col.primary_key,
                        "unique": col.unique,
                        **(
                            {"distinct_values": col.distinct_values}
                            if col.distinct_values
                            else {}
                        ),
                    }
                    for col in table.columns.values()
                ]
            }
            tables_dict[name] = table_dict

        return {
            "tables": tables_dict,
            "relationships": [
                {
                    "from_table": rel.from_table,
                    "from_column": rel.from_column,
                    "to_table": rel.to_table,
                    "to_column": rel.to_column,
                    "alias": rel.alias,
                    "source": rel.source,
                }
                for rel in self.relationships
            ],
        }
