"""What is written on a star is in the SQL, or the query is refused.

`* EXCLUDE (a)`, `* REPLACE (a + 1 AS a)` and `* RENAME (a AS z)` change
which columns a query returns. Wherever ASQL reads one (the `select` step,
a SQL `SELECT`, the SQL a visual JSON pipeline carries, alone, after a CTE
or a `stash`, over a join, beside a `GROUP BY`), the compiled SQL has it,
or compiling raises an error with a code. It is never left out.
"""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError
from asql.json_schema import json_to_asql

# What is written on the star, and what the star of the SQL then holds:
# (the argument of the Star node, the names in it).
MODIFIERS: dict[str, tuple[str, str, set[str]]] = {
    "exclude": ("* EXCLUDE (a)", "except_", {"a"}),
    "except": ("* EXCEPT (a)", "except_", {"a"}),
    "replace": ("* REPLACE (a + 1 AS a)", "replace", {"a"}),
    "rename": ("* RENAME (a AS z)", "rename", {"z"}),
    "exclude and a column": ("* EXCLUDE (a), 1 AS k", "except_", {"a"}),
    "exclude and a column of that name": (
        "* EXCEPT (a, c), c + 1 AS c",
        "except_",
        {"a", "c"},
    ),
    "the star of a table": ("x.* EXCLUDE (a)", "except_", {"a"}),
}

SHAPES: dict[str, str] = {
    "a SQL select": "SELECT {} FROM x",
    "a SQL select over a join": "SELECT {} FROM x JOIN u ON u.id = x.c",
    "a SQL select with GROUP BY": "SELECT {} FROM x GROUP BY b",
    "a SQL select after a CTE": "WITH x AS (SELECT a, c FROM t) SELECT {} FROM x",
    "a SQL select after a CTE, over a join": (
        "WITH x AS (SELECT a, c FROM t) SELECT {} FROM x JOIN u ON u.id = x.c"
    ),
    "a SQL select after a stash": "from t stash as x\n\nSELECT {} FROM x",
    "a SQL select after a stash, over a join": (
        "from t stash as x\n\nSELECT {} FROM x JOIN u ON u.id = x.c"
    ),
    "a select step": "from x select {}",
    "a select step after a join": "from x & u on u.id = x.c select {}",
    "a select step after a group by": "from x group by b select {}",
    "a select step after a stash": "from t stash as x\n\nfrom x select {}",
}


def _names(entry: exp.Expr) -> str:
    return entry.alias_or_name


def _compiled(query: str) -> str | None:
    """The SQL of `query`; None where it is refused, with a code."""
    try:
        (sql,) = asql.transpile(query)
    except ASQLError as refused:
        if not refused.code:
            raise
        return None
    return sql


def _kept(sql: str, arg: str, names: set[str]) -> bool:
    """Whether a star of the outermost SELECT of `sql` holds `names`."""
    select = sqlglot.parse_one(sql, read="duckdb")
    assert isinstance(select, exp.Select)
    for projection in select.expressions:
        star = projection.this if isinstance(projection, exp.Column) else projection
        if isinstance(star, exp.Star):
            if {_names(entry) for entry in star.args.get(arg) or []} == names:
                return True
    return False


_JOINED = ("a SQL select over a join", "a SQL select after a CTE, over a join")
_AFTER_A_STASH = (
    "a SQL select after a stash",
    "a SQL select after a stash, over a join",
)
_SQL = (
    "a SQL select",
    "a SQL select over a join",
    "a SQL select with GROUP BY",
    "a SQL select after a CTE",
    "a SQL select after a CTE, over a join",
)

