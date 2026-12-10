"""One entry of a mapping setting, under a name of its own
(`count_alias_prefix` is the entry `count` of `alias_prefixes`), by every way
a setting is given.

The rule: a key is the entry of the setting whose `entry_suffix` is the
longest it ends with, as `Registry.entry_setting` of the registry in force
(the plugins loaded) says, and every route asks that: an inline `SET`, a
keyword argument, a dialect instance, a dialect string, a config file,
`CompileSettings.from_dict` with a registry. A route that has no plugins to
ask (the `CompileSettings(...)` constructor, a config file before its
plugins are loaded) keeps the key as written for the one that has.

Each case gives one key by one route and reads, in a compile pass, every
mapping the query was compiled with: the key's own setting has the entry
and no other setting has gained one.
"""

from __future__ import annotations

import importlib
import itertools
import typing as t

import pytest

import asql
from asql.config import ASQLConfig, CompileSettings

# A registration: the plugin's mapping settings, name → suffix, in the order
# they are registered.
REGISTRATIONS: dict[str, dict[str, str]] = {
    "none": {},
    "shorter": {"labels": "_prefix"},
    "longer": {"win": "_win_alias_prefix"},
    "short then long": {"labels": "_label", "big_labels": "_big_label"},
    "long then short": {"big_labels": "_big_label", "labels": "_label"},
    "shorter and longer": {"labels": "_prefix", "win": "_win_alias_prefix"},
}
# A key → the setting and the entry it is, by the rule, for each
# registration that has the setting.
KEYS: dict[str, tuple[str, str]] = {
    "count_alias_prefix": ("alias_prefixes", "count"),
    "sum_alias_template": ("alias_templates", "sum"),
    "tax_prefix": ("labels", "tax"),
    "sum_win_alias_prefix": ("win", "sum"),
    "tax_label": ("labels", "tax"),
    "tax_big_label": ("big_labels", "tax"),
}
OWN = {"alias_prefixes": "_alias_prefix", "alias_templates": "_alias_template"}
ROUTES = ["SET", "keyword", "instance", "dialect string", "config file", "view"]


class Case(t.NamedTuple):
    registration: str
    key: str
    route: str

    @property
    def suffixes(self) -> dict[str, str]:
        return {**OWN, **REGISTRATIONS[self.registration]}

    def expected(self) -> tuple[str, str]:
        """The setting whose suffix is the longest the key ends with, and
        the entry: worked out from the suffixes, not asked of the registry."""
        ending = [
            (len(suffix), name, self.key[: -len(suffix)])
            for name, suffix in self.suffixes.items()
            if self.key.endswith(suffix)
        ]
        _, name, entry = max(ending)
        return name, entry


def _cases() -> t.Iterator[Case]:
    for registration, key, route in itertools.product(REGISTRATIONS, KEYS, ROUTES):
        suffixes = {**OWN, **REGISTRATIONS[registration]}
        owner = KEYS[key][0]
        if route == "dialect string" and registration != "none":
            continue
        if owner in suffixes and key.endswith(suffixes[owner]):
            yield Case(registration, key, route)


CASES = list(_cases())


def test_the_oracle_agrees_with_the_table() -> None:
    assert len(CASES) > 100
    for case in CASES:
        assert case.expected() == KEYS[case.key], case


