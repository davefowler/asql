"""The editor schema covers the language, and the language covers the schema.

The schema is `asql/ui-metadata.json`, generated from the registry and the
hand-written overlay (`asql/ui-overlay.json`) by `asql.ui_schema`;
`tests/test_ui_metadata_generated.py` checks the generation itself.
"""

import json
from pathlib import Path

import pytest

from asql.ui_schema import get_schema


def get_all_schema_functions():
    """Get all function names from ui-metadata.json (flattened across categories).

    Returns:
        tuple: (primary_funcs set, all_with_aliases set)
        - primary_funcs: Set of primary function names (uppercase)
        - all_with_aliases: Set of all function names including aliases (uppercase)
    """
    schema = get_schema()
    functions = schema.get("functions", {})

    primary_funcs = set()
    all_with_aliases = set()

    for _category, funcs in functions.items():
        for func_name, func_data in funcs.items():
            upper_name = func_name.upper()
            primary_funcs.add(upper_name)
            all_with_aliases.add(upper_name)

            # Include aliases
            aliases = func_data.get("aliases", [])
            for alias in aliases:
                all_with_aliases.add(alias.upper())

    return primary_funcs, all_with_aliases


def get_all_schema_aggregates():
    """Get all aggregate names from ui-metadata.json.

    Returns:
        tuple: (primary_aggs set, all_with_aliases set)
    """
    schema = get_schema()
    aggregates = schema.get("aggregates", {})

    primary_aggs = set()
    all_with_aliases = set()

    for agg_name, agg_data in aggregates.items():
        upper_name = agg_name.upper()
        primary_aggs.add(upper_name)
        all_with_aliases.add(upper_name)

        # Include aliases
        aliases = agg_data.get("aliases", [])
        for alias in aliases:
            all_with_aliases.add(alias.upper())

    return primary_aggs, all_with_aliases


class TestTransformsSync:
    """Test that schema transforms match the registered pipeline steps."""

    def test_all_parser_transforms_in_schema(self):
        """Every parser transform should have a schema entry."""
        from asql.dialect import ASQLParser

        schema = get_schema()
        schema_transforms = set(schema["transforms"].keys())

        # Get parser transforms, normalize to lowercase with underscores
        parser_transforms = set()
        for key in ASQLParser.STEPS:
            # Skip internal ASQL_ prefixed keys (these are implementation details)
            if key.startswith("ASQL_"):
                continue
            # Normalize: "ORDER BY" -> "order_by", "WHERE" -> "where"
            normalized = key.lower().replace(" ", "_")
            parser_transforms.add(normalized)

        missing_in_schema = parser_transforms - schema_transforms
        assert not missing_in_schema, (
            f"Parser transforms missing from ui-metadata.json: {missing_in_schema}"
        )

    def test_all_schema_transforms_in_parser(self):
        """Every schema transform should exist in parser."""
        from asql.dialect import ASQLParser

        schema = get_schema()
        schema_transforms = set(schema["transforms"].keys())

        # 'from' is a special case - it's the starting point of a query, not a transform
        # in the pipeline sense. It's handled by the base parser, not a registered step.
        schema_transforms.discard("from")

        # Build set of normalized parser transforms
        parser_transforms = set()
        for key in ASQLParser.STEPS:
            if key.startswith("ASQL_"):
                continue
            normalized = key.lower().replace(" ", "_")
            parser_transforms.add(normalized)

        extra_in_schema = schema_transforms - parser_transforms
        assert not extra_in_schema, (
            f"Schema transforms not in parser: {extra_in_schema}"
        )

    def test_transform_keywords_match(self):
        """Schema keywords should match what parser expects."""
        from asql.dialect import ASQLParser

        schema = get_schema()

        for transform_name, transform_data in schema["transforms"].items():
            # Skip 'from' - it's handled by base parser, not a registered step
            if transform_name == "from":
                continue

            keywords = transform_data.get("keywords", [])
            if not keywords:
                continue

            # Check that at least one keyword is recognized by parser
            parser_keys = {k.upper() for k in ASQLParser.STEPS}
            found = any(
                kw.upper() in parser_keys or kw.upper().replace(" ", "_") in parser_keys
                for kw in keywords
            )

            # Allow transforms that use SQL keywords (JOIN, LEFT, etc) which go through different paths
            sql_join_keywords = {"LEFT", "RIGHT", "FULL", "CROSS", "JOIN"}
            is_sql_keyword = any(kw.upper() in sql_join_keywords for kw in keywords)

            assert found or is_sql_keyword, (
                f"Transform '{transform_name}' keywords {keywords} not found in parser"
            )


