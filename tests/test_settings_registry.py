"""The settings objects are views over the registry: no list of their own.

`CompileSettings` and `StyleConfig` (`asql/config.py`) hold the names, the
defaults and the validation of nothing; each is read from the `Setting`s a
plugin registered (`asql/stdlib/settings.py` for ASQL's own).
"""

from __future__ import annotations

import pytest
import sqlglot

import asql
from asql.config import PRESETS, ASQLConfig, CompileSettings, StyleConfig
from asql.core import Context
from asql.stdlib import REGISTRY


def _names(group: str) -> set[str]:
    return {name for name, s in REGISTRY.settings.items() if s.group == group}


def _region() -> asql.Plugin:
    plugin = asql.Plugin("region")
    plugin.setting("region", "eu", choices=("eu", "us"))
    plugin.setting("indent", 2, group="style")
    return plugin


REGION = _region()


def _labels() -> asql.Plugin:
    plugin = asql.Plugin("labels")
    plugin.setting("labels", {})
    return plugin


LABELS = _labels()


class TestTheViewsFollowTheRegistry:
    @pytest.mark.parametrize(
        ("view", "group"), [(CompileSettings, "compile"), (StyleConfig, "style")]
    )
    def test_every_setting_of_the_group_is_an_attribute(self, view, group):
        settings = view()
        assert set(view.names()) == _names(group)
        for name in _names(group):
            assert getattr(settings, name) == REGISTRY.settings[name].default

    def test_a_setting_registered_without_a_field_is_there(self):
        # `ignore_diagnostics` and `auto_spine` had no field in the dataclass.
        assert CompileSettings().ignore_diagnostics == ""
        assert CompileSettings(auto_spine=False).auto_spine is False

    def test_a_name_no_setting_has_is_refused(self):
        with pytest.raises(TypeError, match="week_strat"):
            CompileSettings(week_strat="sunday")
        with pytest.raises(AttributeError, match="week_strat"):
            _ = CompileSettings().week_strat
        with pytest.raises(AttributeError, match="week_strat"):
            CompileSettings().week_strat = "sunday"
        # A compile setting is not a style option, and the reverse.
        with pytest.raises(TypeError):
            StyleConfig(week_start="sunday")
        assert not hasattr(StyleConfig(), "limit_keyword")

    def test_a_mapping_default_is_not_shared(self):
        one, other = CompileSettings(), CompileSettings()
        one.alias_prefixes["count"] = "num"
        assert other.alias_prefixes == {}
        assert REGISTRY.settings["alias_prefixes"].default == {}

    def test_a_plugin_setting_is_an_attribute(self):
        registry = REGISTRY.extended([REGION])
        settings = CompileSettings.from_dict({"region": "us"}, registry=registry)
        assert settings.region == "us"
        assert CompileSettings.from_dict({}, registry=registry).region == "eu"
        assert StyleConfig.from_dict({}, registry=registry).indent == 2
        # Not without the plugin.
        assert not hasattr(CompileSettings.from_dict({"region": "us"}), "region")

    def test_a_pass_reads_a_plugin_setting_from_its_context(self):
        dialect = asql.ASQL.with_plugins([REGION])(region="us")
        assert Context.from_dialect(dialect).compile.region == "us"

    def test_equality_and_repr(self):
        assert CompileSettings(week_start="sunday") == CompileSettings(
            week_start="sunday"
        )
        assert CompileSettings(week_start="sunday") != CompileSettings()
        assert CompileSettings(week_start="monday") == CompileSettings()
        assert repr(CompileSettings(week_start="sunday")) == (
            "CompileSettings(week_start='sunday')"
        )

    def test_to_dict_is_every_plain_value(self):
        written = CompileSettings(week_start="sunday", schema=object()).to_dict()
        assert written["week_start"] == "sunday"
        assert written["ignore_diagnostics"] == ""
        assert "schema" not in written  # an object, given by the program
        assert "alias_template" not in written  # unset
        assert set(written) <= _names("compile")
        assert set(StyleConfig().to_dict()) == _names("style")


