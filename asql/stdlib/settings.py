"""The settings ASQL ships with.

Each is declared once here. The dialect's keyword arguments, `SET` validation,
the defaults and the playground's settings form (`/api/settings-schema`) all
come from these declarations.
"""

from asql.core import Plugin
from asql.core.macros import DEFAULT_EXPANSION_LIMIT, EXPANSION_LIMIT_SETTING

plugin = Plugin("asql.settings")

# `count_alias_prefix = 'num'` is one entry of `alias_prefixes`: the flat
# spelling of a per-function mapping, in `SET` and in the config file.
_PER_FUNCTION = {
    "_alias_prefix": "alias_prefixes",
    "_alias_template": "alias_templates",
}


def per_function_setting(key: str) -> tuple[str, str] | None:
    """`count_alias_prefix` → `("alias_prefixes", "count")`; None for a key
    that is not the flat spelling of a per-function setting."""
    for suffix, setting in _PER_FUNCTION.items():
        if key.endswith(suffix) and len(key) > len(suffix):
            return setting, key[: -len(suffix)]
    return None


# -- compile settings: change the SQL that is generated ----------------------

# The SQL dialect ASQL extends for *parsing* (what SQL syntax is accepted
# inside a query). The output dialect is `transpile(write=...)`.
plugin.setting(
    "extend_dialect",
    inline=False,
    annotation="str | None",
    description="The SQL dialect whose syntax is accepted inside ASQL queries",
)
plugin.setting(
    "schema",
    inline=False,
    annotation="asql.schema.Schema | None",
    description="Tables, columns and relationships, for join inference and column operators",
)
# Not settable inline: it is the host's guard against a query whose
# definitions multiply (asql.core.macros), and a query must not lift it.
plugin.setting(
    EXPANSION_LIMIT_SETTING,
    DEFAULT_EXPANSION_LIMIT,
    inline=False,
    description=(
        "Most syntax nodes the `def`s of one statement may expand to (0: no limit)"
    ),
)
plugin.setting(
    "auto_spine",
    True,
    inline=False,
    description="Fill gaps in grouped date series",
)
plugin.setting(
    "week_start",
    "monday",
    choices=("monday", "sunday"),
    description="Which day the week() function starts on",
)
# What `7 days ago` counts from: CURRENT_TIMESTAMP or CURRENT_DATE.
plugin.setting(
    "relative_date_type",
    "timestamp",
    choices=("timestamp", "date"),
    description="What type '7 days ago' compiles to",
)
plugin.setting(
    "alias_template",
    annotation="str | None",
    description="Template for the names of unaliased function calls, e.g. {prefix}_{col}",
)
plugin.setting(
    "alias_prefixes",
    {},
    annotation="dict[str, str]",
    description="Per-function prefixes for auto-aliases, e.g. count: num",
)
plugin.setting(
    "alias_templates",
    {},
    annotation="dict[str, str]",
    description="Per-function alias templates, overriding alias_template",
)
# Join on the `<table>_id` convention when there is no schema.
plugin.setting(
    "infer_join_keys",
    False,
    description="Infer join keys using {table}_id convention when no schema is available",
)
plugin.setting(
    "fanout_protection",
    True,
    description="Aggregate at each table's own grain when a one-to-many join would inflate sums and counts",
)
plugin.setting(
    "ignore_diagnostics",
    "",
    description="Warning codes not to report, separated by commas, e.g. WARN-FANOUT-COUNT-STAR",
)
plugin.setting(
    "include_transpilation_comments",
    True,
    description="Add explanatory comments about ASQL transformations (auto-spine, cohort, etc.)",
)
plugin.setting(
    "passthrough_comments",
    True,
    description="Preserve ASQL source comments in the generated SQL output",
)

# -- style settings: change how SQL is printed back as ASQL ------------------

plugin.setting(
    "equality",
    "single",
    choices=("single", "double"),
    group="style",
    description="Which equality operator to use",
)
plugin.setting(
    "count",
    "hash",
    choices=("hash", "function"),
    group="style",
    description="How to write count expressions",
)
plugin.setting(
    "coalesce",
    "operator",
    choices=("operator", "function"),
    group="style",
    description="How to write null coalescing",
)
plugin.setting(
    "descending",
    "prefix",
    choices=("prefix", "suffix"),
    group="style",
    description="How to write descending order",
)
plugin.setting(
    "cast",
    "double_colon",
    choices=("double_colon", "function"),
    group="style",
    description="How to write type casts",
)
plugin.setting(
    "quotes",
    "double",
    choices=("double", "single"),
    group="style",
    description="Which quote style to use for strings",
)
plugin.setting(
    "function_shorthand",
    "underscore",
    choices=("underscore", "space", "parens"),
    group="style",
    description="How to write function shorthands",
)
plugin.setting(
    "squash_empty_ctes",
    True,
    group="style",
    description="Remove CTEs that only pass a table through (from table stash as name)",
)
plugin.setting(
    "keep_final_empty_cte",
    False,
    group="style",
    description="Keep a final pass-through CTE even when squashing the others",
)
plugin.setting(
    "ignore_aliases",
    False,
    group="style",
    description="Strip column aliases from output (lets ASQL's auto-naming generate clean output)",
)