class TestJoinsSync:
    """Test that schema joins match parser join handling."""

    def test_all_join_types_have_symbols(self):
        """Each join type should have a symbol defined."""
        schema = get_schema()

        for join_name, join_data in schema["joins"].items():
            assert "symbol" in join_data, f"Join '{join_name}' missing symbol"
            assert "kind" in join_data, f"Join '{join_name}' missing kind"

    def test_join_symbols_are_valid(self):
        """Join symbols should be the expected ASQL symbols."""
        schema = get_schema()

        expected_symbols = {"&", "&?", "?&", "?&?", "*"}
        actual_symbols = {j["symbol"] for j in schema["joins"].values()}

        assert actual_symbols == expected_symbols, (
            f"Unexpected join symbols. Expected {expected_symbols}, got {actual_symbols}"
        )


class TestOperatorsSync:
    """Test that schema operators are complete."""

    def test_comparison_operators_complete(self):
        """Schema should have all standard comparison operators."""
        schema = get_schema()
        comparison = schema["operators"]["comparison"]

        expected = {">", ">=", "<", "<=", "=", "!="}
        actual = set(comparison.keys())

        missing = expected - actual
        assert not missing, f"Missing comparison operators: {missing}"

    def test_string_operators_match_parser(self):
        """String operators in schema should match parser's string_ops dict."""

        schema = get_schema()
        schema_ops = set(schema["operators"]["string"].keys())

        # Get string operators from parser (defined in _parse_comparison)
        # These are the token sequences the parser recognizes
        parser_ops = {
            "contains",  # ("CONTAINS",)
            "icontains",  # ("ICONTAINS",)
            "starts with",  # ("STARTS", "WITH")
            "istarts with",  # ("ISTARTS", "WITH")
            "ends with",  # ("ENDS", "WITH")
            "iends with",  # ("IENDS", "WITH")
            "matches",  # ("MATCHES",)
        }

        missing_in_schema = parser_ops - schema_ops
        extra_in_schema = schema_ops - parser_ops

        assert not missing_in_schema, (
            f"Parser string ops missing from schema: {missing_in_schema}"
        )
        assert not extra_in_schema, (
            f"Schema string ops not in parser: {extra_in_schema}"
        )

    def test_string_operators_say_what_they_do(self):
        """Each string operator carries its registration's description."""
        schema = get_schema()
        string_ops = schema["operators"]["string"]

        for op_name, op_data in string_ops.items():
            assert op_data["description"], op_name
            assert op_data["position"] == "infix", op_name


class TestAggregatesSync:
    """Test that schema aggregates are complete."""

    def test_basic_aggregates_present(self):
        """Schema should have all basic aggregate functions."""
        schema = get_schema()
        aggregates = schema["aggregates"]

        expected = {"count", "sum", "avg", "min", "max"}
        actual = set(aggregates.keys())

        missing = expected - actual
        assert not missing, f"Missing basic aggregates: {missing}"

    def test_aggregates_have_labels(self):
        """Each aggregate should have a label and description."""
        schema = get_schema()

        for name, agg in schema["aggregates"].items():
            assert "label" in agg, f"Aggregate '{name}' missing label"
            assert "description" in agg, f"Aggregate '{name}' missing description"


