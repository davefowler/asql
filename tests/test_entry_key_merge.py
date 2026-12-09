"""`merge_with` over settings that write an entry of a mapping either way.

The rule: each side means what it means filed (the key of one entry beats
that entry in the mapping the same side gives, in either order), and the
override's entries go over the base's, entry by entry. So

    compile(base.merge_with(override))
        == compile(file(base) overlaid with file(override))

for every way each side can write each entry, with the registry known to
the views (`from_dict(registry=)`), known later (a config that names its
plugins, validated after the merge) or ASQL's own. The oracle below is the
rule written out, not the code under test.
"""

from __future__ import annotations

import importlib
import itertools
import typing as t

import pytest

import asql
from asql.config import ASQLConfig, CompileSettings

OBSERVER = (
    "from asql import Plugin\n"
    "plugin = Plugin('acme')\n"
    "SEEN = []\n"
    "{setting}"
    "@plugin.rewrite('seen', stage='compile')\n"
    "def seen(ast, ctx):\n"
    "    SEEN.append({{name: dict(ctx.settings.get(name) or {{}})"
    " for name in ('win', 'alias_prefixes')}})\n"
)
WIN = "plugin.setting('win', {}, entry_suffix='_win_alias_prefix')\n"
Meaning = dict[tuple[str, str], str]


def _entry(key: str, plugin: bool) -> tuple[str, str]:
    """The oracle's reading of an entry key: the longest suffix."""
    if plugin and key.endswith("_win_alias_prefix"):
        return "win", key.removesuffix("_win_alias_prefix")
    return "alias_prefixes", key.removesuffix("_alias_prefix")


def _meaning(side: dict[str, t.Any], plugin: bool) -> Meaning:
    """One side, filed: its mappings, then its keys over them."""
    meaning: Meaning = {}
    for name, value in side.items():
        if isinstance(value, dict):
            meaning.update({(name, entry): text for entry, text in value.items()})
    for name, value in side.items():
        if not isinstance(value, dict):
            meaning[_entry(name, plugin)] = value
    return meaning


def _sides(tag: str, plugin: bool) -> list[dict[str, t.Any]]:
    """Every way one side writes `count` (ASQL's suffix) and `sum` of the
    plugin's mapping (the key `sum_win_alias_prefix`, which is ASQL's
    `sum_win` without the plugin): absent, as the key, in the mapping, and
    both in either order; and, beside them, `sum_win` in ASQL's mapping."""
    count = [
        [],
        [("count_alias_prefix", f"{tag}ck_")],
        [("alias_prefixes", {"count": f"{tag}cm_"})],
        [
            ("count_alias_prefix", f"{tag}ck_"),
            ("alias_prefixes", {"count": f"{tag}cm_"}),
        ],
        [
            ("alias_prefixes", {"count": f"{tag}cm_"}),
            ("count_alias_prefix", f"{tag}ck_"),
        ],
    ]
    mapping = (
        ("win", {"sum": f"{tag}sm_"})
        if plugin
        else ("alias_prefixes", {"sum_win": f"{tag}sm_"})
    )
    key = ("sum_win_alias_prefix", f"{tag}sk_")
    win = [[], [key], [mapping], [key, mapping], [mapping, key]]
    beside = [[], [("alias_prefixes", {"sum_win": f"{tag}am_"})]] if plugin else [[]]
    sides = []
    for parts in itertools.product(count, win, beside):
        side: dict[str, t.Any] = {}
        for name, value in itertools.chain(*parts):
            if isinstance(value, dict):
                side[name] = {**side.get(name, {}), **value}
            else:
                side[name] = value
        sides.append(side)
    return sides


def _module(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch, name: str, win: bool
) -> t.Any:
    (tmp_path / f"{name}.py").write_text(OBSERVER.format(setting=WIN if win else ""))
    monkeypatch.syspath_prepend(str(tmp_path))
    return importlib.import_module(name)


def _seen(module: t.Any, settings: dict[str, t.Any]) -> Meaning:
    module.SEEN.clear()
    asql.compile("from t", plugins=[module.plugin], **settings)
    (seen,) = module.SEEN
    return {
        (name, entry): text
        for name, mapping in seen.items()
        for entry, text in mapping.items()
    }


def _check(
    pairs: t.Iterable[tuple[dict[str, t.Any], dict[str, t.Any]]],
    merged: t.Callable[[dict[str, t.Any], dict[str, t.Any]], dict[str, t.Any]],
    module: t.Any,
    plugin: bool,
) -> None:
    wrong = []
    count = 0
    for base, override in pairs:
        count += 1
        expected = {**_meaning(base, plugin), **_meaning(override, plugin)}
        got = _seen(module, merged(base, override))
        if got != expected:
            wrong.append((base, override, got, expected))
    assert count >= 100
    assert not wrong, (len(wrong), wrong[:3])


