"""ASQL Dialect definition and registration.

This is the main dialect class that connects the tokenizer, parser, and generator.
"""

from __future__ import annotations

import threading
import typing as t

from sqlglot.dialects.dialect import Dialect

from asql.core import Diagnostic, Plugin, Registry
from asql.dialect import language
from asql.dialect.generator import ASQLGenerator, bind as bind_generator
from asql.dialect.parser import ASQLParser, bind as bind_parser
from asql.dialect.tokenizer import ASQLTokenizer

_SQLGLOT_SETTINGS = ("version", "normalization_strategy")


_C = t.TypeVar("_C")


class RecentClasses(t.Generic[_C]):
    """The dialect classes built for the plugin sets used most recently.

    A class holds its registry and so its plugins; a server that builds a
    plugin set per request would otherwise keep every one it ever saw. Past
    `LIMIT` the set used longest ago is forgotten, and built again if it
    comes back.
    """

    LIMIT = 32

    def __init__(self) -> None:
        self._classes: dict[tuple[t.Any, ...], _C] = {}
        # Compiles run on several threads share the classes: moving one to
        # the end and forgetting the first are done by one thread at a time.
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._classes)

    def get(self, key: tuple[t.Any, ...]) -> _C | None:
        with self._lock:
            found = self._classes.pop(key, None)
            if found is not None:
                self._classes[key] = found  # the most recent is last
            return found

    def put(self, key: tuple[t.Any, ...], built: _C) -> None:
        with self._lock:
            self._classes[key] = built
            while len(self._classes) > self.LIMIT:
                del self._classes[next(iter(self._classes))]