class TestFunctionsSync:
    """Test that schema functions are complete."""

    def test_asql_functions_in_schema(self):
        """ASQL-specific functions should be in schema."""

        schema = get_schema()
        functions = schema.get("functions", {})

        # Flatten all function names from schema
        schema_funcs = set()
        for _category, funcs in functions.items():
            for func_name in funcs:
                schema_funcs.add(func_name.upper())

        # Check key ASQL functions are present (not all aliases, just primary ones)
        expected_asql_funcs = {
            "DAYS_SINCE",
            "WEEKS_SINCE",
            "MONTHS_SINCE",
            "YEARS_SINCE",
            "HOURS_SINCE",
            "MINUTES_SINCE",
            "SECONDS_SINCE",
            "DAYS_UNTIL",
            "WEEKS_UNTIL",
            "MONTHS_UNTIL",
            "YEARS_UNTIL",
            "HOURS_UNTIL",
            "MINUTES_UNTIL",
            "SECONDS_UNTIL",
            "RUNNING_SUM",
            "RUNNING_AVG",
            "RUNNING_COUNT",
            "RUNNING_MIN",
            "RUNNING_MAX",
            "ROLLING_SUM",
            "ROLLING_AVG",
            "ROLLING_COUNT",
            "ROLLING_MIN",
            "ROLLING_MAX",
            "FILL_FORWARD",
            "FILL_BACKWARD",
            "ARG_MAX",
            "ARG_MIN",
            "BUCKET",
        }

        for func in expected_asql_funcs:
            assert func in schema_funcs, f"ASQL function '{func}' missing from schema"

    def test_function_categories_exist(self):
        """Functions should be organized by category."""
        schema = get_schema()
        functions = schema.get("functions", {})

        expected_categories = {
            "date",
            "string",
            "math",
            "conditional",
            "window",
            "special",
        }
        actual_categories = set(functions.keys())

        missing = expected_categories - actual_categories
        assert not missing, f"Missing function categories: {missing}"

    def test_functions_have_required_fields(self):
        """Each function should have label, description, args."""
        schema = get_schema()
        functions = schema.get("functions", {})

        for category, funcs in functions.items():
            for name, func in funcs.items():
                assert "label" in func, f"Function '{category}.{name}' missing label"
                assert "description" in func, (
                    f"Function '{category}.{name}' missing description"
                )
                assert "args" in func, f"Function '{category}.{name}' missing args"

    def test_asql_function_registry_in_schema(self):
        """Every registered function should have a ui-metadata.json entry.

        This ensures the central function registry is completely documented.
        Aliases are allowed to map to a primary function entry.
        """
        from asql.stdlib import REGISTRY

        _, functions = get_all_schema_functions()
        _, aggregates = get_all_schema_aggregates()

        # Every registered name: a function, an aggregate, or an alias of one
        registry_funcs = set(REGISTRY.function_builders())
        missing = registry_funcs - functions - aggregates
        assert not missing, (
            f"Registered functions missing from ui-metadata.json: {missing}\n"
            "Run `just ui-metadata`"
        )

    def test_natural_agg_funcs_in_schema(self):
        """Every natural function should be in ui-metadata.json.

        These functions support natural syntax like 'sum amount'.
        """
        from asql.stdlib import REGISTRY

        _, all_with_aliases = get_all_schema_functions()
        _primary_aggs, agg_with_aliases = get_all_schema_aggregates()

        # Combine functions and aggregates
        all_schema = all_with_aliases | agg_with_aliases

        # Get all natural agg function names
        natural_funcs = set(REGISTRY.natural_functions())

        # Each natural function should be in schema (as primary or alias)
        missing = natural_funcs - all_schema
        assert not missing, (
            f"Natural functions missing from ui-metadata.json: {missing}\n"
            "Run `just ui-metadata`"
        )

    def test_aggregate_aliases_documented(self):
        """Aggregate aliases should be documented in ui-metadata.json."""
        schema = get_schema()
        aggregates = schema.get("aggregates", {})

        # These are the expected aliases based on the parser
        expected_aliases = {
            "sum": ["total"],
            "avg": ["average"],
            "min": ["minimum"],
            "max": ["maximum"],
        }

        for agg_name, expected in expected_aliases.items():
            if agg_name in aggregates:
                actual = aggregates[agg_name].get("aliases", [])
                for alias in expected:
                    assert alias in actual, (
                        f"Aggregate '{agg_name}' missing alias '{alias}' in ui-metadata.json"
                    )

    def test_prior_and_next_are_functions_of_their_own(self):
        """`prior` and `next` are registered functions (their offset defaults
        to 1), listed beside SQL's `lag` and `lead`, not as names for them."""
        window_funcs = get_schema()["functions"]["window"]

        assert {"prior", "next", "lag", "lead"} <= set(window_funcs)
        assert "aliases" not in window_funcs["lag"]
        assert "aliases" not in window_funcs["lead"]