class TestTheConfigFile:
    def test_a_plugin_setting_is_read_like_asql_s_own(self):
        config = ASQLConfig.from_dict(
            {
                "plugins": ["tests.test_settings_registry:REGION"],
                "compile": {"region": "US", "week_start": "sunday"},
                "style": {"indent": 4, "equality": "double"},
            }
        )
        assert config.compile.region == "US"  # as written: the compile lowers it
        assert config.compile.week_start == "sunday"
        assert config.style.indent == 4
        assert config.compile_kwargs() == {"region": "US", "week_start": "sunday"}
        assert config.to_dict()["compile"]["region"] == "US"
        assert config.to_dict()["style"]["indent"] == 4

    def test_a_style_value_is_validated(self):
        with pytest.raises(ValueError, match=r"style\.equality.*'single' or 'double'"):
            ASQLConfig.from_dict({"style": {"equality": "triple"}})
        with pytest.raises(ValueError, match=r"style\.indent"):
            ASQLConfig.from_dict(
                {
                    "plugins": ["tests.test_settings_registry:REGION"],
                    "style": {"indent": "wide"},
                }
            )

    @pytest.mark.parametrize(
        "body",
        [
            "compile: {week_strat: sunday}",
            "compile: {week_start: tuesday}",
            "compile: {alias_prefixes: num}",
            "style: {week_start: sunday}",
            "nope: 1",
        ],
    )
    def test_an_error_in_a_file_names_the_file_once(self, tmp_path, body):
        path = tmp_path / "asql.config.yaml"
        path.write_text(body + "\n")
        with pytest.raises(ValueError, match="config: ") as error:
            ASQLConfig.load(path)
        assert str(error.value).startswith(f"{path}: config: ")
        assert str(error.value).count(str(path)) == 1

    def test_a_setting_under_the_wrong_section_says_where_it_goes(self):
        with pytest.raises(ValueError, match=r"style\.week_start.*compile\.week_start"):
            ASQLConfig.from_dict({"style": {"week_start": "sunday"}})
        with pytest.raises(ValueError, match=r"compile\.quotes.*style\.quotes"):
            ASQLConfig.from_dict({"compile": {"quotes": "single"}})

    def test_round_trip(self):
        config = ASQLConfig.from_dict(
            {"preset": "sql-compat", "compile": {"alias_prefixes": {"count": "num"}}}
        )
        again = ASQLConfig.from_dict(config.to_dict())
        assert again.style == config.style and again.compile == config.compile
        assert again.compile_kwargs() == {"alias_prefixes": {"count": "num"}}

    @pytest.mark.parametrize("preset", sorted(PRESETS))
    def test_a_preset_is_style_settings_the_registry_takes(self, preset):
        for name, value in PRESETS[preset].items():
            declared = REGISTRY.settings[name]
            assert declared.group == "style"
            assert declared.normalize(value) == value
        assert ASQLConfig.from_preset(preset).style == StyleConfig(**PRESETS[preset])

    def test_an_unknown_preset(self):
        with pytest.raises(ValueError, match="Unknown preset: terse"):
            ASQLConfig.from_preset("terse")


class TestThePlaygroundForm:
    def test_a_label_is_for_a_setting_and_a_value_the_registry_has(self):
        from asql.playground import settings_schema as form

        assert set(form._LABELS) <= set(REGISTRY.settings)
        assert set(form._GROUPS) == {s.group for s in REGISTRY.settings.values()}
        for name, labels in form._CHOICE_LABELS.items():
            assert set(labels) <= set(REGISTRY.settings[name].choices), name


