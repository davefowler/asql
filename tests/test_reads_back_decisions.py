"""Every row of the table in `asql/dialect/reads_back.py`, by name.

S is the text with the spellings, Q the same stages as plain clauses, B
every plugin step as the clauses it built. A test names its row, says
which texts were read to decide it, and what came of it.
"""

from __future__ import annotations

import itertools
import json
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import ASQL, Plugin
from asql.dialect import reads_back
from asql.errors import ASQLCompilationError, ASQLError
from asql.json_schema import json_to_asql
from tests.test_step_hooks import (
    _dedupe_on,
    _in_place,
    _newest_with_a_hook,
    _sql_trees,
)

# A star's exclusion over a join names no table: the plain clauses say it
# as SQL does, and ASQL refuses that when it reads it.
NO_TABLE = (
    "WITH x AS (SELECT a, c FROM t) SELECT * EXCLUDE (a) FROM x JOIN u ON u.id = x.c"
)
# What the plain writer writes that reads as another query (issue 47).
NOT_FAITHFUL = "SELECT * FROM t WHERE b = NULL"


@pytest.fixture
def read(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The texts read back, in order, each once."""
    texts: list[str] = []
    original = reads_back._Reading._read

    def spy(self: t.Any, text: str) -> t.Any:
        texts.append(text)
        return original(self, text)

    monkeypatch.setattr(reads_back._Reading, "_read", spy)
    return texts


def _asql(sql: str, *plugins: Plugin) -> str:
    dialect = ASQL.with_plugins(list(plugins)) if plugins else "asql"
    (text,) = sqlglot.transpile(sql, read="duckdb", write=dialect)
    return text


def _write(sql: str, plugins: list[Plugin], read: str) -> str:
    if read == "asql":
        (text,) = asql.transpile(sql, write="asql", plugins=plugins)
        return text
    return _asql(sql, *plugins)


def _refused(sql: str, *plugins: Plugin, read: str = "duckdb") -> ASQLCompilationError:
    with pytest.raises(ASQLCompilationError) as raised:
        _write(sql, list(plugins), read)
    return raised.value


def _eqnull() -> Plugin:
    """`eqnull b`: WHERE b = NULL, which the plain writer writes as a
    text that reads as a null test."""
    plugin = Plugin("eqnull")

    def found(stage: t.Any, where: exp.Where) -> bool:
        condition = where.this
        return isinstance(condition, exp.EQ) and isinstance(
            condition.expression, exp.Null
        )

    @plugin.step(
        "eqnull",
        reads_output=False,
        slot="where",
        recognise=found,
        print=lambda stage, where, w: f"eqnull {w.sql(where.this.this)}",
    )
    def eqnull(p: t.Any, query: exp.Query) -> exp.Query:
        key = p.expect(p._parse_column(), "a column", after="eqnull")
        condition = exp.EQ(this=key, expression=exp.Null())
        return t.cast(exp.Select, query).where(condition, copy=False)

    return plugin


class TestTheSpellingsOfTheLanguage:
    def test_row_1_plain_clauses_are_not_read_again(self, read: list[str]) -> None:
        assert _asql(NOT_FAITHFUL) == "from t\nwhere b = NULL"
        assert read == []

    def test_row_2_a_spelling_that_is_the_tree_is_written(
        self, read: list[str]
    ) -> None:
        assert _asql("SELECT * EXCLUDE (a) FROM t") == "from t\nexcept a"
        assert read == ["from t\nexcept a"]

    def test_row_3_a_spelling_the_same_as_the_clauses_is_written(
        self, read: list[str]
    ) -> None:
        # Neither is the tree: `b = NULL` reads as a null test in both.
        sql = f"WITH x AS ({NOT_FAITHFUL}) SELECT * EXCLUDE (a) FROM x"
        spelled = "from t\nwhere b = NULL stash as x\n\nfrom x\nexcept a"
        clauses = "from t\nwhere b = NULL stash as x\n\nfrom x\nselect * EXCEPT (a)"
        assert _asql(sql) == spelled
        assert read == [spelled, clauses]

    def test_row_4_a_spelling_that_is_another_query_is_its_clauses(
        self, read: list[str]
    ) -> None:
        # `except a` after a GROUP BY excludes from the grouped columns.
        sql = "SELECT * EXCLUDE (a) FROM t GROUP BY b, c"
        clauses = "from t\ngroup by b, c\nselect * EXCEPT (a)"
        assert _asql(sql) == clauses
        assert read == ["from t\ngroup by b, c\nexcept a", clauses]
        assert _sql_trees(asql.transpile(clauses)) == _sql_trees([sql])

    def test_row_4_a_spelling_that_does_not_parse_is_its_clauses(self) -> None:
        sql = "SELECT * EXCLUDE (a), a AS z FROM t GROUP BY a, b"
        assert _asql(sql) == "from t\ngroup by a, b\nselect * EXCEPT (a), a AS z"

    def test_row_4_each_stage_gets_its_spelling_back_where_it_is_the_same(
        self,
    ) -> None:
        sql = (
            "WITH x AS (SELECT * EXCLUDE (a) FROM t), "
            "y AS (SELECT * EXCLUDE (a) FROM x GROUP BY b) SELECT * FROM y"
        )
        assert _asql(sql) == (
            "from t\nexcept a stash as x\n\n"
            "from x\ngroup by b\nselect * EXCEPT (a) stash as y\n\nfrom y"
        )

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    def test_row_5_clauses_that_do_not_read_are_written_and_fail_when_read(
        self, write: str
    ) -> None:
        # No text of the writer says this query: what is handed over is
        # the plain clauses, which say so when they are read.
        (written,) = sqlglot.transpile(NO_TABLE, read="duckdb", write=write)
        text = json_to_asql(json.loads(written)) if write != "asql" else written
        assert "select * EXCL" in text.replace("EXCEPT", "EXCLUDE")
        assert "except a" not in text
        with pytest.raises(ASQLError) as raised:
            asql.transpile(text)
        assert raised.value.code == "ERR-STAR-COLUMN-NEEDS-TABLE"

    def test_row_5_and_a_stage_keeps_no_spelling_then(self) -> None:
        sql = NO_TABLE.replace("SELECT a, c FROM t", "SELECT * EXCLUDE (b) FROM t")
        text = _asql(sql)
        assert "except" not in text
        assert text.count("select * EXCEPT") == 2


class TestAPluginsSteps:
    def test_row_6_a_text_that_is_the_tree_is_written(self, read: list[str]) -> None:
        sql = "SELECT * FROM t ORDER BY a DESC"
        assert _asql(sql, _newest_with_a_hook()) == "from t\nnewest a"
        assert read == ["from t\nnewest a"]

    def test_row_6_the_clauses_of_the_language_beside_a_step_that_are_the_tree(
        self,
    ) -> None:
        # Row 4 wrote the `except` as its clause; with it the text is the
        # tree, and the plugin's step stays.
        sql = "SELECT * EXCLUDE (a) FROM t GROUP BY b, c ORDER BY b DESC"
        assert _asql(sql, _newest_with_a_hook()) == (
            "from t\ngroup by b, c\nselect * EXCEPT (a)\nnewest b"
        )

    def test_row_6_the_clauses_of_the_language_make_the_text_the_tree(
        self, read: list[str]
    ) -> None:
        # `except a` after the `group by` is another query; as its clause
        # the text is the tree. The step's own clauses are not: `b = NULL`
        # as plain clauses reads as a null test. The step's text is kept.
        sql = "SELECT * EXCLUDE (a) FROM t WHERE b = NULL GROUP BY b, c"
        written = "from t\neqnull b\ngroup by b, c\nselect * EXCEPT (a)"
        assert _asql(sql, _eqnull()) == written
        assert read == ["from t\neqnull b\ngroup by b, c\nexcept a", written]

    def test_row_7_a_step_with_no_hook_that_is_not_in_the_text(self) -> None:
        # `flip` changed what `newest` wrote, and left no record.
        refused = _refused("from t newest x flip", _in_place(), read="asql")
        assert refused.code == "ERR-STEP-NOT-WRITTEN"
        assert "`flip`" in str(refused)

    def test_row_8_plain_clauses_that_do_not_read(self) -> None:
        refused = _refused(f"{NO_TABLE} ORDER BY a DESC", _newest_with_a_hook())
        assert refused.code == "ERR-STEP-NOT-VERIFIED"
        assert "`newest`" in str(refused)
        assert "does not parse" in str(refused)

    def test_row_9_a_step_the_same_as_the_clauses_it_built(
        self, read: list[str]
    ) -> None:
        # Not the tree, for `b = NULL`; the step's text changes nothing.
        sql = f"{NOT_FAITHFUL} ORDER BY a DESC"
        spelled = "from t\nwhere b = NULL\nnewest a"
        assert _asql(sql, _newest_with_a_hook()) == spelled
        assert read == [spelled, "from t\nwhere b = NULL\norder by -a"]

    def test_row_10_a_step_with_a_hook_that_ran_and_is_not_in_the_text(
        self,
    ) -> None:
        # The hook leaves the ORDER BY to its clause, and the clauses do
        # not say the window the step named.
        plugin = Plugin("w")

        @plugin.step(
            "winw",
            reads_output=False,
            slot="order",
            recognise=lambda stage, order: False,
            print=lambda stage, order, w: "winw",
        )
        def winw(p: t.Any, query: exp.Query) -> exp.Query:
            select = t.cast(exp.Select, query).order_by("a", copy=False)
            return select.window("w AS (PARTITION BY a)", copy=False)

        refused = _refused("from t winw", plugin, read="asql")
        assert refused.code == "ERR-STEP-NOT-VERIFIED"
        assert "`winw`" in str(refused)

    def test_row_11_clauses_that_are_another_query_than_the_tree(self) -> None:
        # DISTINCT ON as plain clauses is `per ... first by`, which
        # compiles to another SQL, and `b = NULL` keeps the step's text
        # from being the tree: neither text can be held to the other.
        sql = "SELECT DISTINCT ON (a) * FROM t WHERE b = NULL"
        refused = _refused(sql, _dedupe_on())
        assert refused.code == "ERR-STEP-NOT-VERIFIED"
        assert "ERR-STEP-PRINT-HOOK" not in str(refused)

    def test_row_12_a_hook_that_wrote_another_query(self) -> None:
        plugin = Plugin("newest")

        @plugin.step(
            "newest",
            reads_output=False,
            slot="order",
            recognise=lambda stage, order: True,  # an ascending key too
            print=lambda stage, order, w: f"newest {w.sql(order.expressions[0].this)}",
        )
        def newest(p: t.Any, query: exp.Query) -> exp.Query:
            key = p.expect(p._parse_column(), "a column", after="newest")
            return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

        refused = _refused("SELECT * FROM t ORDER BY a", plugin)
        assert refused.code == "ERR-STEP-PRINT-HOOK"
        assert "`newest`" in str(refused)

    def test_row_12_a_step_with_no_hook_whose_text_is_another_query(self) -> None:
        # `nth` is written as the text it was parsed from, but what it
        # builds is not all in its text: read again, it orders by another
        # column. Its clauses are the query; its text is not.
        plugin = Plugin("nth")
        columns = iter(["a", "b", "c", "d"])

        @plugin.step("nth", reads_output=False)
        def nth(p: t.Any, query: exp.Query) -> exp.Query:
            return query.order_by(next(columns), copy=False)

        refused = _refused("from t nth", plugin, read="asql")
        assert refused.code == "ERR-STEP-NOT-WRITTEN"
        assert "`nth`" in str(refused)


class TestNoTextAtAll:
    def test_row_13_the_writers_own_error_leaves(self) -> None:
        # A step with no hook builds a `* REPLACE`, and what it builds is
        # not all in its text (it counts the times it was read), so B is
        # written: the JSON has no text for that star.
        plugin = Plugin("bump")
        counted = itertools.count(1)

        @plugin.step("bump", reads_output=False)
        def bump(p: t.Any, query: exp.Query) -> exp.Query:
            star = exp.Star(replace=[exp.alias_(exp.column("a") + next(counted), "a")])
            query.set("expressions", [star])
            return query

        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile("from t bump", write="visual_asql", plugins=[plugin])
        assert raised.value.code == "ERR-STAR-MODIFIER"
        # Where the writer has the text, the step is the reason (row 12).
        refused = _refused("from t bump", plugin, read="asql")
        assert refused.code == "ERR-STEP-NOT-WRITTEN"


def test_the_fix_of_not_verified_says_what_to_write() -> None:
    refused = _refused("SELECT DISTINCT ON (a) * FROM t WHERE b = NULL", _dedupe_on())
    assert "without the step" in str(refused)
    assert "SQL" in str(refused)