class TestSchemaStructure:
    """Test overall schema structure."""

    def test_required_top_level_keys(self):
        """Schema should have all required sections."""
        schema = get_schema()

        required = ["operators", "transforms", "joins", "aggregates"]
        for key in required:
            assert key in schema, f"Schema missing required section: {key}"

    def test_transforms_have_required_fields(self):
        """Each transform should have label, category, description."""
        schema = get_schema()

        for name, transform in schema["transforms"].items():
            assert "label" in transform, f"Transform '{name}' missing label"
            assert "category" in transform, f"Transform '{name}' missing category"
            assert "description" in transform, f"Transform '{name}' missing description"

    def test_aggregates_have_labels(self):
        """Each aggregate should have a label."""
        schema = get_schema()

        for name, agg in schema["aggregates"].items():
            assert "label" in agg, f"Aggregate '{name}' missing label"

    def test_schema_is_valid_json(self):
        """Schema should be valid JSON (no trailing commas, etc)."""
        schema_path = Path(__file__).parent.parent / "asql" / "ui-metadata.json"

        # This will raise if JSON is invalid
        with open(schema_path) as f:
            json.load(f)


class TestUISchemaModule:
    """Test that ui_schema.py correctly loads the JSON."""

    def test_get_schema_returns_dict(self):
        """get_schema should return the full schema dict."""
        from asql.ui_schema import get_schema

        schema = get_schema()
        assert isinstance(schema, dict)
        assert "transforms" in schema

    def test_get_operation_schema(self):
        """get_operation_schema should return transform data."""
        from asql.ui_schema import get_operation_schema

        where_schema = get_operation_schema("where")
        assert where_schema.get("label") == "Filter"
        assert where_schema.get("category") == "filter"

    def test_list_all_operations(self):
        """list_all_operations should return all transforms."""
        from asql.ui_schema import list_all_operations

        ops = list_all_operations()
        assert isinstance(ops, list)
        assert len(ops) > 0

        op_types = {op["type"] for op in ops}
        assert "where" in op_types
        assert "select" in op_types
        assert "join" in op_types

    def test_transforms_schema_populated(self):
        """Transforms should be populated from JSON."""
        from asql.ui_schema import get_schema

        transforms = get_schema()["transforms"]
        assert isinstance(transforms, dict)
        assert len(transforms) > 0
        assert "where" in transforms


