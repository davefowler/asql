"""Singular and plural of table names (`asql.schema.singularize`,
`pluralize`), and the join keys the compiler guesses from them.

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
from asql.schema import Schema, Table, pluralize, singularize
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
        """The passes that guess keys ask `asql.schema`, and nothing else."""
        from asql.stdlib.rewrites import count_entity, join_inference

        assert count_entity.singularize is singularize
        assert join_inference.singularize is singularize
        assert not hasattr(join_inference, "_singularize")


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

    def test_plural_before_singular(self) -> None:
        # `bases` is the plural of `basis` and has the singular `base`.
        schema = self._named("bases", "basi")
        assert schema._find_table_by_name("basis") == "bases"

    def test_a_form_that_is_no_table_is_not_returned(self) -> None:
        schema = self._named("orders")
        for name in ("user", "users", "analysis", "status", "data", ""):
            assert schema._find_table_by_name(name) is None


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
