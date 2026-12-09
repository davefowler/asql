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

import copy
import dataclasses
import importlib
import itertools
import pickle
import random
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


# -- any sequence of what can be done to a view ---------------------------------
#
# The oracle holds what a view means and nothing of how the view holds it:
# the value of each entry of each mapping, `(setting, entry) -> value`, and
# the plain settings. Whatever is done to a view is one line on that:
#
# - settings given together: the entries of their mappings, then each key
#   of one entry over them (`Meant.of`);
# - a merge: the override's entries over the base's (`Meant.over`),
#   whatever was done to either before;
# - a key assigned: that entry; a plain setting assigned: its value; a
#   mapping assigned: its entries, and no other entry of that setting
#   (`Meant.assign`);
# - an entry set through the mapping read from the view: that entry, and
#   an entry removed through it: that entry, whichever way it was given
#   (`Meant.change`);
# - a list changed through the one read from the view: the list;
# - a copy, a pickle round trip, `validate()`: nothing.
#
# Nothing done to a view is lost: it shows in the next compile, or it raised.

WATCHER = (
    "from asql import Plugin\n"
    "plugin = Plugin('acme')\n"
    "SEEN = []\n"
    "{setting}"
    "@plugin.rewrite('seen', stage='compile')\n"
    "def seen(ast, ctx):\n"
    "    SEEN.append(({{name: dict(ctx.settings.get(name) or {{}})"
    " for name in ('win', 'alias_prefixes')}}, ctx.settings.get('week_start'),"
    " list(ctx.settings.get('marks') or [])))\n"
)
MARKS = "plugin.setting('marks', [])\n"
Model = tuple[Meaning, str, list[str]]


def _watched(module: t.Any, settings: dict[str, t.Any]) -> Model:
    module.SEEN.clear()
    asql.compile("from t", plugins=[module.plugin], **settings)
    ((seen, week, marks),) = module.SEEN
    entries = {
        (name, entry): text
        for name, mapping in seen.items()
        for entry, text in mapping.items()
    }
    return entries, week, marks


@dataclasses.dataclass
class Meant:
    """What a view means: what a compile pass reads from it."""

    entries: Meaning
    week: str = "monday"
    marks: list[str] = dataclasses.field(default_factory=list)

    @classmethod
    def of(cls, given: dict[str, t.Any], plugin: bool) -> Meant:
        given = dict(given)
        week = given.pop("week_start", "monday")
        marks = list(given.pop("marks", []))
        return cls(_meaning(given, plugin), week, marks)

    def over(self, base: Meant) -> Meant:
        return Meant(
            {**base.entries, **self.entries},
            base.week if self.week == "monday" else self.week,
            list(self.marks or base.marks),
        )

    def assign(self, name: str, value: t.Any, plugin: bool) -> None:
        if name == "week_start":
            self.week = value
        elif name == "marks":
            self.marks = list(value)
        elif isinstance(value, dict):
            others = {k: v for k, v in self.entries.items() if k[0] != name}
            self.entries = {**others, **{(name, e): v for e, v in value.items()}}
        else:
            self.entries[_entry(name, plugin)] = value

    def change(
        self, name: str, how: str, entry: str, text: str, shown: t.Collection[str]
    ) -> None:
        """A change made through the mapping `name` read from the view,
        which showed the entries `shown`."""
        if how in ("item", "update") or (how == "setdefault" and entry not in shown):
            self.entries[(name, entry)] = text
        for removed in {"pop": {entry} & set(shown), "clear": shown}.get(how, ()):
            self.entries.pop((name, removed), None)

    def mapping(self, name: str) -> dict[str, str]:
        return {
            entry: v for (setting, entry), v in self.entries.items() if setting == name
        }

    def seen(self) -> Model:
        return self.entries, self.week, self.marks

    def given_together(self) -> dict[str, t.Any]:
        """Settings that mean this, each entry in its mapping."""
        one: dict[str, t.Any] = (
            {} if self.week == "monday" else {"week_start": self.week}
        )
        if self.marks:
            one["marks"] = list(self.marks)
        for (setting, entry), text in self.entries.items():
            one.setdefault(setting, {})[entry] = text
        return one


