"""
VisualASQL Dialect - JSON-based dialect for visual query builders.

This dialect enables bidirectional conversion between JSON and SQL,
making it easy to build visual query builder interfaces.
"""

from __future__ import annotations

import json
import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

from asql.core import Plugin
from asql.dialect import ASQL, ASQLParser, ASQLTokenizer
from asql.dialect.dialect import RecentClasses
from asql.json_schema import json_to_asql
from asql.visual_dialect.generator import VisualASQLGenerator


class VisualASQL(Dialect):
    """JSON-based visual ASQL dialect.

    Supports bidirectional conversion:
    - JSON → SQL: Parses JSON input, converts to ASQL, then to SQL AST
    - SQL → JSON: Generates JSON with column tracking at each pipeline stage

    Usage:
        # JSON → SQL
        sqlglot.transpile(json_str, read="visual_asql", write="postgres")

        # SQL → JSON
        sqlglot.transpile(sql, read="postgres", write="visual_asql")
    """

    class Tokenizer(ASQLTokenizer):
        """Reuse ASQL tokenizer."""

        pass

    class Parser(ASQLParser):
        """Reuse ASQL parser."""

        pass

    class Generator(VisualASQLGenerator):
        """JSON generator with column tracking."""

        pass

    # The ASQL dialect the JSON's text is parsed with.
    ASQL_DIALECT: t.ClassVar[type[ASQL]] = ASQL
    # Its settings are this dialect's: `VisualASQL(week_start="sunday")`.
    # They are kept as given and handed to the ASQL dialect, which checks
    # them, when something is read.
    SUPPORTED_SETTINGS = ASQL.SUPPORTED_SETTINGS
    _extended: t.ClassVar[RecentClasses[type[VisualASQL]]] = RecentClasses()

    @classmethod
    def with_plugins(cls, plugins: t.Sequence[Plugin]) -> type[VisualASQL]:
        """This dialect with `plugins` added, as `ASQL.with_plugins` does:
        the JSON spells what the plugins define and reads it back."""
        asql_dialect = cls.ASQL_DIALECT.with_plugins(plugins)
        if asql_dialect is cls.ASQL_DIALECT:
            return cls
        # One ASQL class per plugin set (it holds the plugins), so it is the key.
        key = (id(cls), id(asql_dialect))
        found = cls._extended.get(key)
        if found is None:
            name = f"{cls.__name__}Extended"
            found = type(
                name,
                (cls,),
                {
                    "ASQL_DIALECT": asql_dialect,
                    "SUPPORTED_SETTINGS": asql_dialect.SUPPORTED_SETTINGS,
                    "Parser": asql_dialect.parser_class,
                    "Generator": VisualASQLGenerator.for_registry(
                        asql_dialect.REGISTRY
                    ),
                    "__module__": cls.__module__,
                },
            )
            Dialect._classes.pop(name.lower(), None)
            cls._extended.put(key, found)
        return found

    def __init__(self, **kwargs: t.Any) -> None:
        """The settings, kept as given for the ASQL dialect this one reads
        with. What that one refuses without asking a setting's own check is
        refused here, when the dialect is built: an unknown name, and the
        key of one entry of a mapping (`count_alias_prefix`) that is not
        text. A value is checked by its declaration when the settings are
        used, once: one given over it (`transpile(..., scale=3)`) is the
        one checked."""
        filed = self.ASQL_DIALECT.REGISTRY.filed(kwargs)
        super().__init__(
            **{key: value for key, value in kwargs.items() if key in filed}
        )
        self.settings = kwargs

    def parse(self, sql: str, **opts: t.Any) -> list[exp.Expr | None]:
        """Intercept JSON input before tokenization.

        If input looks like JSON (starts with { or [), convert it to ASQL text
        first, then parse using the ASQL parser.
        """
        stripped = sql.strip()

        # Check if input is JSON
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                query_json = json.loads(stripped)
            except json.JSONDecodeError:
                # Not valid JSON, try parsing as regular ASQL
                return super().parse(sql, **opts)

            try:
                asql_text = json_to_asql(query_json, self.ASQL_DIALECT.REGISTRY)
                # Delegate to ASQL parser
                return self.ASQL_DIALECT(**self.settings).parse(asql_text, **opts)
            except (KeyError, TypeError, ValueError) as e:
                # JSON is valid but schema is wrong
                raise ValueError(f"Invalid visual_asql JSON structure: {e}") from e

        # Not JSON - parse as regular ASQL
        return super().parse(sql, **opts)


def register_visual_asql_dialect() -> None:
    """Register the VisualASQL dialect with SQLGlot."""
    if "visual_asql" not in Dialect._classes:
        Dialect._classes["visual_asql"] = VisualASQL
