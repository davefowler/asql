"""The settings objects are views over the registry: no list of their own.

`CompileSettings` and `StyleConfig` (`asql/config.py`) hold the names, the
defaults and the validation of nothing; each is read from the `Setting`s a
plugin registered (`asql/stdlib/settings.py` for ASQL's own).
"""

from __future__ import annotations

import pytest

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
        assert config.compile.region == "US"  # as written, until it is checked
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
            ).validate()

    def test_a_setting_under_the_wrong_section_says_where_it_goes(self):
        with pytest.raises(ValueError, match=r"style\.week_start.*compile\.week_start"):
            ASQLConfig.from_dict({"style": {"week_start": "sunday"}})
        with pytest.raises(ValueError, match=r"compile\.quotes.*style\.quotes"):
            ASQLConfig.from_dict({"compile": {"quotes": "single"}})

    def test_round_trip(self):
        config = ASQLConfig.from_dict(
            {"preset": "sql-compat", "compile": {"count_alias_prefix": "num"}}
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