class TestCopies:
    """The settings objects and the config copy and pickle like the
    dataclasses they were."""

    OBJECTS = [
        CompileSettings(week_start="sunday", alias_prefixes={"count": "num"}),
        StyleConfig(quotes="single"),
        ASQLConfig.from_dict(
            {"preset": "sql-compat", "compile": {"alias_prefixes": {"count": "num"}}}
        ),
    ]

    @pytest.mark.parametrize("original", OBJECTS, ids=lambda o: type(o).__name__)
    def test_pickle_copy_and_deepcopy(self, original):
        import copy
        import pickle

        for duplicate in (
            pickle.loads(pickle.dumps(original)),
            copy.copy(original),
            copy.deepcopy(original),
        ):
            assert duplicate == original
            assert duplicate is not original
            assert duplicate.to_dict() == original.to_dict()

    def test_a_copy_does_not_share_its_values(self):
        import copy

        original = CompileSettings(alias_prefixes={"count": "num"})
        shallow, deep = copy.copy(original), copy.deepcopy(original)
        shallow.week_start = "sunday"
        deep.alias_prefixes["sum"] = "total"
        assert original == CompileSettings(alias_prefixes={"count": "num"})

    def test_a_view_from_a_compile_pickles(self):
        import pickle

        # Bound to the standard registry by the dialect, not by default.
        settings = Context.from_dialect(asql.ASQL(week_start="sunday")).compile
        assert pickle.loads(pickle.dumps(settings)).week_start == "sunday"

    def test_a_view_over_plugins_pickles_with_them(self):
        import pickle

        plugin = asql.Plugin("regions")
        plugin.setting("region", "eu")
        plugin.define("def twice(a) = a * 2")
        registry = REGISTRY.extended([plugin])
        settings = CompileSettings.from_dict(
            {"region": "us", "week_start": "sunday"}, registry=registry
        )
        duplicate = pickle.loads(pickle.dumps(settings))
        assert duplicate == settings
        assert (duplicate.region, duplicate.week_start) == ("us", "sunday")
        # The plugin's declaration came along: its default, and no other name.
        assert CompileSettings.from_dict({}, registry=registry).region == "eu"
        del duplicate._values["region"]
        assert duplicate.region == "eu"
        with pytest.raises(AttributeError):
            duplicate.regoin  # noqa: B018

    def test_a_plugin_with_a_local_function_does_not_pickle(self):
        import pickle

        plugin = asql.Plugin("local")
        plugin.setting("region", "eu")
        plugin.function("same")(lambda x: x)
        settings = CompileSettings.from_dict(
            {"region": "us"}, registry=REGISTRY.extended([plugin])
        )
        # pickle may raise PicklingError or AttributeError depending on the
        # unpickleable object; a local function raises AttributeError when
        # pickle tries to look it up in the module's namespace
        with pytest.raises((pickle.PicklingError, AttributeError)):
            pickle.dumps(settings)

    def test_a_schema_is_shared_not_copied(self):
        import copy

        schema = object()
        settings = CompileSettings(schema=schema)
        assert copy.copy(settings).schema is schema
        assert settings.merge_with(CompileSettings()).schema is schema
        assert CompileSettings().merge_with(settings).schema is schema


class TestMerge:
    def test_mappings_are_merged_and_not_shared(self):
        base = CompileSettings(alias_prefixes={"count": "num"})
        override = CompileSettings(alias_prefixes={"sum": "total"})
        merged = base.merge_with(override)
        assert merged.alias_prefixes == {"count": "num", "sum": "total"}
        merged.alias_prefixes["avg"] = "mean"
        assert base.alias_prefixes == {"count": "num"}
        assert override.alias_prefixes == {"sum": "total"}

    def test_over_unrelated_plugins_is_refused(self):
        # Neither registry has the other's settings: there is none to read
        # the result by. Whichever side holds a value, and with none given.
        ours = REGISTRY.extended([REGION])
        theirs = REGISTRY.extended([LABELS])
        for one, other in (
            ({}, {}),
            ({"region": "us"}, {}),
            ({}, {"labels": {"tax": "VAT"}}),
        ):
            a = CompileSettings.from_dict(one, registry=ours)
            b = CompileSettings.from_dict(other, registry=theirs)
            for first, second in ((a, b), (b, a)):
                with pytest.raises(ValueError, match="over different plugins"):
                    first.merge_with(second)
        # Over one registry that has both, they merge.
        both = REGISTRY.extended([REGION, LABELS])
        merged = CompileSettings.from_dict({"region": "us"}, registry=both).merge_with(
            CompileSettings.from_dict({"labels": {"tax": "VAT"}}, registry=both)
        )
        assert merged.given() == {"region": "us", "labels": {"tax": "VAT"}}

    def test_the_registry_of_either_side_is_kept(self):
        registry = REGISTRY.extended([REGION])
        plain = CompileSettings(week_start="sunday")
        with_plugin = CompileSettings.from_dict({}, registry=registry)
        # An unset plugin setting reads as its default on the merged object.
        assert plain.merge_with(with_plugin).region == "eu"
        assert with_plugin.merge_with(plain).region == "eu"
        assert plain.merge_with(with_plugin).week_start == "sunday"