class ASQL(Dialect):
    """ASQL (Analytic SQL) dialect for SQLGlot.

    ASQL is a human-readable, pipeline-based query language that transpiles to SQL.
    Its parser, generator and settings are assembled from a plugin registry
    (`asql.stdlib` by default; `ASQL.with_plugins` adds to it).

    IMPORTANT: Two different dialect concepts:

    1. extend_dialect (INPUT) - What SQL syntax is allowed INSIDE ASQL queries.
       This lets users write dialect-specific SQL within their ASQL code.
       Example: extend_dialect="duckdb" allows DuckDB syntax like [x FOR x IN arr]

    2. write dialect (OUTPUT) - What SQL dialect to generate.
       This is passed to transpile(write=...) or compile(dialect=...)

    These can be DIFFERENT! You might write DuckDB-flavored ASQL but output Postgres.

    Usage:
        # Simple: ASQL → DuckDB (default)
        sqlglot.transpile(query, read="asql", write="duckdb")

        # With settings: allow DuckDB syntax in input, output to Postgres
        asql = ASQL(extend_dialect="duckdb", auto_spine=False)
        sqlglot.transpile(query, read=asql, write="postgres")

    Or via inline SET statements in the query:
        SET extend_dialect = 'duckdb';
        SET auto_spine = false;
        from orders group by month(date)

    Key features handled:
    - FROM-first syntax: `from users where status = 'active'`
    - Pipeline operators: `from users | where x | group by y`
    - Proper CTE wrapping: `group by X | where Y` → CTE + WHERE
    - Descending order shorthand: `-column` → `column DESC`
    - NULL equality: `== null` → `IS NULL`
    - Ternary operator: `x ? y : z` → `CASE WHEN x THEN y ELSE z END`
    - Relative dates: `7 days ago` → `CURRENT_TIMESTAMP - INTERVAL '7' DAY`
    - Date arithmetic: `col + 7 days` → `col + INTERVAL '7' DAY`
    """

    # Every setting is declared once, in a plugin (`asql/stdlib/settings.py`
    # for the built-in ones). These two views are what sqlglot's Dialect and
    # the constructor read. All three are the installed language's: filled
    # in by `install`, below.
    REGISTRY: t.ClassVar[Registry]
    SUPPORTED_SETTINGS = {*_SQLGLOT_SETTINGS}
    SETTING_DEFAULTS: dict[str, object] = {}

    # Dialect configuration constants (following ClickHouse pattern)
    DPIPE_IS_STRING_CONCAT = True  # || is string concatenation, not OR
    NORMALIZE_FUNCTIONS: bool | str = False  # Preserve function name casing

    class Tokenizer(ASQLTokenizer):
        pass

    class Parser(ASQLParser):
        pass

    class Generator(ASQLGenerator):
        pass

    _extended: t.ClassVar[RecentClasses[type[ASQL]]] = RecentClasses()

    @classmethod
    def with_plugins(cls, plugins: t.Sequence[Plugin]) -> type[ASQL]:
        """The ASQL dialect with `plugins` added to the standard library.

            dialect = ASQL.with_plugins([my_plugin])
            asql.transpile(query, read=dialect(week_start="sunday"))

        `asql.transpile(query, plugins=[my_plugin])` is the short form. The
        class is built once per plugin set.
        """
        # Looked up before any registry is built: a registry checks every
        # registration of every plugin against the others.
        base = cls.REGISTRY.plugins
        added = {id(p): p for p in plugins if p not in base}
        if not added:
            return cls
        key = (id(cls), *((id(p), p.revision) for p in added.values()))
        found = cls._extended.get(key)
        if found is not None:
            return found
        registry = cls.REGISTRY.extended(plugins)
        name = f"{cls.__name__}Extended"
        extended = type(
            name,
            (cls,),
            {
                "REGISTRY": registry,
                "SUPPORTED_SETTINGS": {*_SQLGLOT_SETTINGS, *registry.settings},
                "SETTING_DEFAULTS": registry.setting_defaults(),
                "Parser": cls.parser_class.for_registry(registry),  # type: ignore[attr-defined]
                "Generator": cls.generator_class.for_registry(registry),  # type: ignore[attr-defined]
                "__module__": cls.__module__,
            },
        )
        # sqlglot files every Dialect subclass under its lower-cased name;
        # a generated class is reached through this method, not by name.
        # (`_classes`: the public `classes` imports every dialect sqlglot
        # ships before it answers.)
        Dialect._classes.pop(name.lower(), None)
        # Parse the plugins' `def` blocks now, so a mistake in one is
        # reported when the plugins are loaded and not at the first query.
        extended().parser()._load_shared_definitions()
        # The key holds ids: the class keeps its registry, and so the
        # plugins, alive for as long as the entry is there.
        cls._extended.put(key, extended)
        return extended

    @classmethod
    def standing_as(cls, other: Dialect, **given: object) -> ASQL:
        """A new dialect of this class with the settings `other` has, and
        `given` on top of them.

        What `other` holds was checked when it was made (or by the `SET`
        that put it there), or is a default: it is taken as it stands, and
        only `given` is checked as a value given. `cls(**other.settings)`
        would show a validator its own result, and the defaults.
        """
        dialect = cls(**given)
        # An entry key given (`count_alias_prefix`) is one entry on top of
        # the mapping `other` has, as an inline `SET` of it is; the mapping
        # given whole replaces it.
        entries: dict[str, dict[str, object]] = {}
        for key in given:
            form = (
                None
                if key in cls.REGISTRY.settings
                else cls.REGISTRY.entry_setting(key)
            )
            if form is not None and form[0] not in given:
                name, entry = form
                entries.setdefault(name, {})[entry] = dialect.settings[name][entry]
        for key, value in other.settings.items():
            if key in entries and isinstance(value, dict):
                dialect.settings[key] = {**value, **entries[key]}
            elif key not in given and key not in entries:
                dialect.settings[key] = value
        return dialect

    def __init__(self, **kwargs: object) -> None:
        """Initialize ASQL dialect with settings.

        All ASQL settings can be passed as kwargs:
            asql = ASQL(extend_dialect="postgres", auto_spine=False)

        Settings are stored in self.settings and accessible to parser/generator.
        """
        # `count_alias_prefix="num"` is one entry of `alias_prefixes`: filed
        # here, by the registry this class has, plugins and all.
        kwargs = self.REGISTRY.filed(kwargs)
        # What the caller gave is checked against its declaration. A default
        # is the declaration's own and is taken as it is: a setting's
        # `validate` runs for a value given, once.
        for key, value in kwargs.items():
            kwargs[key] = self.REGISTRY.normalize_setting(key, value)

        for key, default in self.SETTING_DEFAULTS.items():
            if key not in kwargs:
                # Don't set None or empty dict defaults - let them be absent
                if default is not None and default != {}:
                    kwargs[key] = default

        # The parser's transforms call Schema methods, so a dict is converted once here.
        schema = kwargs.get("schema")
        if isinstance(schema, dict):
            from asql.schema import Schema

            kwargs["schema"] = Schema.from_dict(schema)

        # Call parent __init__ which validates against SUPPORTED_SETTINGS
        super().__init__(**kwargs)
        # Warnings reported while this instance parses and compiles (see
        # `asql.core.Context.warn`); `asql.compile()` returns them.
        self.diagnostics: list[Diagnostic] = []


def install(installed: language.Language) -> None:
    """Make `installed` the language `ASQL` reads and writes: its registry is
    what the parser's tables, the generator's spellings and the dialect's
    settings are filled from. Called once, by the package that builds the
    registry (`asql/stdlib/__init__.py`)."""
    language._install(installed)
    registry = installed.registry
    bind_parser(ASQLParser, registry)
    bind_generator(ASQLGenerator, registry)
    ASQL.REGISTRY = registry
    ASQL.SUPPORTED_SETTINGS = {*_SQLGLOT_SETTINGS, *registry.settings}
    ASQL.SETTING_DEFAULTS = registry.setting_defaults()