@pytest.fixture
def loaded(
    request: pytest.FixtureRequest,
    tmp_path: t.Any,
    monkeypatch: pytest.MonkeyPatch,
) -> t.Callable[[Case], tuple[t.Any, str]]:
    """The case's plugin, as a module a config file can name: its settings,
    and a pass that keeps the mappings each query was compiled with."""

    def load(case: Case) -> tuple[t.Any, str]:
        name = f"entry_routes_{abs(hash((case, request.node.name)))}"
        settings = "".join(
            f"plugin.setting({setting!r}, {{}}, entry_suffix={suffix!r})\n"
            for setting, suffix in REGISTRATIONS[case.registration].items()
        )
        (tmp_path / f"{name}.py").write_text(
            "from asql import Plugin\n"
            "plugin = Plugin('acme')\n"
            "SEEN = []\n"
            f"{settings}"
            "@plugin.rewrite('seen', stage='compile')\n"
            "def seen(ast, ctx):\n"
            "    SEEN.append({k: dict(v) for k, v in ctx.settings.items()"
            " if isinstance(v, dict)})\n"
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        return importlib.import_module(name), name

    return load


def _compiled_with(case: Case, module: t.Any, name: str, tmp_path: t.Any) -> t.Any:
    plugins = [module.plugin]
    key, value, query = case.key, "v_", "from t"
    if case.route == "SET":
        asql.compile(f"SET {key} = '{value}';\n{query}", plugins=plugins)
    elif case.route == "keyword":
        asql.compile(query, plugins=plugins, **{key: value})
    elif case.route == "instance":
        dialect = asql.ASQL.with_plugins(plugins)(**{key: value})
        asql.compile(query, read=dialect)
    elif case.route == "dialect string":
        # A name finds the dialect without plugins: what it was made with.
        import sqlglot

        made = sqlglot.Dialect.get_or_raise(f"asql, {key}={value}")
        return {k: dict(v) for k, v in made.settings.items() if isinstance(v, dict)}
    elif case.route == "config file":
        path = tmp_path / "asql.config.yaml"
        path.write_text(f"plugins:\n  - {name}:plugin\ncompile:\n  {key}: {value}\n")
        config = ASQLConfig.load(path)
        asql.compile(query, plugins=config.load_plugins(), **config.compile_kwargs())
    else:
        registry = asql.ASQL.with_plugins(plugins).REGISTRY
        view = CompileSettings.from_dict({key: value}, registry=registry)
        asql.compile(query, plugins=plugins, **view.given())
    (mappings,) = module.SEEN
    return mappings


@pytest.mark.parametrize("case", CASES, ids=lambda case: " | ".join(case))
def test_the_key_is_the_entry_of_the_longest_suffix(
    case: Case, loaded: t.Callable[[Case], tuple[t.Any, str]], tmp_path: t.Any
) -> None:
    module, name = loaded(case)
    mappings = _compiled_with(case, module, name, tmp_path)
    setting, entry = case.expected()
    assert mappings.get(setting, {}).get(entry) == "v_", mappings
    # Nothing else was set: every other mapping is as it is by default.
    registry = asql.ASQL.with_plugins([module.plugin]).REGISTRY
    for other, value in mappings.items():
        default = registry.settings[other].default or {}
        if other == setting:
            assert value == {**default, entry: "v_"}
        else:
            assert value == default, (other, value)


def test_the_playground_takes_an_entry_key() -> None:
    from asql.playground.app import checked_settings

    assert checked_settings({"count_alias_prefix": "num_"}) == {
        "count_alias_prefix": "num_"
    }
    with pytest.raises(ValueError, match="Unknown setting"):
        checked_settings({"count_alias_prefx": "num_"})


def test_an_entry_key_changes_the_sql_by_every_route(tmp_path: t.Any) -> None:
    query = "from t group by a (count(*))"
    expected = asql.transpile(f"SET count_alias_prefix = 'n_';\n{query}")
    assert "n_" in expected[0]
    assert asql.transpile(query, count_alias_prefix="n_") == expected
    assert asql.transpile(query, read=asql.ASQL(count_alias_prefix="n_")) == expected
    assert asql.transpile(query, alias_prefixes={"count": "n_"}) == expected
    path = tmp_path / "asql.config.yaml"
    path.write_text("compile:\n  count_alias_prefix: n_\n")
    assert asql.transpile(query, **ASQLConfig.load(path).compile_kwargs()) == expected


def test_an_entry_that_is_not_text_is_refused_by_keyword() -> None:
    with pytest.raises(ValueError, match="count_alias_prefix"):
        asql.transpile("from t", count_alias_prefix=3)


def test_an_entry_key_goes_on_top_of_what_an_instance_has() -> None:
    """As an inline `SET` of the key does; the mapping given whole replaces."""
    query = "from t group by a (count(*), sum(x))"
    both = asql.transpile(query, alias_prefixes={"sum": "s_", "count": "n_"})
    for held in ({"sum_alias_prefix": "s_"}, {"alias_prefixes": {"sum": "s_"}}):
        read = asql.ASQL(**held)
        assert asql.transpile(query, read=read, count_alias_prefix="n_") == both
        assert (
            asql.transpile(f"SET count_alias_prefix = 'n_';\n{query}", read=read)
            == both
        )
        assert read.settings["alias_prefixes"] == {"sum": "s_"}
    assert (
        asql.transpile(query, alias_prefixes={"sum": "s_"}, count_alias_prefix="n_")
        == both
    )
    only = asql.transpile(query, alias_prefixes={"sum": "s_"})
    read = asql.ASQL(count_alias_prefix="n_")
    assert asql.transpile(query, read=read, alias_prefixes={"sum": "s_"}) == only


LONGER = (
    "from asql import Plugin\n"
    "plugin = Plugin('acme')\n"
    "SEEN = []\n"
    "plugin.setting('win', {}, entry_suffix='_win_alias_prefix')\n"
    "@plugin.rewrite('seen', stage='compile')\n"
    "def seen(ast, ctx):\n"
    "    SEEN.append((dict(ctx.settings.get('win') or {}),"
    " dict(ctx.settings.get('alias_prefixes') or {})))\n"
)


def test_the_constructor_takes_declared_settings_only() -> None:
    """Its signature, generated from the registry for type checkers, names
    each setting and no entry key; the constructor agrees with it. An entry
    key goes to the dialect, or through `from_dict`."""
    with pytest.raises(TypeError, match="count_alias_prefix"):
        CompileSettings(count_alias_prefix="n_")  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="week_strat"):
        CompileSettings(week_strat="sunday")  # type: ignore[call-arg]
    assert CompileSettings(alias_prefixes={"count": "n_"}).given() == {
        "alias_prefixes": {"count": "n_"}
    }


