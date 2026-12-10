"""A listed column is spelled by references to that column, not by a
column of the same name somewhere else in the statement.

`ev` has `CreatedAt` and `date`; `other` has `createdat` and `Date`. Where
the query names a column of `other` (in a subquery, an earlier stage, a
CTE, a joined table, the other side of a union), the columns listed for
`ev` are what they are when the query names `other.x` there instead: a
reference counts for a relation only when it resolves to it.

The second property is the one of `tests/test_row_number_helper_names.py`,
by relation: a reference that does resolve to `ev` is the identifier the
list has.
"""

from __future__ import annotations

import collections
import itertools
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLDialectError, ASQLError

SCHEMA: dict[str, t.Any] = {
    "tables": {
        "ev": {"columns": ["id", "user_id", "CreatedAt", "date"]},
        "other": {"columns": ["id", "createdat", "Date", "x"]},
    }
}
TARGETS = ["oracle", "snowflake", "postgres", "mysql", "sqlite", "duckdb", "tsql"]
# A column of `other`, as the query writes it. `x` is the reference: no
# column of `ev` has that name.
OTHERS = ["x", "createdat", "`createdat`", "`CreatedAt`", "Date", "`Date`", "`date`"]
# Where the query names it; `{o}` is the column of `other`.
PLACES = {
    "in (...)": "from ev where id in (from other where {o} is not null select x) "
    "per user_id first by -id",
    "exists (...)": "from ev where exists (from other where {o} is not null) "
    "per user_id first by -id",
    "a correlated exists": "from ev where exists "
    "(from other where other.{o} = ev.id) per user_id first by -id",
    "a scalar subquery": "from ev where id = (from other select max({o}) as m) "
    "per user_id first by -id",
    "an earlier stage": "from other where {o} is not null select x stash as o\n"
    "from ev where id in (from o) per user_id first by -id",
    "an earlier stage, not read": "from other where {o} is not null stash as o\n"
    "from ev per user_id first by -id",
    "a cte": "with o as (from other where {o} is not null select x)\n"
    "from ev where id in (from o) per user_id first by -id",
    "a joined table, qualified": "from ev & other on ev.id = other.id "
    "where other.{o} is not null select ev.* per ev.user_id first by -ev.id",
    "the other side of a union": "from ev per user_id first by -id "
    "union all from other where {o} is not null select id, x, x as a, x as b",
    "a later stage over another table": "from ev per user_id first by -id stash as e\n"
    "from other where {o} is not null and id in (from e select id)",
    "in (...), over a subquery with no name": "from (from ev) where id in "
    "(from other where {o} is not null select x) per user_id first by -id",
    "in (...), over a stage": "from ev stash as e\n"
    "from e where id in (from other where {o} is not null select x) "
    "per user_id first by -id",
    "distinct on, in (...)": "from ev where id in "
    "(from other where {o} is not null select x) order by -id distinct on (user_id)",
}


class Case(t.NamedTuple):
    target: str
    place: str
    other: str

    def asql(self, other: str | None = None) -> str:
        return PLACES[self.place].format(o=other or self.other)


CASES = [Case(*each) for each in itertools.product(TARGETS, PLACES, OTHERS[1:])]


SHARED = ("createdat", "date")


def _spellings(sql: str, target: str) -> collections.Counter[tuple[str, bool]]:
    """Every identifier of the SQL that names `createdat` or `date` in some
    case, as (text, quoted), with how often."""
    return collections.Counter(
        (each.name, bool(each.args.get("quoted")))
        for each in sqlglot.parse_one(sql, read=target).find_all(exp.Identifier)
        if each.name.lower() in SHARED
    )


CASE = "ERR-TARGET-STAR-COLUMN-CASE"


