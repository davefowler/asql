"""The dialect classes built for plugin sets are not kept for ever.

`ASQL.with_plugins` builds a class per plugin set, and the class holds the
plugins. A server that makes a plugin set per request must not keep every
one: the classes of the sets used most recently are kept, the rest are
dropped and can be collected.
"""

from __future__ import annotations

import gc
import weakref

import asql
from asql.dialect import ASQL
from asql.dialect.dialect import RecentClasses
from asql.visual_dialect import VisualASQL


def _plugin(n: int) -> asql.Plugin:
    plugin = asql.Plugin(f"cache_test_{n}")
    plugin.define(f"def times_{n}(x) = x * {n}")
    return plugin


def test_fresh_plugin_sets_do_not_accumulate() -> None:
    first = _plugin(0)
    watched = weakref.ref(ASQL.with_plugins([first]))
    watched_plugin = weakref.ref(first)
    del first
    for n in range(1, RecentClasses.LIMIT + 20):
        plugin = _plugin(n)
        ASQL.with_plugins([plugin])
        VisualASQL.with_plugins([plugin])
    assert len(ASQL._extended) <= RecentClasses.LIMIT
    assert len(VisualASQL._extended) <= RecentClasses.LIMIT
    gc.collect()
    assert watched() is None
    assert watched_plugin() is None


def test_a_plugin_set_in_use_keeps_its_class() -> None:
    kept = _plugin(1000)
    built = ASQL.with_plugins([kept])
    for n in range(1001, 1001 + RecentClasses.LIMIT - 1):
        ASQL.with_plugins([_plugin(n)])
        assert ASQL.with_plugins([kept]) is built


def test_a_forgotten_plugin_set_is_built_again_and_works() -> None:
    plugin = _plugin(2000)
    ASQL.with_plugins([plugin])
    for n in range(2001, 2001 + RecentClasses.LIMIT + 1):
        ASQL.with_plugins([_plugin(n)])
    (sql,) = asql.transpile("from t select times_2000(a) as b", plugins=[plugin])
    assert sql == "SELECT (a * 2000) AS b FROM t"


def test_many_threads_with_fresh_plugin_sets() -> None:
    """A server compiles on several threads, each request with a plugin set
    of its own: past the limit they forget each other's classes at once."""
    import sys
    import threading

    failures: list[Exception] = []
    start = threading.Barrier(8)

    def work(thread: int) -> None:
        try:
            start.wait()
            for n in range(60):
                number = 3000 + thread * 100 + n
                (sql,) = asql.transpile(
                    f"from t select times_{number}(a) as b", plugins=[_plugin(number)]
                )
                assert sql == f"SELECT (a * {number}) AS b FROM t"
        except Exception as error:  # noqa: BLE001 (reported by the test's own thread)
            failures.append(error)

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # switch threads between any two steps
    try:
        threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        sys.setswitchinterval(interval)
    assert not failures, failures[:3]
    assert len(ASQL._extended) <= RecentClasses.LIMIT