class TestTheTypedFields:
    """`asql/_settings_fields.py` gives the views their attribute types, so a
    misspelt setting is a type error. It is generated from the registry."""

    def test_the_committed_file_is_what_the_registry_gives(self):
        from asql import settings_fields

        assert settings_fields.FIELDS_PATH.read_text() == settings_fields.render(), (
            "asql/_settings_fields.py is out of date: run `just settings-fields`"
        )

    def test_every_setting_is_annotated_and_none_has_a_value(self):
        from asql import _settings_fields as fields

        for typed, group in (
            (fields.CompileFields, "compile"),
            (fields.StyleFields, "style"),
        ):
            assert set(typed.__annotations__) == _names(group)
            # Annotations only: a value here would hide the view's lookup.
            assert not [name for name in _names(group) if name in vars(typed)]

    def test_annotations(self):
        from asql import settings_fields

        written = settings_fields.FIELDS_PATH.read_text().splitlines()
        for line in (
            'week_start: Literal["monday", "sunday"]',
            "fanout_protection: bool",
            "max_def_expansion: int",
            "alias_prefixes: dict[str, str]",
            "alias_template: str | None",
            "schema: asql.schema.Schema | None",
            'quotes: Literal["double", "single"]',
        ):
            assert f"    {line}" in written, line

    def test_the_constructor_is_typed_too(self):
        """`CompileSettings(week_strat=1)` is a type error: the generated
        classes declare `__init__`, for type checkers only."""
        from asql import _settings_fields as fields, settings_fields

        written = settings_fields.FIELDS_PATH.read_text()
        assert written.count("def __init__(") == 2
        assert '        week_start: Literal["monday", "sunday"] = ...,' in written
        assert "        *,\n" in written
        # Nothing of it at run time: the view's own `__init__` is the one.
        assert "__init__" not in vars(fields.CompileFields)
        assert "__init__" not in vars(fields.StyleFields)

    def test_a_plugin_says_the_type_of_its_setting(self):
        plugin = asql.Plugin("p")
        assert plugin.setting("region", "eu").annotation == "str"
        assert plugin.setting("depth", 3).annotation == "int"
        assert plugin.setting("strict", False).annotation == "bool"
        assert plugin.setting("side", "l", choices=("l", "r")).annotation == (
            'Literal["l", "r"]'
        )
        assert plugin.setting("anything").annotation == "Any"
        assert plugin.setting("tags", annotation="list[str]").annotation == "list[str]"


def _named_labels() -> asql.Plugin:
    plugin = asql.Plugin("named_labels")
    plugin.setting("labels", {"tax": "Tax"})
    return plugin


NAMED_LABELS = _named_labels()


QUERY = "from t group by a (count(b), sum(c))"
NAMED = "SELECT a, COUNT(b) AS num_b, SUM(c) AS sum_c FROM t GROUP BY a"


