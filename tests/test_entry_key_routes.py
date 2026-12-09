"""One entry of a mapping setting, under a name of its own
(`count_alias_prefix` is the entry `count` of `alias_prefixes`), by every way
a setting is given.

The rule: a key is the entry of the setting whose `entry_suffix` is the
longest it ends with, as `Registry.entry_setting` of the registry in force
(the plugins loaded) says, and every route asks that: an inline `SET`, a
keyword argument, a dialect instance, a dialect string, a config file,
`CompileSettings`. No route files a key before the plugins are known.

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