def test_from_dict_without_a_registry_keeps_an_entry_key_as_written(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It has no plugins to ask, so it files nothing: the dialect the
    settings are given to does, with the plugins it has."""
    settings = CompileSettings.from_dict(
        {"sum_win_alias_prefix": "v_", "count_alias_prefix": "n_"}
    )
    assert settings.given() == {
        "sum_win_alias_prefix": "v_",
        "count_alias_prefix": "n_",
    }
    (tmp_path / "ctor_entry_plugin.py").write_text(LONGER)
    monkeypatch.syspath_prepend(str(tmp_path))
    module = importlib.import_module("ctor_entry_plugin")
    asql.compile("from t", plugins=[module.plugin], **settings.given())
    assert module.SEEN == [({"sum": "v_"}, {"count": "n_"})]
    # Without the plugin the same key is ASQL's.
    query = "from t group by a (count(*))"
    assert asql.transpile(query, **settings.given()) == asql.transpile(
        query, alias_prefixes={"sum_win": "v_", "count": "n_"}
    )


def test_from_dict_files_with_the_registry_it_is_given_and_not_without() -> None:
    assert CompileSettings.from_dict({"count_alias_prefix": "n_"}).given() == {
        "count_alias_prefix": "n_"
    }
    registry = asql.ASQL.with_plugins([asql.Plugin("none")]).REGISTRY
    assert CompileSettings.from_dict(
        {"count_alias_prefix": "n_"}, registry=registry
    ).given() == {"alias_prefixes": {"count": "n_"}}


MERGES = [
    # base, override, the prefix of `count` after the merge
    ({"count_alias_prefix": "a_"}, {"alias_prefixes": {"count": "b_"}}, "b_"),
    ({"alias_prefixes": {"count": "a_"}}, {"count_alias_prefix": "b_"}, "b_"),
    ({"count_alias_prefix": "a_"}, {"count_alias_prefix": "b_"}, "b_"),
    ({"count_alias_prefix": "a_"}, {"alias_prefixes": {"sum": "s_"}}, "a_"),
    ({"alias_prefixes": {"count": "a_"}}, {"sum_alias_prefix": "s_"}, "a_"),
    ({"count_alias_prefix": "a_"}, {}, "a_"),
    # A base that writes the entry both ways means the key, whichever it
    # wrote first, and an override that does not name the entry leaves it.
    (
        {"count_alias_prefix": "a_", "alias_prefixes": {"count": "m_"}},
        {"alias_prefixes": {"sum": "s_"}},
        "a_",
    ),
    (
        {"alias_prefixes": {"count": "m_"}, "count_alias_prefix": "a_"},
        {"alias_prefixes": {"sum": "s_"}},
        "a_",
    ),
    (
        {"alias_prefixes": {"count": "m_"}, "count_alias_prefix": "a_"},
        {"sum_alias_prefix": "s_"},
        "a_",
    ),
    (
        {"alias_prefixes": {"count": "m_"}, "count_alias_prefix": "a_"},
        {"alias_prefixes": {"count": "b_"}},
        "b_",
    ),
]


def _views(
    compile_: dict[str, t.Any], listed: list[str]
) -> tuple[CompileSettings, CompileSettings]:
    """The same settings as a config's view and as a plain one."""
    config = ASQLConfig.from_dict({"plugins": listed, "compile": compile_})
    return config.compile, CompileSettings.from_dict(compile_)


@pytest.mark.parametrize("plugins", [False, True], ids=["no plugins", "plugins"])
@pytest.mark.parametrize(("base", "override", "expected"), MERGES)
def test_the_override_wins_in_a_merge_however_each_side_wrote_the_entry(
    base: dict[str, t.Any],
    override: dict[str, t.Any],
    expected: str,
    plugins: bool,
    tmp_path: t.Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With plugins named, a config's keys are not filed until it is
    validated: the merge is of keys as written."""
    listed: list[str] = []
    if plugins:
        (tmp_path / "merge_entry_plugin.py").write_text(LONGER)
        monkeypatch.syspath_prepend(str(tmp_path))
        listed = ["merge_entry_plugin:plugin"]
    query = "from t group by a (count(*))"
    for one, other in zip(_views(base, listed), _views(override, listed), strict=True):
        merged = one.merge_with(other)
        assert asql.transpile(query, **merged.given()) == asql.transpile(
            query, alias_prefixes={"count": expected}
        )


def test_given_together_the_entry_key_is_the_entry_in_either_order() -> None:
    """Order says nothing: two settings objects that are equal compile the
    same."""
    query = "from t group by a (count(*))"
    expected = asql.transpile(query, alias_prefixes={"count": "n_"})
    one = {"count_alias_prefix": "n_", "alias_prefixes": {"count": "c_"}}
    other = {"alias_prefixes": {"count": "c_"}, "count_alias_prefix": "n_"}
    assert asql.transpile(query, **one) == expected
    assert asql.transpile(query, **other) == expected
    assert CompileSettings.from_dict(one) == CompileSettings.from_dict(other)
    assert asql.transpile(
        query, **CompileSettings.from_dict(one).given()
    ) == asql.transpile(query, **CompileSettings.from_dict(other).given())


def test_the_visual_dialect_takes_an_entry_key_as_the_asql_dialect_does() -> None:
    """It keeps its settings as given and hands them to the ASQL dialect,
    which files them; a name that is no setting is refused as before."""
    from asql.visual_dialect import VisualASQL

    visual = VisualASQL(count_alias_prefix="n_", week_start="sunday")
    assert visual.settings == {"count_alias_prefix": "n_", "week_start": "sunday"}
    read_with = VisualASQL.ASQL_DIALECT(**visual.settings)
    assert read_with.settings["alias_prefixes"] == {"count": "n_"}
    query = "from t group by a (count(*))"
    (as_json,) = asql.transpile(query, write=VisualASQL)
    assert asql.transpile(as_json, read=visual, write="duckdb") == asql.transpile(
        as_json, read=VisualASQL(alias_prefixes={"count": "n_"}), write="duckdb"
    )
    with pytest.raises(ValueError, match="count_alias_prefx"):
        VisualASQL(count_alias_prefx="n_")


@pytest.mark.parametrize(
    ("settings", "names"),
    [
        ({"count_alias_prefix": 3}, "count_alias_prefix"),
        ({"count_alias_prefx": "n_"}, "count_alias_prefx"),
    ],
)
def test_the_visual_dialect_refuses_when_built_what_the_asql_dialect_does(
    settings: dict[str, t.Any], names: str
) -> None:
    from asql.visual_dialect import VisualASQL

    with pytest.raises(ValueError, match=names) as expected:
        asql.ASQL(**settings)
    with pytest.raises(ValueError, match=names) as refused:
        VisualASQL(**settings)
    assert type(refused.value) is type(expected.value)
    assert str(refused.value) == str(expected.value)


def test_the_visual_dialect_leaves_a_value_to_be_checked_when_used() -> None:
    """A setting's own check runs once, for the value in force: built with
    one a keyword replaces, the dialect has nothing to refuse."""
    from asql.visual_dialect import VisualASQL

    visual = VisualASQL(week_start="someday")
    (as_json,) = asql.transpile("from t", write=VisualASQL)
    with pytest.raises(ValueError, match="week_start"):
        asql.transpile(as_json, read=visual, write="duckdb")
    assert asql.transpile(as_json, read=visual, write="duckdb", week_start="sunday")
