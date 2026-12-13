"""ASQL's overrides of sqlglot methods accept what sqlglot passes them.

ASQL subclasses sqlglot's parser, generator, tokenizer and dialect, private
methods included. When a sqlglot release adds a parameter to one of them
(`parse_set_operation(intersect_only=)`, `join_sql(join_op=)` in 30.38), the
override that lacks it raises `TypeError` in every test that reaches it. This
test names the method and the parameter instead.

The overrides are found by introspection: every function defined in the body
of a class in the `asql` package, when the nearest definition of that name
further up the class's MRO is a function of a sqlglot class.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import typing as t

import pytest

import asql

_P = inspect.Parameter
_POSITIONAL = (_P.POSITIONAL_ONLY, _P.POSITIONAL_OR_KEYWORD)
_VARIADIC = (_P.VAR_POSITIONAL, _P.VAR_KEYWORD)

Function = t.Callable[..., t.Any]


def _function(attribute: object) -> Function | None:
    """The plain function behind a class attribute, or None for anything else."""
    if isinstance(attribute, (staticmethod, classmethod)):
        attribute = attribute.__func__
    return t.cast(Function, attribute) if inspect.isfunction(attribute) else None


def _package(cls: type) -> str:
    return cls.__module__.split(".")[0]


def _asql_classes() -> list[type]:
    """Every class defined in the asql package with a sqlglot class above it."""
    found: dict[int, type] = {}

    def visit(cls: type) -> None:
        if id(cls) in found or _package(cls) != "asql":
            return
        if any(_package(base) == "sqlglot" for base in cls.__mro__):
            found[id(cls)] = cls
        # Dialects nest their Parser/Generator/Tokenizer classes.
        for value in list(vars(cls).values()):
            if inspect.isclass(value):
                visit(value)

    for info in pkgutil.walk_packages(asql.__path__, "asql."):
        if info.name.rsplit(".", 1)[-1] == "__main__":
            # Importing it runs the `asql` command.
            continue
        module = importlib.import_module(info.name)
        for value in list(vars(module).values()):
            if inspect.isclass(value):
                visit(value)
    return sorted(found.values(), key=lambda cls: (cls.__module__, cls.__qualname__))


def _overrides() -> list[tuple[type, str, Function, type]]:
    """(asql class, method name, the override, the sqlglot class it replaces)."""
    result = []
    for cls in _asql_classes():
        for name, attribute in vars(cls).items():
            override = _function(attribute)
            if override is None:
                continue
            for base in cls.__mro__[1:]:
                if name not in vars(base):
                    continue
                # The nearest definition is the one replaced, wherever it is.
                if (
                    _package(base) == "sqlglot"
                    and _function(vars(base)[name]) is not None
                ):
                    result.append((cls, name, override, base))
                break
    return result


def signature_mismatches(override: Function, upstream: Function) -> list[str]:
    """Why `override` cannot take every call `upstream` accepts; empty if it can.

    The override must have each of upstream's parameters, by the same name:
    positional ones at the same position, keyword-only ones as a keyword. It
    may add parameters that have defaults, and `**kwargs` stands in for any
    parameter upstream takes by keyword that the override does not name
    (`*args` for a positional-only one), as long as no parameter of the
    override's own sits at its position.
    """
    ours = inspect.signature(override).parameters
    theirs = inspect.signature(upstream).parameters
    our_positional = [p for p in ours.values() if p.kind in _POSITIONAL]
    var_positional = any(p.kind is _P.VAR_POSITIONAL for p in ours.values())
    var_keyword = any(p.kind is _P.VAR_KEYWORD for p in ours.values())
    problems: list[str] = []
    matched: set[str] = set()

    position = 0
    for param in theirs.values():
        mine = ours.get(param.name)
        if param.kind in _POSITIONAL:
            at_position = (
                our_positional[position] if position < len(our_positional) else None
            )
            position += 1
            if at_position is not None and at_position.name == param.name:
                matched.add(param.name)
                if (
                    param.kind is _P.POSITIONAL_OR_KEYWORD
                    and at_position.kind is _P.POSITIONAL_ONLY
                ):
                    problems.append(
                        f"parameter `{param.name}` is positional-only in the "
                        "override; sqlglot accepts it by keyword"
                    )
                if param.default is not _P.empty and at_position.default is _P.empty:
                    problems.append(
                        f"parameter `{param.name}` has a default in sqlglot "
                        "and none in the override"
                    )
            elif mine is not None and mine.kind in _POSITIONAL:
                matched.add(param.name)
                problems.append(
                    f"parameter `{param.name}` is at a different position than "
                    "in sqlglot"
                )
            elif at_position is not None:
                problems.append(
                    f"parameter `{param.name}` is missing (the override has "
                    f"`{at_position.name}` in its place)"
                )
            elif not (
                var_positional if param.kind is _P.POSITIONAL_ONLY else var_keyword
            ):
                problems.append(f"parameter `{param.name}` is missing")
        elif param.kind is _P.KEYWORD_ONLY:
            if mine is not None and mine.kind in (
                _P.KEYWORD_ONLY,
                _P.POSITIONAL_OR_KEYWORD,
            ):
                matched.add(param.name)
                if param.default is not _P.empty and mine.default is _P.empty:
                    problems.append(
                        f"keyword parameter `{param.name}` has a default in "
                        "sqlglot and none in the override"
                    )
            elif not var_keyword:
                problems.append(f"keyword parameter `{param.name}` is missing")
        elif param.kind is _P.VAR_POSITIONAL and not var_positional:
            problems.append(f"`*{param.name}` is missing")
        elif param.kind is _P.VAR_KEYWORD and not var_keyword:
            problems.append(f"`**{param.name}` is missing")

    problems.extend(
        f"parameter `{mine.name}` is the override's own and has no default, "
        "so sqlglot's calls cannot fill it"
        for mine in ours.values()
        if mine.name not in matched
        and mine.kind not in _VARIADIC
        and mine.default is _P.empty
    )
    return problems


_OVERRIDES = _overrides()


def test_the_overrides_are_found() -> None:
    names = {(cls.__name__, name) for cls, name, _, _ in _OVERRIDES}
    # The two that broke on sqlglot 30.38, and others across the classes.
    assert ("ASQLParser", "parse_set_operation") in names
    assert ("ASQLGenerator", "join_sql") in names
    assert ("ASQLParser", "_parse_table") in names
    assert ("ASQLGenerator", "cast_sql") in names
    assert {cls.__name__ for cls, _, _, _ in _OVERRIDES} > {
        "ASQLParser",
        "ASQLGenerator",
    }
    assert len(names) > 30


@pytest.mark.parametrize(
    ("cls", "name", "override", "base"),
    _OVERRIDES,
    ids=[f"{cls.__qualname__}.{name}" for cls, name, _, _ in _OVERRIDES],
)
def test_override_accepts_sqlglot_parameters(
    cls: type, name: str, override: Function, base: type
) -> None:
    upstream = _function(vars(base)[name])
    assert upstream is not None
    problems = signature_mismatches(override, upstream)
    assert not problems, (
        f"{cls.__module__}.{cls.__qualname__}.{name}{inspect.signature(override)} "
        f"overrides sqlglot's {base.__qualname__}.{name}"
        f"{inspect.signature(upstream)}: " + "; ".join(problems)
    )


def _signature(text: str) -> Function:
    """A function with the given parameter list, for the cases below."""
    namespace: dict[str, t.Any] = {}
    exec(f"def method({text}): ...", namespace)
    return t.cast(Function, namespace["method"])


class TestTheCheckItself:
    """The comparison catches what a sqlglot release can do to a signature."""

    @pytest.mark.parametrize(
        ("upstream", "override", "expected"),
        [
            (
                "self, this, consume_pipe=False, intersect_only=False",
                "self, this, consume_pipe=False",
                ["parameter `intersect_only` is missing"],
            ),
            (
                "self, expression, *, join_op=None",
                "self, expression",
                ["keyword parameter `join_op` is missing"],
            ),
            (
                "self, expression, safe_prefix=None",
                "self, expression, prefix=None",
                [
                    "parameter `safe_prefix` is missing (the override has "
                    "`prefix` in its place)"
                ],
            ),
            (
                "self, nested=False",
                "self, nested",
                [
                    "parameter `nested` has a default in sqlglot and none in the override"
                ],
            ),
            (
                "self, this",
                "self, this, stashed",
                [
                    "parameter `stashed` is the override's own and has no "
                    "default, so sqlglot's calls cannot fill it"
                ],
            ),
            (
                "self, *expressions",
                "self, expressions",
                [
                    "`*expressions` is missing",
                    "parameter `expressions` is the override's own and has no "
                    "default, so sqlglot's calls cannot fill it",
                ],
            ),
            # A positional call would put `pretty` in `schema`.
            (
                "self, pretty=None, identify=False",
                "self, schema=None, **kwargs",
                [
                    "parameter `pretty` is missing (the override has `schema` "
                    "in its place)"
                ],
            ),
            # *args cannot take `consume_pipe=` by keyword.
            (
                "self, this, consume_pipe=False",
                "self, this, *args",
                ["parameter `consume_pipe` is missing"],
            ),
        ],
    )
    def test_reports(self, upstream: str, override: str, expected: list[str]) -> None:
        assert signature_mismatches(_signature(override), _signature(upstream)) == (
            expected
        )

    def test_reordered_parameters(self) -> None:
        problems = signature_mismatches(
            _signature("self, b=2, a=1"), _signature("self, a=1, b=2")
        )
        assert problems == [
            "parameter `a` is at a different position than in sqlglot",
            "parameter `b` is at a different position than in sqlglot",
        ]

    @pytest.mark.parametrize(
        ("upstream", "override"),
        [
            ("self, this", "self, this, stashed=None"),
            (
                "self, this, consume_pipe=False, *, join_op=None",
                "self, *args, **kwargs",
            ),
            ("self, this, *, join_op=None", "self, this, **kwargs"),
            ("self, this, consume_pipe=False", "self, this, **kwargs"),
            ("self, pretty=None, identify=False", "self, *, schema=None, **kwargs"),
            ("self, this, *, join_op=None", "self, this, join_op=None"),
            ("self, this", "self, this=None"),
        ],
    )
    def test_accepts(self, upstream: str, override: str) -> None:
        assert signature_mismatches(_signature(override), _signature(upstream)) == []