CHANGES: dict[str, t.Callable[[t.Any, str, str], t.Any]] = {
    "item": lambda held, entry, text: held.__setitem__(entry, text),
    "update": lambda held, entry, text: held.update({entry: text}),
    "setdefault": lambda held, entry, text: held.setdefault(entry, text),
    "pop": lambda held, entry, text: held.pop(entry, None),
    "clear": lambda held, entry, text: held.clear(),
    "append": lambda held, entry, text: held.append(text),
    "extend": lambda held, entry, text: held.extend([text, entry]),
    "insert": lambda held, entry, text: held.insert(0, text),
    "reverse": lambda held, entry, text: held.reverse(),
}
MAPPING_CHANGES = ["item", "update", "setdefault", "pop", "clear"]
LIST_CHANGES = ["append", "extend", "insert", "reverse"]
DECLARED = ("alias_prefixes", "week_start")


def _steps(rng: random.Random, plugin: bool, config: bool) -> list[tuple[str, t.Any]]:
    steps: list[tuple[str, t.Any]] = []
    for at in range(rng.randint(1, 8)):
        kind = rng.choice(
            ["merge", "merge", "under", "set", "set", "change", "change"]
            + ["held", "held", "earlier", "earlier"]
            + ["copy", "deepcopy", "pickle"]
            + (["validate"] if config else [])
        )
        if kind in ("merge", "under"):
            steps.append((kind, rng.choice(_sides(f"s{at}", plugin))))
        elif kind == "earlier":
            # The view as it was after an earlier step, over or under it.
            steps.append((kind, (rng.random() < 0.5, rng.randrange(8))))
        elif kind == "set":
            name = rng.choice(
                ["week_start", "alias_prefixes", "count_alias_prefix", "win"]
                + ["sum_win_alias_prefix", "marks"]
            )
            value: t.Any = f"v{at}_"
            if name == "week_start":
                value = "sunday"
            elif name == "alias_prefixes":
                value = {rng.choice(["count", "sum_win", "avg"]): f"v{at}_"}
            elif name == "win":
                value = {"sum": f"v{at}_"}
            elif name == "marks":
                value = [f"v{at}_"]
            steps.append((kind, (name, value)))
        elif kind in ("change", "held"):
            name = rng.choice(["alias_prefixes", "alias_prefixes", "win", "marks"])
            how = rng.choice(LIST_CHANGES if name == "marks" else MAPPING_CHANGES)
            entry = rng.choice(
                ["sum"] if name == "win" else ["count", "sum_win", "avg"]
            )
            steps.append((kind, (name, how, entry, f"c{at}_")))
        else:
            steps.append((kind, None))
    return steps