def _is_the_case_refusal(sql: str, target: str, written: str) -> bool:
    """Whether `sql` is the refusal of a quoted name outside the listed
    SELECT that differs from a listed column by case alone, where it is
    one: on a target that raises unquoted names (Oracle, where the list has
    `"CreatedAt"` and `"DATE"`), for such a name."""
    if sql != f"refused: {CASE}":
        return False
    name = written.strip("`")
    assert target == "oracle", (target, sql)
    assert written.startswith("`"), written
    assert name.lower() in SHARED and name not in ("CreatedAt", "DATE"), written
    return True


def _compiled(case: Case, other: str | None = None) -> str | None:
    try:
        (sql,) = asql.transpile(case.asql(other), write=case.target, schema=SCHEMA)
    except ASQLError as error:
        return f"refused: {error.code}"
    return sql


def test_the_set_is_large_enough() -> None:
    assert len(CASES) > 400


@pytest.mark.parametrize("case", CASES, ids=lambda case: " | ".join(case))
def test_a_column_of_another_relation_does_not_spell_this_one_s(case: Case) -> None:
    sql, reference = _compiled(case), _compiled(case, "x")
    assert sql is not None and reference is not None
    if reference.startswith("refused"):
        assert sql == reference
        return
    if _is_the_case_refusal(sql, case.target, case.other):
        return
    assert not sql.startswith("refused"), sql
    # The SQL differs from the reference by the reference to `other`'s
    # column alone, spelled as the query spelled it: everything written
    # for `ev` is as it is when `other.x` stands there.
    written, plain = _spellings(sql, case.target), _spellings(reference, case.target)
    added = written - plain
    name = case.other.strip("`")
    assert not plain - written, sql
    assert set(added) <= {(name, case.other.startswith("`"))}, sql
    assert sum(added.values()) >= 1, sql


@pytest.mark.parametrize("target", ["oracle", "postgres", "mysql", "sqlite"])
@pytest.mark.parametrize("place", PLACES)
def test_the_columns_of_ev_are_listed_as_the_schema_spells_them(
    target: str, place: str
) -> None:
    """Or the property above would compare two `*`. No reference of these
    queries names `CreatedAt` or `date` of `ev`."""
    sql = _compiled(Case(target, place, "x"))
    assert sql is not None and not sql.startswith("refused"), sql
    date = ("DATE" if target == "oracle" else "date", True)
    assert set(_spellings(sql, target)) <= {("CreatedAt", True), date}, sql


def test_most_places_list_the_columns() -> None:
    listed = [
        place
        for place in PLACES
        if _spellings(_compiled(Case("sqlite", place, "x")) or "", "sqlite")
    ]
    assert len(listed) >= len(PLACES) - 1, listed


REFERENCES = {
    "qualified": ("from ev per ev.{c} first by -ev.id", True),
    "qualified, in a join": (
        "from ev & other on ev.id = other.id where ev.{c} is not null "
        "select ev.* per ev.user_id first by -ev.id",
        True,
    ),
    "bare, the only source": ("from ev per {c} first by -id", True),
    "bare, in a join, a column only ev has": (
        "from ev & other on ev.id = other.id where {c} is not null "
        "select ev.* per ev.user_id first by -ev.id",
        True,
    ),
    "in a correlated subquery": (
        "from ev where exists (from other where other.x = ev.{c}) "
        "per user_id first by -id",
        True,
    ),
}


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("place", REFERENCES)
@pytest.mark.parametrize("written", ["`user_id`", "`USER_ID`", "User_Id"])
def test_a_reference_that_resolves_to_the_relation_is_its_spelling(
    target: str, place: str, written: str
) -> None:
    """`user_id` is a column of `ev` alone."""
    query, _ = REFERENCES[place]
    try:
        (sql,) = asql.transpile(query.format(c=written), write=target, schema=SCHEMA)
    except ASQLError:
        assert target == "tsql"
        return
    spellings = {
        (column.this.name, bool(column.this.args.get("quoted")))
        for column in sqlglot.parse_one(sql, read=target).find_all(exp.Column)
        if isinstance(column.this, exp.Identifier)
        and column.this.name.lower() == "user_id"
    }
    name = written.strip("`")
    # The query's other references to `user_id` are bare and lower case:
    # with a quoted or capitalised one, the query itself says two things,
    # and the list follows the first reference in the scope it lists.
    assert (name, written.startswith("`")) in spellings, sql
    assert len(spellings) <= 2, sql


