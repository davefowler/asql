"""Singular and plural of table names (`asql.inflection`), and the join
keys the compiler guesses from them.

The expected forms are English, chosen by hand and not read off any library.
Where English allows two answers, the one that makes `<singular>_id` match
the key people write for such a table is taken, and the row says so.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asql.config import CompileSettings
from asql.errors import ASQLResolutionError
from asql.inflection import plural_forms, pluralize, singular_forms, singularize
from asql.schema import Schema, Table
from asql.stdlib.rewrites.join_inference import resolve_join_condition

from .fixtures import transpile

# (singular, plural): each goes to the other, and each stays as it is when
# asked for the form it already has.
PAIRS: list[tuple[str, str]] = [
    # regular
    ("user", "users"),
    ("order", "orders"),
    ("product", "products"),
    ("account", "accounts"),
    ("event", "events"),
    ("customer", "customers"),
    ("day", "days"),
    ("key", "keys"),
    ("survey", "surveys"),
    ("employee", "employees"),
    ("invoice", "invoices"),
    ("purchase", "purchases"),
    ("expense", "expenses"),
    ("response", "responses"),
    ("license", "licenses"),
    ("warehouse", "warehouses"),
    ("database", "databases"),
    ("case", "cases"),
    ("course", "courses"),
    ("release", "releases"),
    ("device", "devices"),
    ("price", "prices"),
    ("service", "services"),
    ("message", "messages"),
    ("movie", "movies"),
    ("cookie", "cookies"),
    ("menu", "menus"),
    ("photo", "photos"),
    ("video", "videos"),
    ("portfolio", "portfolios"),
    ("cache", "caches"),
    ("sku", "skus"),
    ("cpu", "cpus"),
    ("gpu", "gpus"),
    # -y → -ies
    ("category", "categories"),
    ("company", "companies"),
    ("country", "countries"),
    ("city", "cities"),
    ("policy", "policies"),
    ("activity", "activities"),
    ("entry", "entries"),
    ("query", "queries"),
    ("currency", "currencies"),
    ("delivery", "deliveries"),
    ("hierarchy", "hierarchies"),
    # -ses, -xes, -ches, -shes, -zzes
    ("bus", "buses"),
    ("gas", "gases"),
    ("alias", "aliases"),
    ("canvas", "canvases"),
    ("box", "boxes"),
    ("tax", "taxes"),
    ("suffix", "suffixes"),
    ("church", "churches"),
    ("match", "matches"),
    ("batch", "batches"),
    ("branch", "branches"),
    ("search", "searches"),
    ("dish", "dishes"),
    ("brush", "brushes"),
    ("wish", "wishes"),
    ("quiz", "quizzes"),
    # -f, -fe → -ves
    ("leaf", "leaves"),
    ("knife", "knives"),
    ("wolf", "wolves"),
    ("life", "lives"),
    ("shelf", "shelves"),
    ("half", "halves"),
    # -o → -oes
    ("hero", "heroes"),
    ("potato", "potatoes"),
    ("tomato", "tomatoes"),
    ("echo", "echoes"),
    # irregular
    ("person", "people"),
    ("child", "children"),
    ("man", "men"),
    ("woman", "women"),
    ("foot", "feet"),
    ("tooth", "teeth"),
    ("mouse", "mice"),
    ("goose", "geese"),
    # Latin and Greek
    ("analysis", "analyses"),
    ("crisis", "crises"),
    ("diagnosis", "diagnoses"),
    ("thesis", "theses"),
    ("hypothesis", "hypotheses"),
    ("synopsis", "synopses"),
    ("criterion", "criteria"),
    ("phenomenon", "phenomena"),
    # `indexes` is as good English; `indices` is the one asked for by name.
    ("index", "indices"),
    ("matrix", "matrices"),
    ("vertex", "vertices"),
    ("appendix", "appendices"),
    ("curriculum", "curricula"),
    ("bacterium", "bacteria"),
    # The plural of an axis; `axe`, the tool, is not a table anyone joins to.
    ("axis", "axes"),
    # A table of schemas is `schemas`, not the Greek `schemata`.
    ("schema", "schemas"),
    # singular in -us, -ss, -is, -ns
    ("status", "statuses"),
    ("bonus", "bonuses"),
    ("campus", "campuses"),
    ("virus", "viruses"),
    ("census", "censuses"),
    ("address", "addresses"),
    ("class", "classes"),
    ("business", "businesses"),
    ("process", "processes"),
    ("access", "accesses"),
    ("witness", "witnesses"),
    ("success", "successes"),
    ("loss", "losses"),
    ("bias", "biases"),
    ("lens", "lenses"),
    ("iris", "irises"),
    # the last word of a snake_case name is the noun
    ("order_item", "order_items"),
    ("sales_person", "sales_people"),
    ("user_status", "user_statuses"),
    ("tax_analysis", "tax_analyses"),
    ("shipping_address", "shipping_addresses"),
    ("product_category", "product_categories"),
]

# The realistic surface: plurals a table is likely to be named, with the
# singular its key is named for. Every one of these must hold.
TABLE_NAMES: dict[str, str] = {
    "warehouses": "warehouse",
    "databases": "database",
    "purchases": "purchase",
    "releases": "release",
    "responses": "response",
    "licenses": "license",
    "expenses": "expense",
    "courses": "course",
    "phases": "phase",
    "leases": "lease",
    "cases": "case",
    "bases": "base",
    "invoices": "invoice",
    "devices": "device",
    "services": "service",
    "prices": "price",
    "sources": "source",
    "resources": "resource",
    "messages": "message",
    "images": "image",
    "pages": "page",
    "stages": "stage",
    "changes": "change",
    "exchanges": "exchange",
    "charges": "charge",
    "badges": "badge",
    "types": "type",
    "notes": "note",
    "rules": "rule",
    "roles": "role",
    "files": "file",
    "profiles": "profile",
    "schedules": "schedule",
    "modules": "module",
    "articles": "article",
    "vehicles": "vehicle",
    "employees": "employee",
    "attendees": "attendee",
    "fees": "fee",
    "movies": "movie",
    "cookies": "cookie",
    "categories": "category",
    "queries": "query",
    "entries": "entry",
    "histories": "history",
    "inventories": "inventory",
    "deliveries": "delivery",
    "currencies": "currency",
    "countries": "country",
    "cities": "city",
    "companies": "company",
    "policies": "policy",
    "activities": "activity",
    "opportunities": "opportunity",
    "facilities": "facility",
    "hierarchies": "hierarchy",
    "monarchies": "monarchy",
    "daisies": "daisy",
    "sympathies": "sympathy",
    "courtesies": "courtesy",
    "smoothies": "smoothie",
    "zombies": "zombie",
    "calories": "calorie",
    "ties": "tie",
    "batches": "batch",
    "searches": "search",
    "matches": "match",
    "watches": "watch",
    "patches": "patch",
    "branches": "branch",
    "coaches": "coach",
    "caches": "cache",
    "niches": "niche",
    "headaches": "headache",
    "avalanches": "avalanche",
    "tranches": "tranche",
    "attaches": "attach",
    "boxes": "box",
    "taxes": "tax",
    "indexes": "index",
    "indices": "index",
    "vertices": "vertex",
    "matrices": "matrix",
    "statuses": "status",
    "addresses": "address",
    "processes": "process",
    "classes": "class",
    "businesses": "business",
    "losses": "loss",
    "passes": "pass",
    "accesses": "access",
    "aliases": "alias",
    "analyses": "analysis",
    "diagnoses": "diagnosis",
    "leads": "lead",
    "campaigns": "campaign",
    "sessions": "session",
    "events": "event",
    "logs": "log",
    "metrics": "metric",
    "topics": "topic",
    "analytics": "analytics",
    "logistics": "logistics",
    "settings": "setting",
    "preferences": "preference",
    "permissions": "permission",
    "series": "series",
    "news": "news",
    "feedback": "feedback",
    "inventory": "inventory",
    "equipment": "equipment",
    "staff": "staff",
    "media": "media",
    "children": "child",
    "people": "person",
    "men": "man",
    "women": "woman",
    "salesmen": "salesman",
    "specimens": "specimen",
    "geese": "goose",
    "feet": "foot",
    "teeth": "tooth",
    "mice": "mouse",
    "leaves": "leaf",
    "shelves": "shelf",
    "halves": "half",
    "knives": "knife",
    "lives": "life",
    "wives": "wife",
    "heroes": "hero",
    "potatoes": "potato",
    "photos": "photo",
    "videos": "video",
    "memos": "memo",
    "quizzes": "quiz",
    "buses": "bus",
    "gases": "gas",
    "lenses": "lens",
    "viruses": "virus",
    "bonuses": "bonus",
    "campuses": "campus",
    "censuses": "census",
    "consensuses": "consensus",
    "nexuses": "nexus",
    "apparatuses": "apparatus",
    "surpluses": "surplus",
    "focuses": "focus",
    "radii": "radius",
    "menus": "menu",
    "gurus": "guru",
    "tofus": "tofu",
    "skus": "sku",
    "excuses": "excuse",
    "fuses": "fuse",
    "refuses": "refuse",
    "reuses": "reuse",
    "causes": "cause",
    "clauses": "clause",
    "houses": "house",
    "uses": "use",
    "franchises": "franchise",
    "enterprises": "enterprise",
    "exercises": "exercise",
    "promises": "promise",
    "taxis": "taxi",
    "apis": "api",
    "kpis": "kpi",
    "wikis": "wiki",
    "emojis": "emoji",
    "theses": "thesis",
    "crises": "crisis",
    "synopses": "synopsis",
    "emphases": "emphasis",
    "hypotheses": "hypothesis",
    "parentheses": "parenthesis",
    "oases": "oasis",
    "ellipses": "ellipsis",
    "axes": "axis",
    "pelvises": "pelvis",
    "metropolises": "metropolis",
    "glottises": "glottis",
    "uris": "uri",
    "alibis": "alibi",
    "safaris": "safari",
    "sagas": "saga",
    "yogas": "yoga",
    "regalias": "regalia",
    "schematics": "schematic",
    "statistics": "statistic",
    "diagnostics": "diagnostic",
    "economics": "economics",
    "physics": "physics",
    "electronics": "electronics",
    "mathematics": "mathematics",
    "bayous": "bayou",
    "keys": "key",
    "surveys": "survey",
    "attorneys": "attorney",
    "moneys": "money",
    "posses": "posse",
    "lumens": "lumen",
    "biceps": "biceps",
    "subspecies": "subspecies",
    "clothes": "clothes",
    "userdata": "userdata",
    "geodata": "geodata",
    "electrolyses": "electrolysis",
    "autolyses": "autolysis",
}

# Words with one form (`series`), and names that are singular as they stand
# (`inventory`): `pluralize(singular)` is not the name.
_NOT_A_PLURAL = {p for p, s in TABLE_NAMES.items() if p == s} | {"inventory"}

# Singular nouns that end like a plural: none is changed by `singularize`.
SINGULAR_ALREADY: list[str] = [
    # -is
    "oasis",
    "ellipsis",
    "pelvis",
    "metropolis",
    "basis",
    "analysis",
    "thesis",
    "crisis",
    "axis",
    "diagnosis",
    "synopsis",
    "emphasis",
    "hypothesis",
    "parenthesis",
    "iris",
    "trellis",
    # -us
    "status",
    "bonus",
    "campus",
    "virus",
    "census",
    "consensus",
    "nexus",
    "apparatus",
    "surplus",
    "radius",
    "focus",
    "corpus",
    "syllabus",
    "cactus",
    # -ss, -s
    "address",
    "class",
    "business",
    "process",
    "access",
    "loss",
    "pass",
    "progress",
    "success",
    "lens",
    "bias",
    "alias",
    "canvas",
    "atlas",
    "bus",
    "gas",
    "chaos",
    "arthritis",
    "bronchitis",
    "tennis",
    # -men that is not the plural of -man
    "specimen",
    "regimen",
    "kilolumen",
    # the singulars above
    *dict.fromkeys(TABLE_NAMES.values()),
]

# One form for one and for many: neither function changes them.
UNCHANGED: list[str] = [
    "series",
    "species",
    "news",
    "equipment",
    "sheep",
    "fish",
    "information",
    "audio",
    # English has `datum`, but nobody keys a table named `data` by
    # `datum_id`: the name is its own singular, so the key is `data_id`.
    "data",
    "metadata",
    "event_data",
    # Likewise `media`: the table's key is `media_id` (`medium`, below,
    # still finds it).
    "media",
    # `staff_id`; `staffs` (below) is the plural a table may carry.
    "staff",
    # The pronouns and verbs an English inflector knows (`us` → `me`,
    # `is` → `are`, `this` → `these`) are never what a table name means.
    "us",
    "sales_us",
    "me",
    "i",
    "is",
    "has",
    "this",
    "that",
    "my",
    "her",
    "its",
    "them",
]

# One direction only.
SINGULAR_OF: dict[str, str] = {
    # `basis` is singular; its plural `bases` is also the plural of `base`,
    # and a table named `bases` far more often holds bases than bases-of.
    "basis": "basis",
    "bases": "base",
    "cost_basis": "cost_basis",
    "knowledge_bases": "knowledge_base",
    "staffs": "staff",
    "indexes": "index",
    "schemata": "schema",
    "focus": "focus",
    "corpus": "corpus",
    "syllabus": "syllabus",
    "progress": "progress",
    "radius": "radius",
    "chassis": "chassis",
    # a one-letter alias is not a plural with nothing before the s
    "s": "s",
}
PLURAL_OF: dict[str, str] = {
    "basis": "bases",
    "base": "bases",
    # A column `medium_id` points at a table named `media`.
    "medium": "media",
    "datum": "data",
}


class TestWords:
    @pytest.mark.parametrize(("singular", "plural"), PAIRS)
    def test_plural_to_singular(self, singular: str, plural: str) -> None:
        assert singularize(plural) == singular

    @pytest.mark.parametrize(("singular", "plural"), PAIRS)
    def test_singular_to_plural(self, singular: str, plural: str) -> None:
        assert pluralize(singular) == plural

    @pytest.mark.parametrize(("singular", "plural"), PAIRS)
    def test_a_singular_is_its_own_singular(self, singular: str, plural: str) -> None:
        assert singularize(singular) == singular

    @pytest.mark.parametrize(("singular", "plural"), PAIRS)
    def test_a_plural_is_its_own_plural(self, singular: str, plural: str) -> None:
        assert pluralize(plural) == plural

    @pytest.mark.parametrize(("plural", "singular"), TABLE_NAMES.items())
    def test_table_name_to_key_name(self, plural: str, singular: str) -> None:
        assert singularize(plural) == singular
        # and a table name is not pluralized again
        if plural != "inventory":
            assert pluralize(plural) == plural

    @pytest.mark.parametrize(
        ("plural", "singular"),
        [
            (p, s)
            for p, s in TABLE_NAMES.items()
            # `index` has two plurals and `bases` two singulars: see TestForms.
            if p not in _NOT_A_PLURAL and p not in ("indexes", "bases")
        ],
    )
    def test_key_name_to_table_name(self, plural: str, singular: str) -> None:
        assert pluralize(singular) == plural

    @pytest.mark.parametrize("word", SINGULAR_ALREADY)
    def test_a_singular_noun_is_left_alone(self, word: str) -> None:
        assert singularize(word) == word

    @pytest.mark.parametrize(
        ("singular", "plural"),
        [
            ("oasis", "oases"),
            ("ellipsis", "ellipses"),
            ("basis", "bases"),
            ("analysis", "analyses"),
            ("thesis", "theses"),
            ("crisis", "crises"),
            ("axis", "axes"),
            ("diagnosis", "diagnoses"),
            ("synopsis", "synopses"),
            ("emphasis", "emphases"),
            ("hypothesis", "hypotheses"),
            ("parenthesis", "parentheses"),
            ("pelvis", "pelvises"),
            ("metropolis", "metropolises"),
            ("iris", "irises"),
            ("glottis", "glottises"),
            ("arthritis", "arthritises"),
            ("bronchitis", "bronchitises"),
        ],
    )
    def test_is_nouns(self, singular: str, plural: str) -> None:
        assert pluralize(singular) == plural
        assert singular in singular_forms(plural)
        assert pluralize(plural) == plural
        assert singularize(singular) == singular

    @pytest.mark.parametrize("word", UNCHANGED)
    def test_one_form_for_both(self, word: str) -> None:
        assert singularize(word) == word
        assert pluralize(word) == word

    @pytest.mark.parametrize(("word", "singular"), SINGULAR_OF.items())
    def test_singular_of(self, word: str, singular: str) -> None:
        assert singularize(word) == singular

    @pytest.mark.parametrize(("word", "plural"), PLURAL_OF.items())
    def test_plural_of(self, word: str, plural: str) -> None:
        assert pluralize(word) == plural

    @pytest.mark.parametrize(
        ("word", "singular", "plural"),
        [
            ("Users", "User", "Users"),
            ("USERS", "USER", "USERS"),
            ("ORDER_ITEMS", "ORDER_ITEM", "ORDER_ITEMS"),
            ("Person", "Person", "People"),
            ("ANALYSIS", "ANALYSIS", "ANALYSES"),
            # words the override table answers for keep their case too
            ("Caches", "Cache", "Caches"),
            ("SKUS", "SKU", "SKUS"),
            ("Data", "Data", "Data"),
            ("Event_Data", "Event_Data", "Event_Data"),
            ("orderItems", "orderItem", "orderItems"),
            ("Hierarchies", "Hierarchy", "Hierarchies"),
            ("PEOPLE", "PERSON", "PEOPLE"),
        ],
    )
    def test_case_is_kept(self, word: str, singular: str, plural: str) -> None:
        assert singularize(word) == singular
        assert pluralize(word) == plural

    @pytest.mark.parametrize("word", ["", "_", "users_", "_users", "t1", "a"])
    def test_odd_names_do_not_raise(self, word: str) -> None:
        assert isinstance(singularize(word), str)
        assert isinstance(pluralize(word), str)
        assert singularize("") == "" and pluralize("") == ""

    def test_one_implementation(self) -> None:
        """Everything that guesses a key asks `asql.inflection`."""
        from asql import schema
        from asql.stdlib.rewrites import join_inference

        assert schema.singularize is singularize
        assert schema.pluralize is pluralize
        assert not hasattr(join_inference, "_singularize")
        assert not hasattr(schema, "inflect_engine")


class TestForms:
    """A word with two accepted plurals, or a plural of two words: the
    standard form first, then the others."""

    @pytest.mark.parametrize(
        ("singular", "plurals"),
        [
            ("index", ("indices", "indexes")),
            ("matrix", ("matrices", "matrixes")),
            ("vertex", ("vertices", "vertexes")),
            ("appendix", ("appendices", "appendixes")),
            ("schema", ("schemas", "schemata")),
            ("formula", ("formulas", "formulae")),
            ("cactus", ("cacti", "cactuses")),
            ("focus", ("focuses", "foci")),
            ("radius", ("radii", "radiuses")),
            ("medium", ("media", "mediums")),
            ("criterion", ("criteria", "criterions")),
            ("person", ("people", "persons")),
            ("user", ("users",)),
            ("order_item", ("order_items",)),
            ("tax_index", ("tax_indices", "tax_indexes")),
        ],
    )
    def test_plurals(self, singular: str, plurals: tuple[str, ...]) -> None:
        assert plural_forms(singular) == plurals
        assert pluralize(singular) == plurals[0]
        for plural in plurals:
            # `media` is its own singular first, and `medium`'s plural second
            assert singular in singular_forms(plural)
            if plural != "media":
                assert singularize(plural) == singular
            assert pluralize(plural) == plural
            # from one plural, the others
            assert set(plural_forms(plural)) == set(plurals)

    @pytest.mark.parametrize(
        ("plural", "singulars"),
        [
            ("bases", ("base", "basis")),
            ("axes", ("axis", "axe")),
            ("data", ("data", "datum")),
            ("media", ("media", "medium")),
            ("ellipses", ("ellipsis", "ellipse")),
            ("users", ("user",)),
            ("user", ("user",)),
            ("cost_bases", ("cost_base", "cost_basis")),
            ("INDEXES", ("INDEX",)),
        ],
    )
    def test_singulars(self, plural: str, singulars: tuple[str, ...]) -> None:
        assert singular_forms(plural) == singulars
        assert singularize(plural) == singulars[0]


# table joined to → the key guessed on the other table
GUESSED_KEYS: dict[str, str] = {
    "analysis": "analysis_id",
    "analyses": "analysis_id",
    "status": "status_id",
    "statuses": "status_id",
    "address": "address_id",
    "addresses": "address_id",
    "people": "person_id",
    "categories": "category_id",
    "bonus": "bonus_id",
    "campus": "campus_id",
    "series": "series_id",
    "news": "news_id",
    "data": "data_id",
    # the standard singular, with no schema to check another against
    "criteria": "criterion_id",
    "indexes": "index_id",
    "indices": "index_id",
    "warehouses": "warehouse_id",
    "databases": "database_id",
    "hierarchies": "hierarchy_id",
    "caches": "cache_id",
    "ANALYSIS": "analysis_id",
}


class TestGuessedKeysWithoutSchema:
    @pytest.mark.parametrize(("table", "key"), GUESSED_KEYS.items())
    def test_convention(self, table: str, key: str) -> None:
        condition = resolve_join_condition("orders", table, schema=None)
        assert condition is not None
        assert (condition.left_column, condition.right_column) == (key, "id")

    @pytest.mark.parametrize(("table", "key"), GUESSED_KEYS.items())
    def test_compiled_with_infer_join_keys(self, table: str, key: str) -> None:
        sql = transpile(
            f"from orders & {table} select orders.id",
            settings=CompileSettings(infer_join_keys=True),
        )
        assert f"ON orders.{key} = {table}.id" in sql

    @pytest.mark.parametrize(
        ("table", "key"), [("analysis", "analysis_id"), ("addresses", "address_id")]
    )
    def test_the_error_suggests_the_same_key(self, table: str, key: str) -> None:
        with pytest.raises(ASQLResolutionError) as raised:
            transpile(f"from orders & {table} select orders.id")
        assert f"orders.{key} = {table}.id" in str(raised.value)

    @pytest.mark.parametrize(
        ("table", "column"),
        [
            ("analysis", "analysis_id"),
            ("statuses", "status_id"),
            ("addresses", "address_id"),
            ("people", "person_id"),
            ("categories", "category_id"),
        ],
    )
    def test_on_a_key_column_finds_its_table(self, table: str, column: str) -> None:
        """`on status_id` joins to the table whose singular is the prefix,
        whichever side it is written on."""
        settings = CompileSettings(infer_join_keys=True)
        for query in (
            f"from orders & {table} on {column} select orders.id",
            f"from {table} & orders on {column} select orders.id",
        ):
            sql = transpile(query, settings=settings)
            assert f"orders.{column} = {table}.id" in sql, sql


TABLES = ["analysis", "statuses", "addresses", "people", "categories"]
KEYS = ["analysis_id", "status_id", "address_id", "person_id", "category_id"]


def _schema() -> Schema:
    schema = Schema()
    schema.add_table(Table.from_column_list("orders", ["id", *KEYS]))
    for table in TABLES:
        schema.add_table(Table.from_column_list(table, ["id", "name"]))
    schema.infer_relationships()
    return schema


class TestInferredKeysWithSchema:
    @pytest.mark.parametrize(("table", "key"), list(zip(TABLES, KEYS, strict=True)))
    def test_relationship_is_inferred(self, table: str, key: str) -> None:
        found = _schema().find_relationship("orders", table)
        assert found is not None
        assert (found.from_column, found.to_column) == (key, "id")
        assert found.alias == key.removesuffix("_id")
        assert found.source == "inferred"

    @pytest.mark.parametrize(("table", "key"), list(zip(TABLES, KEYS, strict=True)))
    def test_compiled(self, table: str, key: str) -> None:
        schema = _schema()
        for query in (f"from orders & {table}", f"from {table} & orders"):
            sql = transpile(
                f"{query} select orders.id", settings=CompileSettings(schema=schema)
            )
            assert f"ON orders.{key} = {table}.id" in sql, sql

    @pytest.mark.parametrize(("table", "key"), list(zip(TABLES, KEYS, strict=True)))
    def test_count_of_an_entity(self, table: str, key: str) -> None:
        sql = transpile(
            f"from orders select # {table} as n",
            settings=CompileSettings(schema=_schema()),
        )
        assert f"COUNT(DISTINCT {key}) AS n" in sql

    @pytest.mark.parametrize(
        ("table", "key"),
        [
            ("analysis", "analysis_id"),
            ("statuses", "status_id"),
            ("addresses", "address_id"),
            ("people", "person_id"),
            ("categories", "category_id"),
            ("data", "data_id"),
        ],
    )
    def test_primary_key_named_for_the_table(self, table: str, key: str) -> None:
        assert Table.from_column_list(table, [key, "name"]).get_primary_key() == key

    def _named(self, *tables: str) -> Schema:
        schema = Schema()
        for table in tables:
            schema.add_table(Table.from_column_list(table, ["id"]))
        return schema

    def test_exact_name_first(self) -> None:
        # Each of these is a name some inflector would change.
        for name in ("analysis", "status", "data", "media", "people", "bases"):
            schema = self._named(name, pluralize(name) + "_other")
            assert schema._find_table_by_name(name) == name
        # The exact name wins over its plural and its singular.
        schema = self._named("user", "users")
        assert schema._find_table_by_name("user") == "user"
        assert schema._find_table_by_name("users") == "users"
        assert schema._find_table_by_name("USERS") == "users"

    @pytest.mark.parametrize(
        ("name", "table"),
        [
            ("user", "users"),
            ("status", "statuses"),
            ("address", "addresses"),
            ("analysis", "analyses"),
            ("person", "people"),
            ("category", "categories"),
            ("medium", "media"),
            ("datum", "data"),
            ("index", "indices"),
            ("sku", "skus"),
            ("order_item", "order_items"),
        ],
    )
    def test_then_the_plural(self, name: str, table: str) -> None:
        assert self._named(table)._find_table_by_name(name) == table

    @pytest.mark.parametrize(
        ("name", "table"),
        [
            ("users", "user"),
            ("statuses", "status"),
            ("addresses", "address"),
            ("analyses", "analysis"),
            ("people", "person"),
            ("categories", "category"),
            ("indexes", "index"),
            ("caches", "cache"),
        ],
    )
    def test_then_the_singular(self, name: str, table: str) -> None:
        assert self._named(table)._find_table_by_name(name) == table

    @pytest.mark.parametrize(
        ("name", "table"),
        [
            ("index", "indexes"),
            ("index", "indices"),
            ("matrix", "matrixes"),
            ("vertex", "vertexes"),
            ("appendix", "appendixes"),
            ("schema", "schemata"),
            ("formula", "formulae"),
            ("formula", "formulas"),
            ("cactus", "cactuses"),
            ("focus", "foci"),
            ("radius", "radiuses"),
            ("medium", "mediums"),
            ("criterion", "criterions"),
            ("person", "persons"),
            # from one plural to the other
            ("indexes", "indices"),
            ("indices", "indexes"),
            # and to either singular
            ("bases", "basis"),
            ("bases", "base"),
            ("data", "datum"),
            ("criteria", "criterion"),
        ],
    )
    def test_every_accepted_form(self, name: str, table: str) -> None:
        assert self._named(table, "orders")._find_table_by_name(name) == table

    def test_standard_form_before_the_others(self) -> None:
        schema = self._named("indices", "indexes")
        assert schema._find_table_by_name("index") == "indices"
        schema = self._named("base", "basis")
        assert schema._find_table_by_name("bases") == "base"

    @pytest.mark.parametrize(
        ("table", "key"),
        [
            ("indexes", "index_id"),
            ("indices", "index_id"),
            ("schemata", "schema_id"),
            ("criteria", "criterion_id"),
            ("criteria", "criteria_id"),
            ("bases", "basis_id"),
            ("bases", "base_id"),
            ("data", "datum_id"),
            ("data", "data_id"),
            ("media", "medium_id"),
            ("foci", "focus_id"),
        ],
    )
    def test_inferred_through_any_form(self, table: str, key: str) -> None:
        schema = Schema()
        schema.add_table(Table.from_column_list("orders", ["id", key]))
        schema.add_table(Table.from_column_list(table, ["id", "name"]))
        schema.infer_relationships()
        found = schema.find_relationship("orders", table)
        assert found is not None and found.from_column == key
        sql = transpile(
            f"from orders & {table} select orders.id",
            settings=CompileSettings(schema=schema),
        )
        assert f"ON orders.{key} = {table}.id" in sql
        # the table's own key, named for any of its singulars
        assert Table.from_column_list(table, [key, "name"]).get_primary_key() == key

    def test_plural_before_singular(self) -> None:
        # `bases` is the plural of `basis` and has the singular `base`.
        schema = self._named("bases", "basi")
        assert schema._find_table_by_name("basis") == "bases"

    def test_a_form_that_is_no_table_is_not_returned(self) -> None:
        schema = self._named("orders")
        for name in ("user", "users", "analysis", "status", "data", ""):
            assert schema._find_table_by_name(name) is None


class TestAnyFormWithoutARelationship:
    """The two places that match a key to a table by name alone, with no
    relationship to read: `# <entity>` by the key's name, and `on <key>`."""

    @pytest.mark.parametrize(
        ("entity", "key"),
        [
            ("users", "user_id"),
            ("bases", "base_id"),
            ("bases", "basis_id"),
            ("data", "data_id"),
            ("data", "datum_id"),
            ("media", "medium_id"),
            ("axes", "axe_id"),
            # the table's name as it stands, as for its own primary key
            ("criteria", "criteria_id"),
            ("criteria", "criterion_id"),
            ("users", "users_id"),
        ],
    )
    def test_count_of_an_entity_by_the_name_of_its_key(
        self, entity: str, key: str
    ) -> None:
        # No `infer_relationships()`: only the convention is left.
        schema = Schema()
        schema.add_table(Table.from_column_list("orders", ["id", key]))
        schema.add_table(Table.from_column_list(entity, ["id", "name"]))
        assert not schema.relationships
        sql = transpile(
            f"from orders select # {entity} as n",
            settings=CompileSettings(schema=schema),
        )
        assert f"COUNT(DISTINCT {key}) AS n" in sql

    def test_count_takes_the_usual_form_first(self) -> None:
        schema = Schema()
        schema.add_table(
            Table.from_column_list("orders", ["id", "basis_id", "base_id", "bases_id"])
        )
        schema.add_table(Table.from_column_list("bases", ["id"]))
        sql = transpile(
            "from orders select # bases as n", settings=CompileSettings(schema=schema)
        )
        assert "COUNT(DISTINCT base_id) AS n" in sql

    @pytest.mark.parametrize(
        ("table", "key"),
        [
            ("bases", "base_id"),
            ("bases", "basis_id"),
            ("data", "data_id"),
            ("data", "datum_id"),
            ("media", "medium_id"),
            ("axes", "axe_id"),
        ],
    )
    def test_on_a_key_of_any_singular(self, table: str, key: str) -> None:
        settings = CompileSettings(infer_join_keys=True)
        for query in (
            f"from orders & {table} on {key} select orders.id",
            f"from {table} & orders on {key} select orders.id",
        ):
            sql = transpile(query, settings=settings)
            assert f"orders.{key} = {table}.id" in sql, sql
        condition = resolve_join_condition("orders", table, None, hint_column=key)
        assert condition is not None
        assert (condition.left_table, condition.right_table) == ("orders", table)