class TestAMappingSetting:
    """A setting whose value is a mapping (`alias_prefixes`) is given as a
    mapping wherever the host language has one, and one entry at a time,
    by its path, in `SET`. An entry given leaves the other functions their
    built-in prefixes, on every route."""

    def test_as_a_keyword_argument(self):
        assert asql.transpile(QUERY, alias_prefixes={"count": "num"}) == [NAMED]
        assert asql.compile(QUERY, alias_prefixes={"count": "num"}).sql == [NAMED]

    def test_to_the_dialect(self):
        dialect = asql.ASQL(alias_prefixes={"count": "num"})
        assert sqlglot.transpile(QUERY, read=dialect, write="duckdb") == [NAMED]

    def test_to_the_visual_dialect(self):
        (document,) = asql.transpile(QUERY, write="visual_asql")
        visual = asql.VisualASQL(alias_prefixes={"count": "num"})
        assert sqlglot.transpile(document, read=visual, write="duckdb") == [NAMED]

    def test_as_a_settings_object(self):
        settings = CompileSettings(alias_prefixes={"count": "num"})
        assert asql.transpile(QUERY, **settings.given()) == [NAMED]
        settings = CompileSettings()
        settings.alias_prefixes["count"] = "num"
        assert settings.given() == {"alias_prefixes": {"count": "num"}}
        del settings.alias_prefixes["count"]
        assert settings == CompileSettings() and settings.given() == {}
        assert type(settings.alias_prefixes) is dict

    def test_in_a_config_file(self):
        config = ASQLConfig.from_dict({"compile": {"alias_prefixes": {"count": "num"}}})
        assert asql.transpile(QUERY, **config.compile_kwargs()) == [NAMED]

    def test_inline_one_entry_by_its_path(self):
        assert asql.transpile(f"SET alias_prefixes.count = 'num';\n{QUERY}") == [NAMED]
        # One entry on top of what was given, and of an earlier `SET`.
        (sql,) = asql.transpile(
            f"SET alias_prefixes.sum = 'total';\n{QUERY}",
            alias_prefixes={"count": "num"},
        )
        assert "num_b" in sql and "total_c" in sql
        (sql,) = asql.transpile(
            f"SET alias_prefixes.sum = 'total';\nSET alias_prefixes.count = 'n';\n{QUERY}"
        )
        assert "n_b" in sql and "total_c" in sql

    def test_a_mapping_given_whole_replaces_the_one_before(self):
        base = asql.ASQL(alias_prefixes={"count": "num"})
        later = asql.ASQL.standing_as(base, alias_prefixes={"sum": "total"})
        assert later.settings["alias_prefixes"] == {"sum": "total"}
        assert base.settings["alias_prefixes"] == {"count": "num"}

    def test_a_plugin_s_mapping_is_set_the_same_ways(self):
        dialect = asql.ASQL.with_plugins([LABELS])()
        dialect.parse("SET labels.tax = 'VAT'; SET labels.net = 'Net'; from orders")
        assert dialect.settings["labels"] == {"tax": "VAT", "net": "Net"}
        assert LABELS.settings[0].default == {}
        config = ASQLConfig.from_dict(
            {
                "plugins": ["tests.test_settings_registry:LABELS"],
                "compile": {"labels": {"tax": "VAT"}},
            }
        )
        assert config.compile_kwargs() == {"labels": {"tax": "VAT"}}

    def test_inline_the_whole_mapping_is_refused_with_what_to_write(self):
        from asql.errors import ASQLSyntaxError

        with pytest.raises(ASQLSyntaxError, match="ERR-SETTING-VALUE") as error:
            asql.transpile(f"SET alias_prefixes = 'num';\n{QUERY}")
        assert "`SET alias_prefixes.name = 'value'`" in str(error.value)
        asql.transpile(f"SET alias_prefixes.name = 'value';\n{QUERY}")

    def test_a_def_for_a_value_is_refused_with_a_code(self):
        """It left `asql.transpile` as a bare `ValueError`."""
        from asql.errors import ASQLSyntaxError

        with pytest.raises(ASQLSyntaxError, match="ERR-SETTING-VALUE") as error:
            asql.transpile(f"SET auto_spine = def f(x) = x + 1;\n{QUERY}")
        # What the setting takes, at the `def`.
        assert "must be true or false" in str(error.value)
        assert error.value.diagnostic.span.column == len("SET auto_spine = ") + 1
        assert "\n    SET auto_spine = def f(x) = x + 1;\n" + " " * 21 + "^^^\n" in str(
            error.value
        )

    def test_a_def_for_an_entry_of_a_mapping_is_refused_with_a_code(self):
        from asql.errors import ASQLSyntaxError

        with pytest.raises(ASQLSyntaxError, match="ERR-SETTING-VALUE") as error:
            asql.transpile(f"SET alias_prefixes.count = def f(x) = x;\n{QUERY}")
        assert "alias_prefixes.count" in str(error.value)
        assert (
            error.value.diagnostic.span.column == len("SET alias_prefixes.count = ") + 1
        )

    def test_an_entry_of_a_setting_that_is_no_mapping_is_refused(self):
        from asql.errors import ASQLSyntaxError

        with pytest.raises(ASQLSyntaxError, match="ERR-SETTING-VALUE") as error:
            asql.transpile(f"SET week_start.count = 'sunday';\n{QUERY}")
        assert "`SET week_start = ...`" in str(error.value)
        asql.transpile(f"SET week_start = 'sunday';\n{QUERY}")

    def test_in_a_config_file_the_mapping_is_the_value_as_written(self):
        # Not merged over the declared default: what a keyword argument
        # and `ASQL(...)` do with the same mapping.
        config = ASQLConfig.from_dict(
            {
                "plugins": ["tests.test_settings_registry:NAMED_LABELS"],
                "compile": {"labels": {"net": "Net"}},
            }
        )
        assert config.compile.labels == {"net": "Net"}
        assert config.compile_kwargs() == {"labels": {"net": "Net"}}
        dialect = asql.ASQL.with_plugins([NAMED_LABELS])(labels={"net": "Net"})
        assert dialect.settings["labels"] == {"net": "Net"}
        assert asql.ASQL.with_plugins([NAMED_LABELS])().settings["labels"] == {
            "tax": "Tax"
        }
        # Inline, an entry goes on top of the mapping in force: the default.
        dialect = asql.ASQL.with_plugins([NAMED_LABELS])()
        dialect.parse("SET labels.net = 'Net'; from orders")
        assert dialect.settings["labels"] == {"tax": "Tax", "net": "Net"}
        assert NAMED_LABELS.settings[0].default == {"tax": "Tax"}

    @pytest.mark.parametrize("value", ["num", 5, None, ["count"], True])
    def test_a_value_that_is_no_mapping_is_refused_on_every_route(self, value):
        said = "alias_prefixes.*must be a mapping"
        with pytest.raises(ValueError, match=said):
            asql.transpile(QUERY, alias_prefixes=value)
        with pytest.raises(ValueError, match=said):
            asql.ASQL(alias_prefixes=value)
        with pytest.raises(ValueError, match=said):
            asql.transpile(QUERY, **CompileSettings(alias_prefixes=value).given())
        with pytest.raises(ValueError, match="compile.alias_prefixes.*" + said):
            ASQLConfig.from_dict({"compile": {"alias_prefixes": value}})

    @pytest.mark.parametrize("setting", ["alias_prefixes", "alias_templates"])
    @pytest.mark.parametrize(
        ("written", "value"), [("5", 5), ("1.5", 1.5), ("null", None), ("true", True)]
    )
    def test_an_entry_that_is_not_text_is_refused_on_every_route(
        self, setting, written, value
    ):
        from asql.errors import ASQLSyntaxError

        said = f"{setting}.count.*must be text"
        with pytest.raises(ASQLSyntaxError, match="ERR-SETTING-VALUE") as error:
            asql.transpile(f"SET {setting}.count = {written};\n{QUERY}")
        assert f"{setting}.count" in str(error.value)
        with pytest.raises(ValueError, match=said):
            asql.transpile(QUERY, **{setting: {"count": value}})
        with pytest.raises(ValueError, match=said):
            asql.ASQL(**{setting: {"count": value}})
        with pytest.raises(ValueError, match=said):
            ASQLConfig.from_dict({"compile": {setting: {"count": value}}})
        # In quotes it is text, whatever it says.
        asql.transpile(f"SET {setting}.count = '{written}';\n{QUERY}")

    @pytest.mark.parametrize(
        "written",
        ["-5", "- 1.5", "+5", "1 + 2", "'a' || 'b'", "lower('N')", "(5)", "[1]"],
    )
    @pytest.mark.parametrize("setting", ["alias_prefixes", "labels"])
    def test_an_entry_that_is_not_one_value_of_its_kind_is_refused(
        self, setting, written
    ):
        # Unquoted and not a bare word: a signed number is a number, which a
        # mapping of text refuses; an expression is no value for any mapping.
        from asql.errors import ASQLSyntaxError

        dialect = asql.ASQL.with_plugins([LABELS])()
        number = written.replace(" ", "") in ("-5", "-1.5", "+5")
        if setting == "labels" and number:
            dialect.parse(f"SET labels.x = {written}; from t")
            assert dialect.settings["labels"] == {"x": float(written.replace(" ", ""))}
            return
        with pytest.raises(ASQLSyntaxError, match="ERR-SETTING-VALUE") as error:
            dialect.parse(f"SET {setting}.x = {written}; from t")
        assert f"{setting}.x" in str(error.value)
        assert setting not in dialect.settings
        # In quotes, the same characters are text.
        quoted = written.replace("'", "")
        dialect.parse(f"SET {setting}.x = '{quoted}'; from t")
        assert dialect.settings[setting] == {"x": quoted}

    def test_a_plugin_s_mapping_takes_what_its_declaration_says(self):
        # `labels` is declared with `{}` and no annotation: any entry.
        dialect = asql.ASQL.with_plugins([LABELS])(labels={"rate": 5})
        dialect.parse("SET labels.depth = 3; SET labels.none = null; from orders")
        assert dialect.settings["labels"] == {"rate": 5, "depth": 3, "none": None}
        with pytest.raises(ValueError, match="labels.*must be a mapping"):
            asql.ASQL.with_plugins([LABELS])(labels="tax")

    @pytest.mark.parametrize(
        ("path", "entry"),
        [
            ('alias_prefixes."sum"', "sum"),
            ("`alias_prefixes`.sum", "sum"),
            ("ALIAS_PREFIXES.SUM", "sum"),
            ('alias_prefixes."Sum"', "Sum"),
        ],
    )
    def test_a_quoted_part_of_the_path_is_the_name_in_the_quotes(self, path, entry):
        dialect = asql.ASQL()
        dialect.parse(f"SET {path} = 'total';\n{QUERY}")
        assert dialect.settings["alias_prefixes"] == {entry: "total"}

    @pytest.mark.parametrize(
        "path",
        [
            "alias_prefixes.count.x",
            "alias_prefixes.a.b.c.d",
            "alias_prefixes[1]",
            "nope.count.x",
        ],
    )
    def test_a_longer_path_names_no_setting(self, path):
        from asql.errors import ASQLSyntaxError

        with pytest.raises(ASQLSyntaxError, match="ERR-UNKNOWN-SETTING") as error:
            asql.transpile(f"SET {path} = 'n';\n{QUERY}")
        assert f"Unknown setting '{path}'" in str(error.value)

    def test_a_setting_with_no_entries_is_named(self):
        from asql.errors import ASQLSyntaxError

        with pytest.raises(ASQLSyntaxError, match="ERR-SETTING-VALUE") as error:
            asql.transpile(f"SET extend_dialect.x = 'postgres';\n{QUERY}")
        assert (
            "`extend_dialect` has no entries: write `SET extend_dialect = ...`"
            in str(error.value)
        )
        asql.transpile(f"SET extend_dialect = 'postgres';\n{QUERY}")