# A step that reads the listed SELECT and gives a projection of its own the
# name of one of `ev`'s columns: the alias is the reader's, and says nothing
# of how the database spells `ev`'s column.
HELPERS = {
    "per": "from ev per user_id first by -id",
    "deduplicate": "from ev deduplicate by user_id order by -id",
    "sample n per": "from ev sample 2 per user_id",
    "distinct on": "from ev order by -id distinct on (user_id)",
}
READERS = {
    "the next step, order by": "{h} select *, id * 2 as {a} order by {a}",
    "the next step, where after": "{h} select *, id * 2 as {a} where {a} > 1",
    "a later stage": "{h} where id > 0 select *, id * 2 as {a} order by {a}",
    "a named stash": "{h} stash as e\nfrom e select *, id * 2 as {a} order by {a}",
    "a named stash, twice removed": "{h} stash as e\nfrom e stash as f\n"
    "from f select *, id * 2 as {a} order by {a}",
    "no alias, the column itself": "{h} where id > 0 order by {a}",
}
ALIASES = [
    "z",
    "createdat",
    "`createdat`",
    "`CreatedAt`",
    "CREATEDAT",
    "Date",
    "`date`",
]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("helper", HELPERS)
@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("alias", ALIASES[1:])
def test_a_reader_s_name_does_not_spell_a_listed_column(
    target: str, helper: str, reader: str, alias: str
) -> None:
    """Neither its own alias nor its reference to the stage's column: the
    list is the schema's spelling, as the `*` it replaces was the
    database's."""

    def compiled(name: str) -> str:
        query = READERS[reader].format(h=HELPERS[helper], a=name)
        try:
            (sql,) = asql.transpile(query, write=target, schema=SCHEMA)
        except ASQLError as error:
            return f"refused: {error.code}"
        return sql

    sql, reference = compiled(alias), compiled("id" if "no alias" in reader else "z")
    if reference.startswith("refused"):
        assert sql == reference
        return
    if _is_the_case_refusal(sql, target, alias):
        return
    assert not sql.startswith("refused"), sql
    written, plain = _spellings(sql, target), _spellings(reference, target)
    assert not plain - written, sql
    assert set(written - plain) <= {(alias.strip("`"), alias.startswith("`"))}, sql
    if target == "oracle":
        # One identifier for a column across the statement, all scopes: a
        # quoted name is `ev`'s column exactly, or the query was refused.
        for text, quoted in written:
            assert not quoted or text in ("CreatedAt", "DATE"), sql