@pytest.mark.parametrize("mode", ["asql's own", "a config that names a plugin"])
def test_any_sequence_of_steps_means_what_the_rules_say(
    mode: str, tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = mode != "asql's own"
    name = "merge_steps_config" if config else "merge_steps_plain"
    (tmp_path / f"{name}.py").write_text(
        WATCHER.format(setting=WIN + MARKS if config else "")
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    module = importlib.import_module(name)
    listed = [f"{name}:plugin"]

    def view(side: dict[str, t.Any]) -> CompileSettings:
        if config:
            return ASQLConfig.from_dict({"plugins": listed, "compile": side}).compile
        return CompileSettings.from_dict(side)

    def kwargs(settings: CompileSettings) -> dict[str, t.Any]:
        if not config:
            return settings.given()
        holder = ASQLConfig.from_dict({"plugins": listed})
        holder.compile = copy.deepcopy(settings)
        return holder.compile_kwargs()

    def filed(settings: CompileSettings) -> CompileSettings:
        """A copy of `settings` with each entry in its mapping."""
        settings = copy.deepcopy(settings)
        if config:
            holder = ASQLConfig.from_dict({"plugins": listed})
            holder.compile = settings
            holder.validate()
        else:
            from asql.stdlib import REGISTRY

            settings.filed_by(REGISTRY)
        return settings

    rng = random.Random(60)
    done = dict.fromkeys(
        ("set", "put", "removed", "list", "held", "let go", "read", "beside a key")
        + ("earlier",),
        0,
    )

    def missing(key: str) -> bool:
        """Whether the view has no attribute `key`."""
        if key in DECLARED or key in written:
            return False
        return not (known and key in ("win", "marks"))

    def sure(key: str, entry: str) -> bool:
        """Whether the view can know what the entry means: not while a
        plugin it has not seen may claim `sum_win_alias_prefix`, which
        reads as ASQL's `sum_win` until then, and never as an entry of a
        mapping ASQL does not know."""
        if not config or known:
            return True
        return key == "alias_prefixes" and entry != "sum_win"

    def reads(held: t.Any, key: str) -> None:
        """The mapping read is what the view means, where it can know."""
        if key == "marks":
            assert held == meant.marks, told
            return
        expected = meant.mapping(key)
        assert {e: v for e, v in held.items() if sure(key, e)} == {
            e: v for e, v in expected.items() if sure(key, e)
        }, (told, held, expected)
        done["read"] += 1

    def through(held: t.Any, key: str, how: str, entry: str, text: str) -> None:
        """Change `held`, read from the view now or before: the change is
        made to the setting as the view has it now."""
        now = getattr(current, key)
        reads(now, key)
        shown = set(now)
        CHANGES[how](held, entry, text)
        if key == "marks":
            CHANGES[how](meant.marks, entry, text)
            done["list"] += 1
        else:
            meant.change(key, how, entry, text, shown)
            done["removed" if how in ("pop", "clear") else "put"] += 1
            done["beside a key"] += bool(written)
        # It then holds what the setting does.
        reads(held, key)
        assert held == getattr(current, key), told

    for number in range(1000):
        first = dict(rng.choice(_sides("s", config)))
        if config and rng.random() < 0.5:
            first["marks"] = ["m0"]
        current, meant = view(first), Meant.of(first, config)
        # The names it was given that ASQL does not declare, which are its
        # attributes until the plugins are known and each is filed.
        written = set(first) - set(DECLARED)
        known = False
        steps = _steps(rng, config, config)
        # What was read from the view as it is now, and kept: changed later,
        # after other things were done to the view.
        kept: dict[str, t.Any] = {}
        past: list[tuple[CompileSettings, Meant, set[str]]] = []
        for kind, argument in steps:
            told = (number, first, steps, kind, argument)
            if kind not in ("set", "change", "held", "validate"):
                kept = {}  # another view from here on
            if kind == "merge":
                current = current.merge_with(view(argument))
                meant = Meant.of(argument, config).over(meant)
                written |= set(argument) - set(DECLARED)
            elif kind == "under":
                current = view(argument).merge_with(current)
                meant = meant.over(Meant.of(argument, config))
                written |= set(argument) - set(DECLARED)
            elif kind == "earlier":
                over, which = argument
                if not past:
                    continue
                was, meant_then, written_then = past[which % len(past)]
                if over:
                    current = current.merge_with(was)
                    meant = copy.deepcopy(meant_then).over(meant)
                else:
                    current = was.merge_with(current)
                    meant = meant.over(meant_then)
                written |= written_then
                done["earlier"] += 1
            elif kind == "set":
                key, value = argument
                try:
                    setattr(current, key, copy.copy(value))
                except AttributeError:
                    # Not a setting this view knows, and not given before
                    # (or given and since filed away by `validate()`).
                    assert missing(key), told
                    continue
                assert not missing(key), told
                done["set"] += 1
                meant.assign(key, value, config)
            elif kind == "change":
                key, how, entry, text = argument
                try:
                    held = getattr(current, key)
                except AttributeError:
                    assert missing(key), told
                    continue
                assert not missing(key), told
                through(held, key, how, entry, text)
                kept[key] = held
            elif kind == "held":
                key, how, entry, text = argument
                if key not in kept and kept:
                    # Whichever was kept, changed the plainest way.
                    key = next(iter(kept))
                    how = "append" if key == "marks" else "item"
                    entry = "sum" if key == "win" else entry
                if key not in kept:
                    continue
                held = kept[key]
                if type(held) in (dict, list) and getattr(current, key) is not held:
                    # The view's own mapping when it was read, and since
                    # replaced by an assignment: it is no longer the
                    # view's, as with any attribute that holds a mapping.
                    CHANGES[how](held, entry, text)
                    done["let go"] += 1
                else:
                    # Still the view's own, or one that writes through.
                    through(held, key, how, entry, text)
                    done["held"] += 1
            elif kind == "validate":
                holder = ASQLConfig.from_dict({"plugins": listed})
                holder.compile = current
                holder.validate()
            else:
                before = current
                if kind == "copy":
                    current = copy.copy(before)
                elif kind == "deepcopy":
                    current = copy.deepcopy(before)
                else:
                    current = pickle.loads(pickle.dumps(before))
                assert current == before, told
            # A view with nothing given has nothing to file, and is not
            # tied to the config's plugins by being looked at. One that
            # knows its plugins files what it is merged with as it is
            # merged.
            known = current._registry is not None
            if known:
                written = set()
            assert _watched(module, kwargs(current)) == meant.seen(), (
                told,
                current._sides,
            )
            # No side of a view is empty, but the one side of an empty view.
            assert all(current._sides) or current._sides == [{}], (told, current._sides)
            # Filed, it is the view made of what the oracle says it means.
            fresh = filed(view(meant.given_together()))
            assert filed(current) == fresh, (told, current._sides, fresh._sides)
            past.append((copy.deepcopy(current), copy.deepcopy(meant), set(written)))
    assert done["set"] > 100 and done["put"] > 100 and done["removed"] > 50, done
    assert done["held"] > 50 and done["beside a key"] > 100, done
    assert done["earlier"] > 100, done
    assert not config or done["list"] > 30, done


def _crosses(earlier: dict[str, t.Any], later: dict[str, t.Any]) -> bool:
    """The rule, written out for the keys of `_sides`: the two cannot be
    one side when the earlier has a key the later does not repeat, and the
    later gives, in a mapping, an entry the key may be: in one mapping the
    key would win, and given later the mapping's entry does."""

    def given(name: str, entry: str) -> bool:
        return entry in later.get(name, {})

    return any(
        key in earlier and key not in later and may_be
        for key, may_be in (
            ("count_alias_prefix", given("alias_prefixes", "count")),
            (
                "sum_win_alias_prefix",
                given("alias_prefixes", "sum_win") or given("win", "sum"),
            ),
        )
    )


@pytest.mark.parametrize("plugin", [False, True])
def test_two_sides_are_one_unless_a_later_entry_meets_an_earlier_key(
    plugin: bool,
) -> None:
    """Without a registry, `win` is no setting ASQL knows: a mapping under
    that name may have `sum_win_alias_prefix` as the key of its `sum`."""
    counts = {1: 0, 2: 0}
    for one, other in itertools.product(_sides("a", plugin), _sides("b", plugin)):
        # A config keeps a name it does not know yet (`win`) for the
        # plugins it lists, which are not loaded before it is validated.
        first, second = (
            ASQLConfig.from_dict(
                {"plugins": ["not_loaded:yet"], "compile": side}
            ).compile
            if plugin
            else CompileSettings.from_dict(side)
            for side in (one, other)
        )
        merged = first.merge_with(second)
        expected = 2 if _crosses(one, other) else 1
        if not (one or other):
            assert merged._sides == [{}]
        elif not one or not other:
            assert merged._sides == [one or other]
        else:
            assert len(merged._sides) == expected, (one, other, merged._sides)
            counts[expected] += 1
    assert counts[1] > 100 and counts[2] > 50, counts


class TestAViewThatWasNeverMerged:
    """The cases as reported."""

    def test_a_mapping_assigned_is_the_mapping(self) -> None:
        """No entry of it is left from a key given before, which a read of
        the mapping showed as an entry."""
        settings = CompileSettings.from_dict({"count_alias_prefix": "a_"})
        assert settings.alias_prefixes == {"count": "a_"}
        settings.alias_prefixes = {"avg": "v_"}
        settings.alias_prefixes["sum"] = "s_"
        assert len(settings._sides) == 1
        assert settings.alias_prefixes == {"avg": "v_", "sum": "s_"}
        assert settings.given() == {"alias_prefixes": {"avg": "v_", "sum": "s_"}}
        # The key assigned again is the entry again.
        settings.count_alias_prefix = "b_"  # type: ignore[attr-defined]
        assert settings.alias_prefixes == {"avg": "v_", "sum": "s_", "count": "b_"}

    def test_an_entry_given_as_a_key_too_is_the_one_changed_last(self) -> None:
        """In one mapping the key would win, and the change would be lost."""
        settings = CompileSettings.from_dict({"count_alias_prefix": "a_"})
        settings.alias_prefixes["count"] = "c_"
        query = "from t group by a (count(*))"
        assert asql.transpile(query, **settings.given()) == asql.transpile(
            query, alias_prefixes={"count": "c_"}
        )

    def test_an_assignment_leaves_no_empty_side(self) -> None:
        settings = CompileSettings.from_dict({"count_alias_prefix": "a_"})
        for text in ("b_", "c_", "d_"):
            settings.count_alias_prefix = text  # type: ignore[attr-defined]
        assert settings._sides == [{"count_alias_prefix": "d_"}]
        assert settings == CompileSettings.from_dict({"count_alias_prefix": "d_"})

    def test_plain_settings_are_one_mapping_changed_in_place(self) -> None:
        settings = CompileSettings(week_start="sunday")
        held = settings.alias_prefixes
        held["count"] = "n_"
        assert type(held) is dict and settings.alias_prefixes is held
        assert settings._sides == [
            {"week_start": "sunday", "alias_prefixes": {"count": "n_"}}
        ]


def test_a_merged_view_equals_the_flat_one_of_the_same_settings() -> None:
    merged = CompileSettings.from_dict({"count_alias_prefix": "a_"}).merge_with(
        CompileSettings.from_dict({"alias_prefixes": {"sum": "s_"}})
    )
    flat = CompileSettings.from_dict(
        {"count_alias_prefix": "a_", "alias_prefixes": {"sum": "s_"}}
    )
    assert merged == flat
    assert CompileSettings(week_start="sunday").merge_with(merged) == flat.merge_with(
        CompileSettings(week_start="sunday")
    )


def test_a_mapping_held_across_an_assignment_changes_the_setting_as_it_is() -> None:
    """The case as reported: what was read is not written back whole."""
    merged = CompileSettings.from_dict({"count_alias_prefix": "a_"}).merge_with(
        CompileSettings.from_dict({"alias_prefixes": {"count": "c_"}})
    )
    held = merged.alias_prefixes
    merged.count_alias_prefix = "Q_"  # type: ignore[attr-defined]
    merged.alias_prefixes = {"avg": "v_"}
    held["sum"] = "S_"
    assert held == {"avg": "v_", "sum": "S_"}
    assert merged.alias_prefixes == held
    assert merged.given() == {"alias_prefixes": {"avg": "v_", "sum": "S_"}}


QUERY = "from t group by a (count(*), sum(b))"


def _compiled(settings: CompileSettings) -> str:
    return asql.transpile(QUERY, **settings.given())


def _key_and_mapping(order: str, shape: str) -> CompileSettings:
    """A view where `count` is given by its key, `Q_`, and by the mapping,
    `c_`: together in one mapping of settings, or by a merge and an
    assignment of the key."""
    given = [("alias_prefixes", {"count": "c_"}), ("count_alias_prefix", "Q_")]
    if order == "the key first":
        given.reverse()
    if shape == "flat":
        return CompileSettings.from_dict(dict(given))
    (first, value), (second, other) = given
    start = "a_" if first == "count_alias_prefix" else value
    after = "a_" if second == "count_alias_prefix" else other
    merged = CompileSettings.from_dict({first: start}).merge_with(
        CompileSettings.from_dict({second: after})
    )
    merged.count_alias_prefix = "Q_"  # type: ignore[attr-defined]
    return merged


@pytest.mark.parametrize("order", ["the mapping first", "the key first"])
@pytest.mark.parametrize("shape", ["flat", "merged"])
@pytest.mark.parametrize(
    "change",
    [
        lambda held: held.__setitem__("sum", "S_"),
        lambda held: held.update(sum="S_"),
        lambda held: held.setdefault("sum", "S_"),
        lambda held: held.__ior__({"sum": "S_"}),
    ],
    ids=["item", "update", "setdefault", "ior"],
)
@pytest.mark.parametrize("kept", [False, True])
def test_an_entry_set_through_the_mapping_leaves_the_others_as_they_were(
    order: str, shape: str, change: t.Callable[[t.Any], t.Any], kept: bool
) -> None:
    """The case as reported: `count` is its key's `Q_`, and setting `sum`
    in the mapping read from the view wrote the mapping back whole, with
    the `c_` it holds for `count`."""
    settings = _key_and_mapping(order, shape)
    expected = asql.transpile(QUERY, alias_prefixes={"count": "Q_"})
    assert _compiled(settings) == expected
    held = settings.alias_prefixes
    # The mapping read is what the view means.
    assert held == {"count": "Q_"}
    if kept:
        settings.week_start = "sunday"
        settings.week_start = "monday"
    change(held)
    assert held == settings.alias_prefixes == {"count": "Q_", "sum": "S_"}
    assert _compiled(settings) == asql.transpile(
        QUERY, alias_prefixes={"count": "Q_", "sum": "S_"}
    )
    # Setting the entry itself is that entry, whichever way it was given.
    settings.alias_prefixes["count"] = "n_"
    assert _compiled(settings) == asql.transpile(
        QUERY, alias_prefixes={"count": "n_", "sum": "S_"}
    )


@pytest.mark.parametrize("order", ["the mapping first", "the key first"])
@pytest.mark.parametrize("shape", ["flat", "merged"])
@pytest.mark.parametrize(
    "remove",
    [
        lambda held: held.__delitem__("count"),
        lambda held: held.pop("count"),
        lambda held: held.popitem(),
        lambda held: held.clear(),
    ],
    ids=["del", "pop", "popitem", "clear"],
)
def test_an_entry_removed_through_the_mapping_is_given_no_longer(
    order: str, shape: str, remove: t.Callable[[t.Any], t.Any]
) -> None:
    """Whichever way it was given: by the mapping, by a key of its own, or
    both. Nothing under it comes back."""
    settings = _key_and_mapping(order, shape)
    assert remove(settings.alias_prefixes) in (None, "Q_", ("count", "Q_"))
    assert settings.alias_prefixes == {}
    assert _compiled(settings) == asql.transpile(QUERY)
    assert "count_alias_prefix" not in settings.given()
    for other in (
        copy.copy(settings),
        copy.deepcopy(settings),
        pickle.loads(pickle.dumps(settings)),
        CompileSettings(week_start="sunday").merge_with(settings),
    ):
        assert _compiled(other) == asql.transpile(QUERY), other._sides
    # Under a merge it is a view that gives nothing for the entry.
    base = CompileSettings.from_dict({"count_alias_prefix": "b_"})
    for merged in (base.merge_with(settings), settings.merge_with(base)):
        assert _compiled(merged) == asql.transpile(
            QUERY, alias_prefixes={"count": "b_"}
        ), merged._sides
    # Assigned again, by the key or in the mapping, it is the entry.
    settings.count_alias_prefix = "k_"  # type: ignore[attr-defined]
    assert _compiled(settings) == asql.transpile(QUERY, alias_prefixes={"count": "k_"})
    del settings.alias_prefixes["count"]
    settings.alias_prefixes["count"] = "m_"
    assert _compiled(settings) == asql.transpile(QUERY, alias_prefixes={"count": "m_"})


def test_a_key_a_plugin_claims_is_not_removed_with_asql_s_entry(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`sum_win_alias_prefix` reads as ASQL's `sum_win` until the plugin
    that claims it for its own `win` is known. Removed as the entry of
    `alias_prefixes`, it is still the plugin's."""
    module = _module(tmp_path, monkeypatch, "removed_beside_a_plugin", win=True)
    listed = ["removed_beside_a_plugin:plugin"]
    for remove in ("del", "clear", "assign"):
        config = ASQLConfig.from_dict(
            {
                "plugins": listed,
                "compile": {
                    "sum_win_alias_prefix": "k_",
                    "alias_prefixes": {"sum_win": "m_", "avg": "v_"},
                },
            }
        )
        held = config.compile.alias_prefixes
        assert held == {"sum_win": "k_", "avg": "v_"}
        if remove == "del":
            del held["sum_win"]
            left = {("alias_prefixes", "avg"): "v_"}
        elif remove == "clear":
            held.clear()
            left = {}
        else:
            config.compile.alias_prefixes = {"min": "lo_"}
            left = {("alias_prefixes", "min"): "lo_"}
        # With ASQL's settings alone the key is the entry, and went with it.
        assert "sum_win_alias_prefix" not in config.compile.given()
        assert _seen(module, config.compile_kwargs()) == {**left, ("win", "sum"): "k_"}


def test_a_plain_view_s_mapping_is_let_go_by_an_assignment() -> None:
    """One mapping of settings by name holds its mappings themselves, as
    any object does its attributes: assigned another, the one read before
    is no longer the view's, and a change to it changes nothing."""
    settings = CompileSettings(alias_prefixes={"count": "n_"})
    held = settings.alias_prefixes
    settings.alias_prefixes = {"avg": "v_"}
    held["sum"] = "s_"
    assert settings.alias_prefixes == {"avg": "v_"}
    assert held == {"count": "n_", "sum": "s_"}


def test_a_mapping_read_from_several_sides_writes_what_is_done_to_it() -> None:
    merged = CompileSettings.from_dict({"count_alias_prefix": "a_"}).merge_with(
        CompileSettings.from_dict({"alias_prefixes": {"count": "m_"}})
    )
    assert len(merged._sides) == 2
    held = merged.alias_prefixes
    held["avg"] = "v_"
    held.update(sum="s_")
    del held["count"]
    held |= {"min": "lo_"}
    assert merged.alias_prefixes == {"avg": "v_", "sum": "s_", "min": "lo_"}
    query = "from t group by a (count(*), avg(x), sum(x), min(x))"
    assert asql.transpile(query, **merged.given()) == asql.transpile(
        query, alias_prefixes={"avg": "v_", "sum": "s_", "min": "lo_"}
    )
    # What was read is plain data to whoever copies or stores it.
    assert (
        type(copy.copy(held)) is dict and type(pickle.loads(pickle.dumps(held))) is dict
    )
    other = CompileSettings()
    other.alias_prefixes = held
    assert type(other._sides[0]["alias_prefixes"]) is dict


def test_an_assignment_after_a_merge_is_kept() -> None:
    """The case as reported."""
    merged = CompileSettings.from_dict({"count_alias_prefix": "a_"}).merge_with(
        CompileSettings.from_dict({"alias_prefixes": {"sum": "s_"}})
    )
    merged.count_alias_prefix = "z_"  # type: ignore[attr-defined]
    merged.week_start = "sunday"
    again = CompileSettings().merge_with(merged)
    query = "from t group by a (count(*))"
    for settings in (
        merged,
        again,
        copy.copy(merged),
        pickle.loads(pickle.dumps(merged)),
    ):
        assert settings.week_start == "sunday"
        assert asql.transpile(query, **settings.given()) == asql.transpile(
            query, alias_prefixes={"count": "z_"}, week_start="sunday"
        )
    assert copy.copy(merged) == merged
    assert copy.deepcopy(merged) == merged


def test_a_key_taken_back_alone_is_still_filed_for_the_plugin(
    tmp_path: t.Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read by ASQL's settings the view then gives nothing, and it is
    still filed by `validate()`, which has the plugin."""
    module = _module(tmp_path, monkeypatch, "taken_back_alone", win=True)
    config = ASQLConfig.from_dict(
        {
            "plugins": ["taken_back_alone:plugin"],
            "compile": {"sum_win_alias_prefix": "k_"},
        }
    )
    del config.compile.alias_prefixes["sum_win"]
    assert config.compile.given() == {}
    assert _seen(module, config.compile_kwargs()) == {("win", "sum"): "k_"}