class TestAnUnknownSettingIsRefused:
    """On every route, and the flat per-function names are unknown too."""

    @pytest.mark.parametrize("name", ["week_strat", "count_alias_prefix"])
    def test_on_every_route(self, name):
        from asql.errors import ASQLSyntaxError

        with pytest.raises(ValueError, match=name):
            asql.transpile(QUERY, **{name: "n"})
        with pytest.raises(ValueError, match=name):
            asql.ASQL(**{name: "n"})
        with pytest.raises(ValueError, match=name):
            asql.VisualASQL(**{name: "n"})
        with pytest.raises(TypeError, match=name):
            CompileSettings(**{name: "n"})
        with pytest.raises(AttributeError, match=name):
            setattr(CompileSettings(), name, "n")
        with pytest.raises(ValueError, match=f"unknown setting `compile.{name}`"):
            ASQLConfig.from_dict({"compile": {name: "n"}})
        with pytest.raises(ASQLSyntaxError, match="ERR-UNKNOWN-SETTING"):
            asql.transpile(f"SET {name} = 'n';\n{QUERY}")
        with pytest.raises(ASQLSyntaxError, match=f"Unknown setting '{name}.count'"):
            asql.transpile(f"SET {name}.count = 'n';\n{QUERY}")

    @pytest.mark.parametrize("name", ["week_strat", "count_alias_prefix", "schema"])
    def test_by_the_playground(self, name):
        from asql.playground.app import checked_settings

        with pytest.raises(ValueError, match=f"Unknown setting '{name}'"):
            checked_settings({name: "n"})
        given = {"alias_prefixes": {"count": "num"}, "week_start": "sunday"}
        assert checked_settings(given) == given

    def test_a_plugin_s_setting_without_the_plugin(self):
        with pytest.raises(ValueError, match="unknown setting `compile.labels`"):
            ASQLConfig.from_dict({"compile": {"labels": {"tax": "VAT"}}})