# The cells ASQL refuses, with the code it refuses them with; every other
# cell compiles with the modifier in the SQL. A cell that starts or stops
# being refused, or changes its code, fails.
REFUSED: dict[tuple[str, str], str] = {
    # Over a join an unqualified name has no table's star to go to.
    **{
        (modifier, shape): "ERR-STAR-COLUMN-NEEDS-TABLE"
        for modifier in MODIFIERS
        if modifier != "the star of a table"
        for shape in ("a select step after a join", *_JOINED)
    },
    # ASQL does not read a SQL SELECT after a `stash` that has more than
    # a bare `*` (issue 47).
    **{
        (modifier, shape): "ERR-SYNTAX"
        for modifier in MODIFIERS
        for shape in _AFTER_A_STASH
    },
    # ASQL reads `* EXCEPT (...)` in a SQL SELECT as a set operation, and
    # `* REPLACE (...)` / `* RENAME (...)` there as its own steps, which
    # take other words (issue 47); in a `select` step they compile.
    **{(modifier, shape): "ERR-SYNTAX" for modifier in ("except",) for shape in _SQL},
    **{("exclude and a column of that name", shape): "ERR-SYNTAX" for shape in _SQL},
    **{
        (modifier, shape): "ERR-MISSING-NAME"
        for modifier in ("replace", "rename")
        for shape in _SQL
    },
}


@pytest.mark.parametrize("shape", list(SHAPES))
@pytest.mark.parametrize("modifier", list(MODIFIERS))
def test_a_star_modifier_is_compiled_or_refused(modifier: str, shape: str) -> None:
    written, arg, names = MODIFIERS[modifier]
    query = SHAPES[shape].format(written)
    refused = REFUSED.get((modifier, shape))
    if refused is not None:
        with pytest.raises(ASQLError) as raised:
            asql.transpile(query)
        assert raised.value.code == refused
        return
    (sql,) = asql.transpile(query)
    assert _kept(sql, arg, names), sql


class TestAStarOverAJoin:
    """`*` over a join is one `table.*` per table: what is written on it
    goes to the star of the table it names, or is refused."""

    def test_an_exclusion_goes_to_its_table(self) -> None:
        assert asql.transpile("from x & u on u.id = x.c except x.a") == [
            "SELECT x.* EXCLUDE (a), u.* FROM x INNER JOIN u ON u.id = x.c"
        ]

    @pytest.mark.parametrize(
        "written",
        [
            "select * REPLACE (a + 1 AS a)",
            "select * RENAME (a AS z)",
            "replace a with a + 1",
            "rename a as z",
            "except a",
        ],
    )
    def test_a_column_with_no_table_is_refused(self, written: str) -> None:
        with pytest.raises(ASQLError) as raised:
            asql.transpile(f"from x & u on u.id = x.c {written}")
        assert raised.value.code == "ERR-STAR-COLUMN-NEEDS-TABLE"
        assert "`a`" in str(raised.value)
        # Where it was written.
        assert "At: line 1" in str(raised.value)

    @pytest.mark.parametrize(
        ("query", "sql"),
        [
            (
                "from t & u on t.id = u.id select * rename (t.a as z)",
                "SELECT t.* RENAME (a AS z), u.* FROM t INNER JOIN u ON t.id = u.id",
            ),
            (
                "from t as x & u on x.id = u.id select * rename (x.a as z)",
                "SELECT x.* RENAME (a AS z), u.* FROM t AS x INNER JOIN u ON x.id = u.id",
            ),
            (
                "from t & u on t.id = u.id select * rename (t.a as z, u.b as y)",
                "SELECT t.* RENAME (a AS z), u.* RENAME (b AS y) "
                "FROM t INNER JOIN u ON t.id = u.id",
            ),
            (
                "from t & u on t.id = u.id select * exclude (t.c) rename (t.a as z)",
                "SELECT t.* EXCLUDE (c) RENAME (a AS z), u.* "
                "FROM t INNER JOIN u ON t.id = u.id",
            ),
        ],
    )
    def test_a_rename_goes_to_its_table(self, query: str, sql: str) -> None:
        assert asql.transpile(query) == [sql]

    @pytest.mark.parametrize(
        "written",
        [
            "select * rename (a as z)",
            "select * rename (v.a as z)",
            "rename a as z",
            "select * replace (a + 1 as a)",
            "select * replace (x.a + 1 as a)",
            "replace a with a + 1",
            "except a",
        ],
    )
    def test_the_fix_can_be_followed(self, written: str) -> None:
        with pytest.raises(ASQLError) as raised:
            asql.transpile(f"from x & u on u.id = x.c {written}")
        assert raised.value.code == "ERR-STAR-COLUMN-NEEDS-TABLE"
        message = str(raised.value)
        # Each way the fix names compiles, with the table it asks for.
        for followed in (
            "except x.a",
            "rename x.a as z",
            "replace x.a with x.a + 1",
            "select * rename (x.a as z)",
            "select x.* replace (a + 1 as a), u.*",
        ):
            assert asql.transpile(f"from x & u on u.id = x.c {followed}")
        assert "`except <table>.a`" in message
        assert "`rename <table>.a as <name>`" in message
        assert "`replace <table>.a with <expression>`" in message
        assert "`<table>.* replace (<expression> as a)`" in message
        if "v.a" in written:
            assert "is qualified with `v`" in message
        if "replace (x.a" in written:
            assert "is the name a REPLACE gives" in message