class TestRegistryIsTheSourceOfTruth:
    """Facts the editor metadata repeats from the registry must agree with it."""

    @staticmethod
    def _entries() -> dict:
        schema = get_schema()
        entries: dict = {}
        for functions in schema.get("functions", {}).values():
            entries.update(functions)
        for name, entry in schema.get("aggregates", {}).items():
            entries.setdefault(name, entry)
        return entries

    def test_aliases_and_paren_free_forms_come_from_the_registry(self):
        from asql.stdlib import REGISTRY

        entries = self._entries()
        for function in REGISTRY.describe()["functions"]:
            name = function["name"]
            entry = entries[name]
            assert entry.get("aliases", []) == function["aliases"], name
            paren_free = function["natural"] or function["spoken"]
            assert bool(entry.get("natural_syntax")) == paren_free, name

    def test_every_standard_function_has_prose(self):
        """A standard function without an entry would land under "plugin"."""
        from asql.ui_schema import PLUGIN_CATEGORY

        assert PLUGIN_CATEGORY not in get_schema()["functions"]
        assert all(
            entry["description"]
            for entry in get_schema()["operators"].get("words", {}).values()
        )

    def test_a_plugin_appears_in_the_schema(self):
        import asql
        from asql.stdlib import REGISTRY
        from asql.ui_schema import PLUGIN_CATEGORY

        plugin = asql.Plugin("words")
        plugin.macro("safe_divide(a, b)", "a / nullif(b, 0)")

        @plugin.function(aliases=["share"])
        def pct(num, den):
            """Share of a total, in percent."""
            return num / den

        @plugin.step("top", writes=())
        def top(lowering, query, operands):
            """Keep the first rows by a key."""
            return query

        @plugin.operator("within range")
        def within(left, right):
            """Whether a value lies in a range."""
            return left

        schema = get_schema(REGISTRY.extended([plugin]))
        added = schema["functions"][PLUGIN_CATEGORY]
        assert added["pct"] == {
            "label": "pct",
            "description": "Share of a total, in percent.",
            "args": ["num", "den"],
            "returns": "any",
            "asql_only": True,
            "aliases": ["share"],
        }
        assert added["safe_divide"]["description"] == (
            "safe_divide(a, b) = a / nullif(b, 0)"
        )
        assert schema["transforms"]["top"]["description"] == (
            "Keep the first rows by a key."
        )
        assert schema["operators"]["words"]["within range"]["position"] == "infix"
        # the standard schema is untouched
        assert "top" not in get_schema()["transforms"]

    def test_playground_vocabulary_is_generated(self):
        from asql.editor import VOCABULARY_JS, vocabulary_js

        assert VOCABULARY_JS.read_text() == vocabulary_js(), (
            "asql-vocabulary.js is out of date: run `just vocabulary`"
        )

    def test_vscode_grammar_is_generated(self):
        import re

        from asql.editor import VSCODE_GRAMMAR, vscode_grammar, vscode_grammar_json

        assert VSCODE_GRAMMAR.read_text() == vscode_grammar_json(), (
            "asql.tmLanguage.json is out of date: run `just vocabulary`"
        )
        repository = vscode_grammar()["repository"]
        steps = re.compile(repository["steps"]["patterns"][0]["match"])
        assert steps.findall("from t GROUP   BY a") == ["from", "GROUP   BY"]
        assert steps.findall("from t stash as x") == ["from", "stash"]
        functions = re.compile(repository["functions"]["patterns"][0]["match"])
        assert functions.search("select days_since(d)").group(1) == "days_since"
        assert not functions.search("select days_since")
        for group in repository.values():
            for pattern in group["patterns"]:
                for key in ("match", "begin", "end"):
                    if key in pattern:
                        re.compile(pattern[key])

    def test_vocabulary_follows_a_plugin(self):
        import asql
        from asql.editor import vocabulary
        from asql.stdlib import REGISTRY

        plugin = asql.Plugin("words")
        plugin.macro("safe_divide(a, b)", "a / nullif(b, 0)")
        plugin.step("top", writes=())(lambda lowering, q, operands: q)
        plugin.operator("within range")(lambda left, right: left)
        words = vocabulary(REGISTRY.extended([plugin]))
        assert "safe_divide" in words["functions"]
        assert {"top", "within", "range"} <= set(words["keywords"])

    def test_docs_vocabulary_is_generated(self):
        from asql.editor import DOCS_VOCABULARY_JS, vocabulary_js

        assert DOCS_VOCABULARY_JS.read_text() == vocabulary_js(), (
            "docs/static/asql-vocabulary.js is out of date: run `just vocabulary`"
        )

    @staticmethod
    def _words_written_into(text: str) -> set[str]:
        """The words and phrases of the language that a highlighter script
        spells out itself, however it lays them out."""
        import re

        from asql.editor import vocabulary

        words = vocabulary()
        named = {
            *words["functions"],
            *words["builtins"],
            *words["keywords"],
            *words["grammar"],
            *words["phrases"],
            *(word for phrase in words["phrases"] for word in phrase.split()),
        }
        # CodeMirror and highlight.js style names that are also ASQL words,
        # and the literal `null` (of `is null`).
        styles = {"number", "def", "null"}
        # Comments describe the language in its own words.
        code = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        code = "\n".join(
            line for line in code.splitlines() if not line.lstrip().startswith("//")
        )
        found: set[str] = set()
        # A quoted word or phrase, in either case: `'sum'`, `'GROUP BY'`.
        found |= set(re.findall(r"""['"]([A-Za-z_ ]+)['"]""", code))
        # A word as the key of a set: `{ from: true, sum: 1 }`.
        found |= set(re.findall(r"([A-Za-z_]+)\s*:\s*(?:true|1)\b", code))
        # A word spelled into a pattern: `/^group\s+by/`, `(sum|avg)`.
        found |= set(
            re.findall(r"(?<![A-Za-z_.$])([A-Za-z_]+)(?=\\+s[+*]|\|[A-Za-z(])", code)
        )
        found |= set(re.findall(r"(?:\\+s[+*]|[A-Za-z)]\|)([A-Za-z_]+)", code))
        # What a regex literal spells, escapes and character classes aside:
        # `/^group by/i`.
        for literal in re.findall(
            r"/(?![/*\s])((?:\\.|\[(?:\\.|[^\]\n])*\]|[^/\\\n\[])+)/[gimsuy]*", code
        ):
            bare = re.sub(r"\\.|\[(?:\\.|[^\]])*\]", "\x00", literal)
            for run in re.findall(r"[A-Za-z_]+(?: [A-Za-z_]+)*", bare):
                found |= {run, *run.split()}
        return ({word.lower() for word in found} & named) - styles

    def test_the_highlighters_keep_no_word_list_of_their_own(self):
        """The playground's CodeMirror mode and the docs' highlight.js
        language read their words from the vocabulary script; a name written
        into either is a second list that will go stale."""
        from asql.editor import DOCS_VOCABULARY_JS, VOCABULARY_JS

        for script in (
            VOCABULARY_JS.with_name("asql-mode.js"),
            DOCS_VOCABULARY_JS.with_name("asql-lang.js"),
        ):
            text = script.read_text()
            assert "ASQL_VOCABULARY" in text
            written = self._words_written_into(text)
            assert not written, f"{script.name} spells out {sorted(written)}"

    @pytest.mark.parametrize(
        ("added", "caught"),
        [
            ("const more = ['group by', 'not in'];", {"group by", "not in"}),
            ("const more = { from: true, sum: true };", {"from", "sum"}),
            ("const more = ['FROM', 'Sum'];", {"from", "sum"}),
            ("if (stream.match(/^group by/i)) return 'keyword';", {"group by"}),
            ("const more = [\n  'from',\n  'sum'\n];", {"from", "sum"}),
            ("const more = /^(sum|avg)\\b/;", {"sum", "avg"}),
        ],
    )
    def test_a_word_list_added_to_a_highlighter_is_caught(self, added, caught):
        from asql.editor import VOCABULARY_JS

        text = VOCABULARY_JS.with_name("asql-mode.js").read_text()
        assert caught <= self._words_written_into(f"{text}\n{added}\n")

    def test_vocabulary_names_every_word_once(self):
        from asql.editor import vocabulary
        from asql.stdlib import REGISTRY

        words = vocabulary()
        assert set(words) == {"keywords", "phrases", "functions", "grammar", "builtins"}
        # A relative date, for each unit the syntax reads.
        assert {"day ago", "days ago", "hours ago"} <= set(words["phrases"])
        assert "quarters ago" not in words["phrases"]
        # A word the registry names is not also written as a grammar word,
        # and SQL's functions are the ones the registry does not register.
        assert not set(words["grammar"]) & set(words["keywords"])
        assert not set(words["builtins"]) & set(words["functions"])
        assert {"group by", "order by", "starts with", "day of week"} <= set(
            words["phrases"]
        )
        assert {"coalesce", "upper", "row_number"} <= set(words["builtins"])
        described = REGISTRY.describe()
        assert set(words["functions"]) == {
            name
            for function in described["functions"]
            for name in (function["name"], *function["aliases"])
        }

    def test_tokenizer_keywords_are_grammar_words_or_registered_join_symbols(self):
        """The tokenizer's table is fixed when the module is imported. What
        it adds to sqlglot's is checked here against the registry: a word is
        one of the grammar's, a symbol the token of a registered join step."""
        from sqlglot.tokens import Tokenizer

        from asql.dialect.tokenizer import ASQLTokenizer
        from asql.editor import GRAMMAR_WORDS
        from asql.stdlib import REGISTRY

        added = {
            text: token
            for text, token in ASQLTokenizer.KEYWORDS.items()
            if Tokenizer.KEYWORDS.get(text) is not token
        }
        words = {text.lower() for text in added if text.isalpha()}
        symbols = {text for text in added if not text.isalpha()}
        assert words <= set(GRAMMAR_WORDS)
        step_tokens = {step.token for step in REGISTRY.steps.values() if step.token}
        assert {added[symbol] for symbol in symbols} <= step_tokens
        assert symbols <= {join["symbol"] for join in get_schema()["joins"].values()}
        assert words | symbols == {"otherwise", "?&?", "&?", "?&"}

    def test_name_tables_kept_for_speed_agree_with_the_registry(self):
        """Module-level name sets that passes and printers test membership
        in: each names registered functions, and the printer's set of unit
        functions is the builders' table."""
        from asql import functions
        from asql.dialect import generator
        from asql.stdlib import REGISTRY
        from asql.stdlib.rewrites import spine_helpers

        registered = {name.lower() for name in REGISTRY.function_builders()}
        truncations = {name.lower() for name in functions.DATE_TRUNC_FUNCS}
        assert truncations <= registered
        assert {
            name for name in truncations if not name.startswith("week_")
        } == generator._TRUNC_UNIT_FUNCTIONS
        # `date_trunc` is SQL's; the rest are the units a date spine can step by.
        assert spine_helpers.DATE_TRUNC_FUNCTIONS - {"date_trunc"} <= truncations
        assert spine_helpers.DATE_TRUNC_FUNCTIONS - {"date_trunc"} == set(
            spine_helpers.TRUNC_TO_INTERVAL
        )

    def test_grammar_phrases_are_in_the_vocabulary(self):
        from asql.editor import GRAMMAR_PHRASES, vocabulary

        phrases = set(vocabulary()["phrases"])
        assert set(GRAMMAR_PHRASES) <= phrases
        assert {"not in", "is not null", "stash as", "group by"} <= phrases

    def test_vscode_function_pattern_names_no_step(self):
        """The steps pattern is tried first, so a step's word in the function
        pattern could never match."""
        import re

        from asql.editor import vscode_grammar

        repository = vscode_grammar()["repository"]
        steps = re.compile(repository["steps"]["patterns"][0]["match"])
        functions = repository["functions"]["patterns"][0]["match"]
        listed = re.search(r"\\b\((.*?)\)", functions).group(1).split("|")
        assert len(listed) > 50
        taken = [name for name in listed if steps.fullmatch(name)]
        assert not taken, taken
        assert "coalesce" in listed and "days_since" in listed
