"""The settings ASQL ships with.

Each is declared once here. The dialect's keyword arguments, `SET` validation
and the defaults all come from these declarations.
"""

from asql.core import Plugin

plugin = Plugin("asql.settings")

# -- compile settings: change the SQL that is generated ----------------------

# The SQL dialect ASQL extends for *parsing* (what SQL syntax is accepted
# inside a query). The output dialect is `transpile(write=...)`.
plugin.setting("extend_dialect", inline=False)
plugin.setting("schema", inline=False)
plugin.setting("auto_spine", True, inline=False)
plugin.setting("week_start", "monday", choices=("monday", "sunday"))
# What `7 days ago` counts from: CURRENT_TIMESTAMP or CURRENT_DATE.
plugin.setting("relative_date_type", "timestamp", choices=("timestamp", "date"))
plugin.setting("alias_template")
plugin.setting("alias_prefixes", {})
plugin.setting("alias_templates", {})
# Join on the `<table>_id` convention when there is no schema.
plugin.setting("infer_join_keys", False)
plugin.setting("fanout_protection", True)
plugin.setting("include_transpilation_comments", True)
plugin.setting("passthrough_comments", True)

# -- style settings: change how SQL is printed back as ASQL ------------------

plugin.setting("equality", "single", choices=("single", "double"), group="style")
plugin.setting("count", "hash", choices=("hash", "function"), group="style")
plugin.setting("coalesce", "operator", choices=("operator", "function"), group="style")
plugin.setting("descending", "prefix", choices=("prefix", "suffix"), group="style")
plugin.setting(
    "cast", "double_colon", choices=("double_colon", "function"), group="style"
)
plugin.setting("quotes", "double", choices=("double", "single"), group="style")
plugin.setting(
    "function_shorthand",
    "underscore",
    choices=("underscore", "space", "parens"),
    group="style",
)
plugin.setting("squash_empty_ctes", True, group="style")
plugin.setting("keep_final_empty_cte", False, group="style")
plugin.setting("ignore_aliases", False, group="style")