class TestAStarWithAColumnOfAnExcludedName:
    def test_keeps_every_exclusion(self) -> None:
        # `c + 1 as c` beside the star replaces the column `c`, which is
        # excluded for it: the exclusions already written stay.
        (sql,) = asql.transpile("from t select * except (a, c), c + 1 as c")
        assert _kept(sql, "except_", {"a", "c"})

    @pytest.mark.parametrize(
        ("query", "target", "names"),
        [
            # An unquoted name is folded by every target: `A` is `a`.
            ("from t select * except (A, c), a + 1 as a", "duckdb", {"A", "c"}),
            ("from t select * except (a, c), A + 1 as A", "duckdb", {"a", "c"}),
            ("from t except A, a", "duckdb", {"A"}),
            ("from t select *, upper(A) as a", "duckdb", {"a"}),
            # A quoted one as the target reads it: DuckDB ignores case
            # quoted or not; Snowflake raises an unquoted name, so `a` is
            # `"A"` and not `"a"`.
            ("from t select * except (`A`, c), a + 1 as a", "duckdb", {"A", "c"}),
            ("from t select * except (`a`, c), A + 1 as A", "duckdb", {"a", "c"}),
            ("from t select * except (`A`, c), a + 1 as a", "snowflake", {"A", "c"}),
            (
                "from t select * except (`a`, c), A + 1 as A",
                "snowflake",
                {"a", "c", "A"},
            ),
        ],
    )
    def test_names_are_compared_as_the_target_folds_them(
        self, query: str, target: str, names: set[str]
    ) -> None:
        (sql,) = asql.transpile(query, write=target)
        assert _kept(sql, "except_", names), sql

    def test_adds_to_them(self) -> None:
        (sql,) = asql.transpile("from t select * except (a), c + 1 as c")
        assert _kept(sql, "except_", {"a", "c"})


class TestStepsBetweenAStashAndAFrom:
    """`stash as x` then `from ...` starts a pipeline that can read x. A
    step between the two belongs to neither: it is not left out."""

    @pytest.mark.parametrize(
        "between",
        ["select * EXCLUDE (a)", "select a", "select * REPLACE (a + 1 AS a)"],
    )
    def test_is_refused(self, between: str) -> None:
        with pytest.raises(ASQLError) as raised:
            asql.transpile(f"from t stash as x {between} from x")
        assert raised.value.code

    def test_a_from_right_after_the_stash_reads_it(self) -> None:
        assert asql.transpile("from t stash as x from x select * EXCLUDE (a)") == [
            "WITH x AS (SELECT * FROM t) SELECT * EXCLUDE (a) FROM x"
        ]


class TestTheSQLAVisualPipelineCarries:
    """A pipeline of the JSON that is SQL text (`raw`), after a named one:
    read with its star's exclusions, or refused."""

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT * EXCLUDE (a) FROM x",
            "SELECT * EXCLUDE (a) FROM x JOIN u ON u.id = x.c",
            "SELECT * EXCLUDE (a) FROM x GROUP BY a, b",
        ],
    )
    def test_keeps_the_exclusion_or_is_refused(self, sql: str) -> None:
        document = [
            {"name": "x", "from": {"table": "t"}, "transforms": []},
            {"name": None, "raw": sql},
        ]
        compiled = _compiled(json_to_asql(document))
        assert compiled is None or _kept(compiled, "except_", {"a"}), compiled