def test_asql_s_own_registry(tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch) -> None:
    module = _module(tmp_path, monkeypatch, "merge_plain_observer", win=False)

    def merged(base: dict[str, t.Any], override: dict[str, t.Any]) -> dict[str, t.Any]:
        one, other = (
            CompileSettings.from_dict(base),
            CompileSettings.from_dict(override),
        )
        return one.merge_with(other).given()

    pairs = itertools.product(_sides("a", False), _sides("b", False))
    _check(pairs, merged, module, plugin=False)


def test_a_registry_the_views_know(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _module(tmp_path, monkeypatch, "merge_known_observer", win=True)
    registry = asql.ASQL.with_plugins([module.plugin]).REGISTRY

    def merged(base: dict[str, t.Any], override: dict[str, t.Any]) -> dict[str, t.Any]:
        one = CompileSettings.from_dict(base, registry=registry)
        other = CompileSettings.from_dict(override, registry=registry)
        return one.merge_with(other).given()

    pairs = itertools.product(_sides("a", True), _sides("b", True))
    _check(pairs, merged, module, plugin=True)


def test_one_side_knows_the_registry(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The side without one holds its keys as written; they are filed with
    the registry the other has."""
    module = _module(tmp_path, monkeypatch, "merge_half_observer", win=True)
    registry = asql.ASQL.with_plugins([module.plugin]).REGISTRY

    def merged(base: dict[str, t.Any], override: dict[str, t.Any]) -> dict[str, t.Any]:
        one = CompileSettings._over(None, dict(base))
        other = CompileSettings.from_dict(override, registry=registry)
        return one.merge_with(other).given()

    pairs = itertools.product(_sides("a", True), _sides("b", True))
    _check(pairs, merged, module, plugin=True)


def test_a_registry_known_after_the_merge(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A config that names its plugins files nothing until it is validated:
    the merge keeps what each side wrote, and validating files the sides in
    order, the base's and then the override's."""
    module = _module(tmp_path, monkeypatch, "merge_later_observer", win=True)

    def merged(base: dict[str, t.Any], override: dict[str, t.Any]) -> dict[str, t.Any]:
        listed = ["merge_later_observer:plugin"]
        one = ASQLConfig.from_dict({"plugins": listed, "compile": base})
        other = ASQLConfig.from_dict({"plugins": listed, "compile": override})
        one.compile = one.compile.merge_with(other.compile)
        return one.compile_kwargs()

    pairs = itertools.product(_sides("a", True), _sides("b", True))
    _check(pairs, merged, module, plugin=True)


def test_three_sides(tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A merge of a merge is the three sides in order."""
    module = _module(tmp_path, monkeypatch, "merge_three_observer", win=False)
    sides = _sides("a", False)[:5], _sides("b", False)[:5], _sides("c", False)[:5]
    for one, two, three in itertools.product(*sides):
        views = [CompileSettings.from_dict(each) for each in (one, two, three)]
        expected = {
            **_meaning(one, False),
            **_meaning(two, False),
            **_meaning(three, False),
        }
        left = views[0].merge_with(views[1]).merge_with(views[2])
        right = views[0].merge_with(views[1].merge_with(views[2]))
        assert _seen(module, left.given()) == expected, (one, two, three)
        assert _seen(module, right.given()) == expected, (one, two, three)


def test_equal_overrides_merge_to_the_same(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`a == b` says the two were given the same settings, in whatever
    order: merged over anything, they compile the same."""
    module = _module(tmp_path, monkeypatch, "merge_equal_observer", win=False)
    sides = _sides("b", False)
    bases = [CompileSettings.from_dict(each) for each in _sides("a", False)]
    checked = 0
    for one, other in itertools.product(sides, sides):
        a = CompileSettings.from_dict(one)
        b = CompileSettings.from_dict(dict(reversed(list(other.items()))))
        if a != b:
            continue
        checked += 1
        for base in bases:
            assert _seen(module, base.merge_with(a).given()) == _seen(
                module, base.merge_with(b).given()
            ), (base, one, other)
    assert checked >= len(sides)


def test_the_override_that_writes_an_entry_both_ways_keeps_its_key() -> None:
    """The case as reported: the key came first, and was deleted with the
    base's."""
    base = CompileSettings.from_dict({"count_alias_prefix": "a_"})
    first = CompileSettings.from_dict(
        {"count_alias_prefix": "b_", "alias_prefixes": {"count": "c_"}}
    )
    last = CompileSettings.from_dict(
        {"alias_prefixes": {"count": "c_"}, "count_alias_prefix": "b_"}
    )
    assert first == last
    query = "from t group by a (count(*))"
    expected = asql.transpile(query, alias_prefixes={"count": "b_"})
    for override in (first, last):
        for under in (base, CompileSettings()):
            merged = under.merge_with(override)
            assert asql.transpile(query, **merged.given()) == expected