class TestDbtManifestRefs:
    """A ref from one model to another is a relationship when the model has
    the `<singular>_id` column: the singular is the same one as everywhere."""

    @pytest.mark.parametrize(
        ("table", "key"),
        [
            ("users", "user_id"),
            ("addresses", "address_id"),
            ("categories", "category_id"),
            ("people", "person_id"),
            ("statuses", "status_id"),
            ("analysis", "analysis_id"),
            ("status", "status_id"),
        ],
    )
    def test_ref_key(self, tmp_path: Path, table: str, key: str) -> None:
        def model(name: str, columns: list[str], refs: list[str]) -> dict[str, object]:
            return {
                "resource_type": "model",
                "name": name,
                "columns": {c: {"name": c} for c in columns},
                "depends_on": {"nodes": [f"model.shop.{r}" for r in refs]},
            }

        manifest = {
            "nodes": {
                "model.shop.orders": model("orders", ["id", key], [table]),
                f"model.shop.{table}": model(table, ["id"], []),
            },
            "sources": {},
        }
        path = tmp_path / "manifest.json"
        path.write_text(json.dumps(manifest))
        schema = Schema._from_dbt_manifest(path, infer_relationships=False)
        found = schema.find_relationship("orders", table)
        assert found is not None, schema.relationships
        assert (found.from_column, found.alias) == (key, key.removesuffix("_id"))
        assert found.source == "explicit"
