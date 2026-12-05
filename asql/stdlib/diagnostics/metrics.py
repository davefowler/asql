"""Queries over a semantic graph: metrics and relationship attributes."""

from asql.stdlib.diagnostics import plugin

METRIC_UNSAFE_JOIN = plugin.diagnostic(
    "ERR-METRIC-UNSAFE-JOIN",
    title="A metric is computed over a join that can add or repeat rows",
    message=(
        "Metrics {metrics} cannot be computed over the join to {joins}: ASQL "
        "can only prove a join safe when it follows a declared many-to-one "
        "relationship or fanout protection rewrites it, and the join adds no "
        "unmatched rows"
    ),
    fix="Aggregate the metric in its own step and join the result instead.",
    doc=(
        "A metric is an aggregate over its model's rows. A join that repeats "
        "those rows, or an outer join that adds rows with no match, changes "
        "what the aggregate sees, and the metric would no longer mean what the "
        "graph defines."
    ),
)

METRIC_IN_WHERE = plugin.diagnostic(
    "ERR-METRIC-IN-WHERE",
    title="A metric is used in a `where` before the grouping",
    message=(
        'Metric "{metric}" is an aggregate and cannot be used in a where '
        "before group by"
    ),
    fix="Filter after the group by block, where {metric} has a value.",
    doc=(
        "A `where` before `group by` filters rows one at a time, and a metric "
        "has a value only for a group of rows. A `where` written after the "
        "group by block filters the groups."
    ),
)

METRIC_JOIN_NEEDS_GROUP_BY = plugin.diagnostic(
    "ERR-METRIC-JOIN-NEEDS-GROUP-BY",
    title="A metric over a join without a `group by`",
    message=(
        "Metrics over a join need a group by with fanout protection on, so "
        "the join cannot multiply the metric's rows; the select of {metrics} "
        "has no group by"
    ),
    fix=(
        "Add a `group by` to the select of {metrics}, or aggregate the metric "
        "in its own step and join the result instead."
    ),
    doc=(
        "With a join in the query, ASQL has to show that the join does not "
        "repeat the rows a metric aggregates. It does that for a grouped "
        "select, where fanout protection can aggregate the many side first. "
        "A select without a `group by` is not rewritten, so nothing checks "
        "the join."
    ),
)

METRIC_JOIN_NEEDS_FANOUT_PROTECTION = plugin.diagnostic(
    "ERR-METRIC-JOIN-NEEDS-FANOUT-PROTECTION",
    title="A metric over a join with fanout protection off",
    message=(
        "Metrics over a join need a group by with fanout protection on, so "
        "the join cannot multiply the metric's rows; {metrics} is computed "
        "with `fanout_protection` off"
    ),
    fix=(
        "Leave `fanout_protection` on for the query that computes {metrics} "
        "(remove `SET fanout_protection = false`), or aggregate the metric in "
        "its own step and join the result instead."
    ),
    doc=(
        "Fanout protection is what proves that a join does not repeat the "
        "rows a metric aggregates: it aggregates the many side before the "
        "join. With `fanout_protection` off a plain aggregate keeps the "
        "joined-row result, which is the caller's choice; a metric has one "
        "meaning, defined in the graph, so ASQL does not compute it over rows "
        "it cannot show are unrepeated."
    ),
)

METRIC_WRONG_MODEL = plugin.diagnostic(
    "ERR-METRIC-WRONG-MODEL",
    title="A metric is queried from a model that does not define it",
    message=('Metric "{metric}" is defined on model "{metric_model}", not "{model}"'),
    fix="Query it from {metric_model}: `from {metric_model} ...`.",
    doc=(
        "A metric's expression aggregates columns of the model it is declared "
        "on. From another model those columns do not exist, and joining the "
        "models to reach them could repeat rows."
    ),
)

RELATIONSHIP_ALIAS_CLASH = plugin.diagnostic(
    "ERR-RELATIONSHIP-ALIAS-CLASH",
    title="A table alias has the name of a relationship",
    message=(
        '"{relationship}" is both a relationship on model "{model}" and a '
        "table alias in this query"
    ),
    fix="Rename the alias: give the table another name after `as`.",
    doc=(
        "`buyer.country` reads the `country` attribute through the `buyer` "
        "relationship of the graph. A table joined under the alias `buyer` "
        "makes the same text mean a column of that table, and ASQL does not "
        "guess which was meant."
    ),
)

RELATIONSHIP_PREDICATE_KEY = plugin.diagnostic(
    "ERR-RELATIONSHIP-PREDICATE-KEY",
    title="An attribute is read through a relationship keyed by a predicate",
    message=(
        'Relationship "{relationship}" on model "{model}" uses a predicate '
        "key; only equality-map keys can be traversed"
    ),
    fix=(
        "Declare the key as a mapping of the entity's key fields to columns of "
        '"{model}", or join the model that has the attribute explicitly.'
    ),
    doc=(
        "ASQL reads `relationship.attribute` by joining the model that owns "
        "the attribute on the relationship's key. It builds that join from a "
        "key given as field-to-column equalities; a key given as a SQL "
        "predicate cannot be turned into a join it can prove many-to-one."
    ),
)

ATTRIBUTE_AMBIGUOUS = plugin.diagnostic(
    "ERR-ATTRIBUTE-AMBIGUOUS",
    title="An attribute is declared on several models",
    message=(
        'Attribute "{attribute}" of entity "{entity}" is declared on several '
        "models ({owners})"
    ),
    fix="Keep it on one model in the graph.",
    doc=(
        "`buyer.country` is read from the one model whose grain is the "
        "relationship's entity and that declares the attribute. With two such "
        "models the values could differ, and ASQL does not pick one."
    ),
)

ATTRIBUTE_GRAIN_NOT_UNIQUE = plugin.diagnostic(
    "ERR-ATTRIBUTE-GRAIN-NOT-UNIQUE",
    title="An attribute lives on a model with a compound grain",
    message=(
        'Attribute "{attribute}" of entity "{entity}" is only declared on '
        'model "{owner}", whose grain ({grain}) does not make the join '
        "many-to-one"
    ),
    fix=(
        "Declare the attribute on a model whose grain is {entity} alone; "
        "point-in-time joins are not supported yet."
    ),
    doc=(
        "Reading an attribute joins the model that declares it. The join is "
        "safe when that model has one row per entity. A model with one row per "
        "entity and date, for example, would repeat the querying model's rows "
        "once per date."
    ),
)

ATTRIBUTE_NOT_FOUND = plugin.diagnostic(
    "ERR-ATTRIBUTE-NOT-FOUND",
    title="A relationship has no attribute of that name",
    message=(
        'Relationship "{relationship}" (entity "{entity}") has no attribute '
        '"{attribute}"; the attributes of {entity} are: {available}'
    ),
    fix=(
        "Use one of the attributes the graph declares for {entity} "
        "({available}), or declare {attribute} on the model whose grain is "
        "{entity}."
    ),
    doc=(
        "`relationship.name` in a query over a graph model is an attribute of "
        "the relationship's entity, declared on the model whose grain is that "
        "entity. The name is not among them: a typo, or a column of the model "
        "that the graph does not expose as an attribute."
    ),
)