class TestPresetsChangeWhatIsWritten:
    """A preset is read by the ASQL writer: `sql-compat` prints the SQL
    spellings, and the text it prints means what the default's does."""

    SQL = (
        "SELECT COUNT(*) AS n, COALESCE(a, 'x') AS b, CAST(c AS INT) AS d "
        "FROM t WHERE s = 'it' GROUP BY a, c ORDER BY a DESC"
    )

    def written(self, **style: str) -> str:
        from asql.dialect import ASQL
        from asql.transpile import transpile_sql

        (text,) = transpile_sql(self.SQL, read="duckdb", write=ASQL(**style))
        return text

    def test_the_default_writes_the_asql_spellings(self):
        text = self.written(**PRESETS["default"])
        for spelling in ("# AS n", "a ?? 'x'", "c::INT", "order by -a"):
            assert spelling in text, text

    def test_sql_compat_writes_the_sql_spellings(self):
        text = self.written(**PRESETS["sql-compat"])
        for spelling in ("COUNT(*)", "COALESCE(a, 'x')", "CAST(c AS INT)", "a DESC"):
            assert spelling in text, text
        for spelling in ("#", "??", "::"):
            assert spelling not in text, text

    @pytest.mark.parametrize("preset", sorted(PRESETS))
    def test_what_a_preset_writes_compiles_to_the_same_query(self, preset):
        (compiled,) = asql.transpile(self.written(**PRESETS[preset]), write="duckdb")
        (default,) = asql.transpile(self.written(), write="duckdb")
        assert sqlglot.parse_one(compiled, read="duckdb") == sqlglot.parse_one(
            default, read="duckdb"
        )

    @pytest.mark.parametrize(
        ("setting", "sql", "asql_spelling", "sql_spelling"),
        [
            ("count", "SELECT COUNT(*) AS n FROM t", "#", "COUNT(*)"),
            ("coalesce", "SELECT COALESCE(a, b) AS c FROM t", "??", "COALESCE("),
            ("cast", "SELECT CAST(a AS INT) AS c FROM t", "::", "CAST("),
            ("descending", "SELECT * FROM t ORDER BY a DESC", "-a", "a DESC"),
        ],
    )
    def test_each_setting_of_the_preset_is_the_one_that_changes_its_spelling(
        self, setting, sql, asql_spelling, sql_spelling
    ):
        from asql.dialect import ASQL
        from asql.transpile import transpile_sql

        value = PRESETS["sql-compat"][setting]
        (default,) = transpile_sql(sql, read="duckdb", write=ASQL())
        (compat,) = transpile_sql(sql, read="duckdb", write=ASQL(**{setting: value}))
        assert asql_spelling in default and sql_spelling not in default
        assert sql_spelling in compat and asql_spelling not in compat

    @pytest.mark.xfail(
        strict=True,
        reason='the `quotes` style setting is declared (default "double") and '
        "read by no writer: a string is printed in single quotes whatever it says, "
        "so the `quotes` entry of `sql-compat` changes nothing",
    )
    def test_the_quotes_setting_chooses_the_string_quotes(self):
        assert "'it'" in self.written(quotes="single")
        assert '"it"' in self.written(quotes="double")
