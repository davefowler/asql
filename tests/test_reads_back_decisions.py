"""When a writer writes a statement from its text, and when it reads what it
wrote (`asql/dialect/reads_back.py`).

A statement read from ASQL and not changed since is handed back as the text
it was read from: no hook writes it, and nothing is read again. Any other
tree (read from SQL, changed after it was parsed, or written in a style that
is not the default) is written from its clauses, and read again only where
the hook of a plugin's step wrote a part of it.
"""

from __future__ import annotations

import json
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import ASQL, Plugin
from asql.dialect import reads_back
from asql.errors import ASQLCompilationError
from asql.json_schema import json_to_asql
from tests.test_step_hooks import _newest, _newest_with_a_hook, _sql_trees


@pytest.fixture
def read(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The texts read back, in order."""
    texts: list[str] = []
    original = reads_back._read

    def spy(text: str, *args: t.Any, **kwargs: t.Any) -> t.Any:
        texts.append(text)
        return original(text, *args, **kwargs)

    monkeypatch.setattr(reads_back, "_read", spy)
    return texts


def _every_ordering_is_newest() -> Plugin:
    """`newest <column>` whose hooks say an ascending key is its own too,
    and write it as the descending one."""
    plugin = Plugin("newest")

    @plugin.step(
        "newest",
        parse=lambda p: p.expect(p._parse_column(), "a column", after="newest"),
        writes=("order",),
        slot="order",
        recognise=lambda stage, order: True,
        print=lambda stage, order, w: f"newest {w.sql(order.expressions[0].this)}",
    )
    def newest(lowering: t.Any, query: exp.Query, key: exp.Expr) -> exp.Query:
        return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

    return plugin


def _a_print_hook_for_another_step() -> Plugin:
    """`positive`, found only by the parser's record, with a hook that
    writes a `limit`."""
    plugin = Plugin("positive")

    @plugin.step("positive", writes=("where",), print=lambda stage, where, w: "limit 3")
    def positive(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
        return query.where("amount > 0", copy=False)

    return plugin


class TestAStatementReadFromASQL:
    """Its text is written, whatever its steps say of themselves."""

    @pytest.mark.parametrize(
        "plugin",
        [_newest(), _every_ordering_is_newest(), _a_print_hook_for_another_step()],
        ids=["no hook", "a hook that claims too much", "a hook that is wrong"],
    )
    def test_is_its_text_and_nothing_is_read_again(
        self, plugin: Plugin, read: list[str]
    ) -> None:
        step = "positive" if plugin.name == "positive" else "newest b"
        query = f"from t where a > 1 {step} limit 3"
        assert asql.transpile(query, write="asql", plugins=[plugin]) == [query]
        assert read == []

    @pytest.mark.parametrize(
        "plugin",
        [_newest(), _a_print_hook_for_another_step()],
        ids=["no hook", "a hook that is wrong"],
    )
    def test_the_json_has_a_step_with_no_json_hook_as_its_text(
        self, plugin: Plugin, read: list[str]
    ) -> None:
        step = "positive" if plugin.name == "positive" else "newest b"
        query = f"from t {step} limit 3"
        (js,) = asql.transpile(query, write="visual_asql", plugins=[plugin])
        (pipeline,) = json.loads(js)
        first, second = pipeline["transforms"]
        assert (first["type"], first["asql"], second["type"]) == ("raw", step, "limit")
        assert read == []
        back = json_to_asql([pipeline], ASQL.with_plugins([plugin]).REGISTRY)
        assert asql.transpile(back, plugins=[plugin]) == asql.transpile(
            query, plugins=[plugin]
        )

    def test_the_lines_before_it_are_written_with_it(self) -> None:
        query = "set equality = double;\nfrom t where a == 1"
        assert asql.transpile(query, write="asql") == [query]


class TestATreeReadFromSQL:
    """It has no text: a plugin's hooks find and write their steps, and what
    they wrote is read again."""

    def test_plain_clauses_are_not_read_again(self, read: list[str]) -> None:
        dialect = ASQL.with_plugins([_newest_with_a_hook()])
        sql = "SELECT * FROM t WHERE a > 1 ORDER BY b"
        (text,) = sqlglot.transpile(sql, read="duckdb", write=dialect)
        assert "newest" not in text and read == []

    def test_a_hook_that_wrote_the_query_is_written(self, read: list[str]) -> None:
        dialect = ASQL.with_plugins([_newest_with_a_hook()])
        sql = "SELECT * FROM t WHERE a > 1 ORDER BY b DESC"
        (text,) = sqlglot.transpile(sql, read="duckdb", write=dialect)
        assert text == "from t\nwhere a > 1\nnewest b"
        assert read == [text]

    @pytest.mark.parametrize("write", [ASQL, asql.VisualASQL], ids=["asql", "visual"])
    def test_a_hook_that_wrote_another_query_is_refused(self, write: t.Any) -> None:
        dialect = write.with_plugins([_every_ordering_is_newest()])
        with pytest.raises(ASQLCompilationError) as raised:
            sqlglot.transpile(
                "SELECT * FROM t ORDER BY a", read="duckdb", write=dialect
            )
        assert raised.value.code == "ERR-STEP-PRINT-HOOK"
        assert "`newest`" in str(raised.value)
        assert "does not read as the query" in str(raised.value)


class TestATreeChangedAfterItWasRead:
    """The text is no longer the tree: it is written from its clauses."""

    def test_is_written_as_what_it_is_now(self) -> None:
        tree = ASQL().parse("from t where a = 1 limit 3")[0]
        assert tree is not None
        tree.where("x > 1", copy=False)
        text = tree.sql(dialect="asql")
        assert "x > 1" in text
        assert _sql_trees(asql.transpile(text)) == _sql_trees(
            ["SELECT * FROM t WHERE a = 1 AND x > 1 LIMIT 3"]
        )

    def test_a_copy_that_was_not_changed_is_still_its_text(self) -> None:
        query = "from t where a = 1 limit 3"
        tree = ASQL().parse(query)[0]
        assert tree is not None
        assert tree.copy().sql(dialect="asql") == query

    def test_a_step_with_no_hook_is_the_clauses_it_built(self, read: list[str]) -> None:
        dialect = ASQL.with_plugins([_newest()])
        tree = dialect().parse("from t newest b")[0]
        assert tree is not None
        tree.where("x > 1", copy=False)
        text = tree.sql(dialect=dialect)
        assert "newest" not in text and read == []
        assert _sql_trees(asql.transpile(text)) == _sql_trees(
            [tree.sql(dialect="duckdb")]
        )

    def test_a_step_its_hooks_find_is_written_and_read_again(
        self, read: list[str]
    ) -> None:
        dialect = ASQL.with_plugins([_newest_with_a_hook()])
        tree = dialect().parse("from t where a = 1 newest b")[0]
        assert tree is not None
        tree.where("x > 1", copy=False)
        text = tree.sql(dialect=dialect)
        assert text.endswith("newest b") and "x > 1" in text
        assert read == [text]

    def test_a_wrong_hook_is_refused(self) -> None:
        dialect = ASQL.with_plugins([_every_ordering_is_newest()])
        tree = dialect().parse("from t order by a")[0]
        assert tree is not None
        tree.where("x > 1", copy=False)
        with pytest.raises(ASQLCompilationError) as raised:
            tree.sql(dialect=dialect)
        assert raised.value.code == "ERR-STEP-PRINT-HOOK"


class TestAWriterWithAStyleOfItsOwn:
    """The text is in the default style: the tree is written again."""

    QUERY = "from t where a = 1 limit 3"

    @pytest.mark.parametrize(
        "write",
        [ASQL(equality="double"), "asql, equality=double"],
        ids=["instance", "name"],
    )
    def test_writes_the_query_in_that_style(self, write: t.Any) -> None:
        (text,) = asql.transpile(self.QUERY, write=write)
        assert "a == 1" in text
        assert asql.transpile(text, read="asql, equality=double") == asql.transpile(
            self.QUERY
        )

    def test_the_default_style_given_by_name_is_the_text(self) -> None:
        assert asql.transpile(self.QUERY, write=ASQL(equality="single")) == [self.QUERY]

    def test_a_step_with_no_hook_is_the_clauses_it_built(self) -> None:
        query = "from t where a = 1 newest b"
        (text,) = asql.transpile(
            query, write="asql, equality=double", plugins=[_newest()]
        )
        assert "a == 1" in text and "newest" not in text
        assert asql.transpile(text, read="asql, equality=double") == asql.transpile(
            query, plugins=[_newest()]
        )