class TestTreesASQLDoesNotWriteItself:
    """The pass is given a tree; these are shapes the ASQL parser does not
    produce today, read as SQL, so that what the pass assumes of a tree is
    checked by it and not by what happens to reach it."""

    @staticmethod
    def _listed(sql: str, target: str = "postgres") -> str:
        from asql.schema import Schema
        from asql.stdlib.targets import row_number_helper

        tree = sqlglot.parse_one(sql, read="duckdb")
        schema = Schema.from_dict(SCHEMA)
        listed = row_number_helper.list_columns_beside_row_number(tree, target, schema)
        return listed.sql(dialect=target)

    def test_a_natural_join_returns_a_shared_column_once(self) -> None:
        with pytest.raises(ASQLDialectError) as refused:
            self._listed(
                "SELECT * FROM ev NATURAL JOIN other "
                "QUALIFY ROW_NUMBER() OVER (PARTITION BY ev.user_id ORDER BY x) = 1"
            )
        assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"

    def test_a_reader_that_renames_the_columns_names_other_columns(self) -> None:
        sql = self._listed(
            'SELECT *, "DATE" AS z FROM (SELECT * FROM ev QUALIFY ROW_NUMBER() OVER '
            '(PARTITION BY user_id ORDER BY id) = 1) AS e("DATE", b, c, d)'
        )
        assert 'ev."date"' in sql, sql

    def test_a_table_under_a_nearer_stage_of_the_same_name_is_no_reader(self) -> None:
        sql = self._listed(
            "WITH s AS (SELECT * FROM ev QUALIFY ROW_NUMBER() OVER "
            "(PARTITION BY user_id ORDER BY id) = 1) "
            "SELECT * FROM s WHERE id IN "
            '(WITH s AS (SELECT * FROM other) SELECT "DATE" FROM s)'
        )
        assert 'ev."date"' in sql, sql

    def test_a_stage_with_column_names_of_its_own_is_not_its_select_s(self) -> None:
        with pytest.raises(ASQLDialectError) as refused:
            self._listed(
                "WITH s (a, b, c, d) AS (SELECT * FROM ev) SELECT * FROM s "
                "QUALIFY ROW_NUMBER() OVER (PARTITION BY a ORDER BY b) = 1"
            )
        assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"

    def test_a_stage_is_read_by_the_tables_that_resolve_to_it(self) -> None:
        """A table of the stage's name under a nearer stage of that name
        reads the nearer one: the helper's stage is read by nothing, its
        `*` stays, and no schema is asked for."""
        from asql.stdlib.targets import row_number_helper

        sql = (
            "WITH s AS (SELECT * FROM ev QUALIFY ROW_NUMBER() OVER "
            "(PARTITION BY user_id ORDER BY id) = 1) "
            "SELECT * FROM (WITH s AS (SELECT * FROM other) SELECT * FROM s) AS q"
        )
        tree = sqlglot.parse_one(sql, read="duckdb")
        before = tree.sql()
        assert (
            row_number_helper.list_columns_beside_row_number(tree, "sqlite").sql()
            == before
        )

    def test_a_renamed_stage_inside_a_subquery_is_found_from_there(self) -> None:
        with pytest.raises(ASQLDialectError) as refused:
            self._listed(
                "SELECT * FROM (WITH s2 (a, b, c, d) AS (SELECT * FROM ev) "
                "SELECT * FROM s2) AS q "
                "QUALIFY ROW_NUMBER() OVER (PARTITION BY a ORDER BY b) = 1"
            )
        assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"

    @pytest.mark.parametrize(
        ("sql", "read"),
        [
            # A stage does not see one defined after it in the same WITH.
            (
                "WITH a AS (SELECT * FROM s), s AS (SELECT * FROM ev QUALIFY "
                "ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY id) = 1) "
                "SELECT * FROM a",
                False,
            ),
            # Nor itself: `s` inside `s` is the table of that name.
            (
                "WITH s AS (SELECT * FROM s QUALIFY "
                "ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY id) = 1) "
                "SELECT 1 AS one FROM s",
                False,
            ),
            # One defined before it, it does.
            (
                "WITH s AS (SELECT * FROM ev QUALIFY "
                "ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY id) = 1), "
                "a AS (SELECT * FROM s) SELECT * FROM a",
                True,
            ),
        ],
    )
    def test_a_stage_sees_the_stages_before_it(self, sql: str, read: bool) -> None:
        """Whether the helper's stage is read through `*` to the result:
        read, its `*` needs the schema; not read, it stays."""
        from asql.stdlib.targets import row_number_helper

        tree = sqlglot.parse_one(sql, read="duckdb")
        before = tree.sql()
        if read:
            with pytest.raises(ASQLDialectError):
                row_number_helper.list_columns_beside_row_number(tree, "sqlite")
        else:
            after = row_number_helper.list_columns_beside_row_number(tree, "sqlite")
            assert after.sql() == before
