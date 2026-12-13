"""Pipeline steps: `recurse`, the `# name` count, and a step that cannot be
written back."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql import Plugin
from asql.schema import Column, Relationship, Schema, Table


def _a_step_without_a_print_hook() -> Plugin:
    """`paid` filters, and does not say how it is written back."""
    plugin = Plugin("paid")

    @plugin.step("paid", reads_output=False)
    def paid(p: t.Any, query: exp.Query) -> exp.Query:
        return query.where("paid", copy=False)

    return plugin


def _a_print_hook_that_writes_another_step() -> Plugin:
    """`positive` filters, and its hook writes a filter it did not build."""
    plugin = Plugin("positive")

    @plugin.step("positive", print=lambda stage, where, w: "where amount > 1")
    def positive(p: t.Any, query: exp.Query) -> exp.Query:
        return query.where("amount > 0", copy=False)

    return plugin


def _a_step_with_no_plain_clause() -> Plugin:
    """`dedupe_on <column>` is DISTINCT ON, and writes itself. The plain
    clauses for it are a `per ... first by`, which is other SQL."""
    plugin = Plugin("dedupe")

    def written(stage: t.Any, distinct: exp.Distinct, w: t.Any) -> str:
        return "dedupe_on " + ", ".join(w.sql(e) for e in distinct.args["on"])

    @plugin.step(
        "dedupe_on",
        reads_output=False,
        slot="distinct",
        recognise=lambda stage, distinct: distinct.args.get("on") is not None,
        print=written,
    )
    def dedupe_on(p: t.Any, query: exp.Query) -> exp.Query:
        key = p.expect(p._parse_column(), "a column", after="dedupe_on")
        return t.cast(exp.Select, query).distinct(key, copy=False)

    return plugin


def _tables(tables: dict[str, tuple[str, ...]]) -> Schema:
    schema = Schema()
    for name, columns in tables.items():
        schema.add_table(Table(name=name, columns={c: Column(name=c) for c in columns}))
    return schema


def _two_user_keys() -> Schema:
    """orders references users twice: as buyer and as seller."""
    schema = _tables(
        {"orders": ("id", "buyer_id", "seller_id"), "users": ("id", "name")}
    )
    for column in ("buyer_id", "seller_id"):
        schema.add_relationship(
            Relationship(
                from_table="orders",
                from_column=column,
                to_table="users",
                to_column="id",
                source="explicit",
            )
        )
    return schema


CASES: dict[str, dict[str, object]] = {
    "ERR-RENAME-NAME-TAKEN": {"sql": "from users rename id as a, name as a"},
    # `paid` adds to the WHERE `where` wrote: its text alone would not say
    # the same. (After an `order by` a step with no `writes` has a stage of
    # its own, and its text is all it did.)
    "ERR-STEP-NOT-WRITTEN": {
        "sql": "from orders where region = 'x' paid",
        "plugins": [_a_step_without_a_print_hook()],
        "write": "asql",
    },
    "ERR-STEP-PRINT-HOOK": {
        "sql": "from orders positive",
        "plugins": [_a_print_hook_that_writes_another_step()],
        "write": "asql",
    },
    # `(discount ?? 0) / amount` is written without its parentheses (older
    # than the check), so the text is not the query, and neither are the
    # plain clauses the step's text could be held to.
    "ERR-STEP-NOT-VERIFIED": {
        "sql": (
            "from orders select (discount ?? 0) / amount as rate, region "
            "dedupe_on region"
        ),
        "plugins": [_a_step_with_no_plain_clause()],
        "write": "asql",
    },
    "ERR-ORDER-BEFORE-SELECT-NAMES-OUTPUT": {
        "sql": "from orders order by -total select id, amount * 2 as total",
        "schema": _tables({"orders": ("id", "amount")}),
    },
    "ERR-ORDER-KEY-NEEDS-TABLE": {
        "sql": (
            "from orders & users on orders.buyer_id = users.id "
            "order by name select orders.id, orders.id * 2 as name"
        ),
    },
    "WARN-ORDER-READS-INPUT-COLUMN": {
        "sql": "from orders order by created_at select id, amount as created_at",
    },
    "ERR-RECURSE-AFTER-STEP": {
        "sql": "from employees order by name recurse(manager_id)",
    },
    "ERR-RECURSE-NEEDS-TABLE": {
        "sql": "from (from employees) as e where id = 1 recurse(manager_id)",
    },
    "ERR-RECURSE-OVER-RECURSE": {
        "sql": "from employees recurse(manager_id) stash as e recurse(manager_id)",
    },
    "ERR-COUNT-ENTITY-UNKNOWN": {
        "sql": "from orders group by id (# typo)",
        "schema": _tables({"orders": ("id", "user_id")}),
    },
    "ERR-COUNT-ENTITY-AMBIGUOUS": {
        "sql": "from orders group by id (# users)",
        "schema": _two_user_keys(),
    },
    # products is a table of the schema that orders has no key for.
    "ERR-COUNT-ENTITY-NO-KEY": {
        "sql": "from orders group by id (# products)",
        "schema": _tables({"orders": ("id", "user_id"), "products": ("id", "name")}),
    },
}
