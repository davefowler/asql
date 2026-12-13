"""Auto-aliasing for function calls without explicit aliases.

An unaliased call gets a name from a template (`alias_templates`,
`alias_template`) when one renders, else from its prefix and argument names
(`sum(amount)` → `sum_amount`). When that name is already taken in the same
SELECT, the argument's table joins the name (`sum(orders.amount)` →
`sum_orders_amount`).
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from jinja2 import Environment
from sqlglot import exp

from asql.core.hooks import is_declared_aggregate
from asql.core.provenance import origin_of
from asql.core.settings import CompileSettings
from asql.dialect.staging import has_aggregate
from asql.functions import ALIAS_FUNC_META, unit_function_arg

# Default prefixes for common functions
# These are built-in defaults that provide sensible auto-aliasing out of the box.
# Users can override these via CompileSettings.alias_prefixes in their config.
# Note: These are kept here (not in config.py) because they are implementation
# details of auto-aliasing, not user-facing configuration options.
DEFAULT_PREFIXES: dict[str, str] = {
    "count": "num",
    "row_number": "row_num",
    "running_count": "running_num",
    "distinct_count": "uniq",
}


def _get_column_name_from_expr(expr: exp.Expr, qualified: bool = False) -> str | None:
    """Extract column name from an expression.

    Returns the column name if the expression is a simple column reference,
    otherwise returns None (indicating a complex expression). `qualified`
    puts the column's table, when it has one, in front: `orders_amount`.
    """
    if isinstance(expr, (exp.Column, exp.Identifier)):
        if qualified and isinstance(expr, exp.Column) and expr.table:
            return f"{expr.table}_{expr.name}"
        return expr.name
    elif isinstance(expr, exp.Star):
        return None  # count(*) has no column
    return None


def _get_function_prefix(
    func_name: str,
    settings: CompileSettings,
) -> str:
    """Get the prefix for a function name.

    Checks function-specific prefix first, then falls back to default prefix,
    then to the function name itself.
    """
    # Check configured prefix
    if func_name in settings.alias_prefixes:
        return settings.alias_prefixes[func_name]

    # Check default prefixes
    if func_name in DEFAULT_PREFIXES:
        return DEFAULT_PREFIXES[func_name]

    # Fall back to function name
    return func_name


def _extract_template_variables(
    func_call: exp.Expr,
    func_name: str,
    prefix: str,
    qualified: bool = False,
) -> dict[str, Any]:
    """Extract template variables from a function call.

    Returns a dictionary with template variables:
    - func: function name
    - prefix: configured prefix
    - col: shorthand for arg1 (single-arg only)
    - arg1, arg2, ...: function arguments
    - distinct: "distinct" if DISTINCT modifier used
    - order_by: order column if ORDER BY clause used
    - partition_by: partition column if PARTITION BY used
    """
    vars_dict: dict[str, Any] = {
        "func": func_name,
        "prefix": prefix,
    }

    # Extract arguments
    # Handle typed date functions (Month, Year, etc.) that use .this instead of .expressions
    args = func_call.expressions
    is_distinct = False

    if ALIAS_FUNC_META in func_call.meta:
        args = [unit_function_arg(func_call), *args]
    elif isinstance(func_call.args.get("this"), exp.Distinct):
        # COUNT(DISTINCT customer_id): the columns inside DISTINCT.
        is_distinct = True
        args = func_call.this.expressions
    else:
        # Every positional argument, in the order written: sqlglot keeps
        # the first in `this` (`month(d)`, `coalesce(a, b)`), the second of
        # two in `expression` (`datediff(e, s, day)`, `nullif(a, b)`).
        first = [
            value
            for value in (func_call.args.get("this"), func_call.args.get("expression"))
            if isinstance(value, exp.Expr)
        ]
        args = [*first, *args]

    if args:
        # Handle count(*) case - Star in args
        if len(args) == 1 and isinstance(args[0], exp.Star):
            vars_dict["arg1"] = None
            vars_dict["col"] = None
        else:
            for i, arg in enumerate(args, 1):
                col_name = _get_column_name_from_expr(arg, qualified)
                vars_dict[f"arg{i}"] = col_name or ""
                if i == 1:
                    vars_dict["col"] = col_name or ""
    else:
        vars_dict["arg1"] = None
        vars_dict["col"] = None

    # Extract DISTINCT modifier
    if is_distinct or func_call.args.get("is_distinct"):
        vars_dict["distinct"] = "distinct"
    else:
        vars_dict["distinct"] = ""

    # Extract ORDER BY (for window functions and ordered aggregates)
    order_by_col = None
    if func_call.expressions:
        # Check for ORDER BY in window function (WITHIN GROUP)
        within_group = func_call.args.get("within_group")
        if within_group:
            order_exprs = within_group.expressions
            if order_exprs:
                order_by_col = _get_column_name_from_expr(order_exprs[0])
        # Check for ORDER BY in OVER clause
        over = func_call.args.get("over")
        if over:
            over_order = over.args.get("order")
            if over_order:
                order_exprs = over_order.expressions
                if order_exprs:
                    order_by_col = _get_column_name_from_expr(order_exprs[0])

    vars_dict["order_by"] = order_by_col or ""

    # Extract PARTITION BY (for window functions)
    partition_by_col = None
    over = func_call.args.get("over")
    if over:
        over_partition = over.args.get("partition")
        if over_partition:
            partition_exprs = over_partition.expressions
            if partition_exprs:
                partition_by_col = _get_column_name_from_expr(partition_exprs[0])

    vars_dict["partition_by"] = partition_by_col or ""

    return vars_dict


def _convert_to_jinja_syntax(template: str) -> str:
    """Convert {var} and {var|filter} syntax to Jinja2 {{ var }} and {{ var|filter }} syntax."""
    # Convert {variable|filter} patterns to {{ variable|filter }}
    # But don't convert {{ which is already Jinja2 escape syntax
    result = re.sub(r"(?<!\{)\{([^{}]+)\}(?!\})", r"{{ \1 }}", template)
    return result


def _render_template(
    template: str,
    vars_dict: dict[str, Any],
) -> str:
    """Render template using Jinja2.

    Accepts templates in simplified {var} syntax or Jinja2 {{ var }} syntax.

    Args:
        template: Template string with {var} or {{ var }} syntax
        vars_dict: Dictionary of template variables

    Returns:
        Rendered alias string
    """
    # Convert {var} syntax to Jinja2 {{ var }} syntax
    jinja_template_str = _convert_to_jinja_syntax(template)

    # Create Jinja2 environment with custom filters
    env = Environment()

    def lower_filter(value: Any) -> str:
        return str(value).lower() if value else ""

    def upper_filter(value: Any) -> str:
        return str(value).upper() if value else ""

    def title_filter(value: Any) -> str:
        return str(value).title() if value else ""

    def camel_filter(value: Any) -> str:
        """Convert to camelCase."""
        if not value:
            return ""
        parts = str(value).split("_")
        return parts[0].lower() + "".join(p.capitalize() for p in parts[1:])

    def snake_filter(value: Any) -> str:
        """Convert to snake_case."""
        if not value:
            return ""
        # Insert _ before uppercase letters
        return re.sub(r"(?<!^)(?=[A-Z])", "_", str(value)).lower()

    env.filters["lower"] = lower_filter
    env.filters["upper"] = upper_filter
    env.filters["title"] = title_filter
    env.filters["camel"] = camel_filter
    env.filters["snake"] = snake_filter

    jinja_template = env.from_string(jinja_template_str)
    result = jinja_template.render(**vars_dict)

    # Clean up double underscores and trailing/leading underscores
    result = re.sub(r"_+", "_", result)
    result = result.strip("_")

    return result


def _get_function_name(func_call: exp.Func) -> str:
    """Get the function name from a Function expression."""
    # sql_name() handles most cases
    name = func_call.sql_name()
    if name:
        return name.lower()

    # Fallback to this.name or this.this.name
    if hasattr(func_call, "this"):
        if isinstance(func_call.this, exp.Identifier) or hasattr(
            func_call.this, "name"
        ):
            return func_call.this.name.lower()

    # Last resort: use the class name
    class_name = func_call.__class__.__name__.lower()
    if class_name.endswith("function"):
        return class_name[:-8]  # Remove "Function" suffix

    # If we get here, sql_name() returned empty and the class doesn't follow
    # the "XxxFunction" naming convention. This is unexpected - surface it.
    raise ValueError(
        f"Cannot determine function name for {func_call.__class__.__name__}. "
        f"sql_name() returned empty and class name doesn't end with 'Function'."
    )


def _written_function_name(expr: exp.Expr) -> str:
    """The ASQL function name as written (`month`), else the SQL function name."""
    written = expr.meta.get(ALIAS_FUNC_META)
    if written:
        return str(written)
    origin = origin_of(expr, "call")
    if origin is not None:
        # `days_since(d)` is a DATEDIFF, and was not written as one.
        return origin.name
    # _should_add_alias admits only Funcs and meta-tagged nodes
    assert isinstance(expr, exp.Func)
    return _get_function_name(expr)


def _generate_alias(
    func_call: exp.Expr,
    func_name: str,
    settings: CompileSettings,
    qualified: bool = False,
) -> str | None:
    """Generate an alias for a function call.

    Precedence:
    1. Function-specific template (highest priority)
    2. Function-specific prefix + default template
    3. Default template with function's default prefix
    4. Fallback to simple prefix-based generation

    Returns None if no alias can be generated (e.g., complex expressions).
    """
    prefix = _get_function_prefix(func_name, settings)
    vars_dict = _extract_template_variables(func_call, func_name, prefix, qualified)

    # Special case: count(*) should use prefix only if template allows it
    # Note: For Count(*), the Star is stored in .this, not .expressions
    is_count_star = func_name.lower() == "count" and (
        (
            len(func_call.expressions) == 1
            and isinstance(func_call.expressions[0], exp.Star)
        )
        or (hasattr(func_call, "this") and isinstance(func_call.this, exp.Star))
    )

    # Precedence 1: Function-specific template
    if func_name in settings.alias_templates:
        template = settings.alias_templates[func_name]
        alias = _render_template(template, vars_dict)
        if alias:
            return alias

    # Precedence 2: Function-specific prefix + default template
    if func_name in settings.alias_prefixes and settings.alias_template:
        template = settings.alias_template
        alias = _render_template(template, vars_dict)
        if alias:
            return alias

    # Precedence 3: Default template
    if settings.alias_template:
        template = settings.alias_template
        alias = _render_template(template, vars_dict)
        if alias:
            return alias

    # No template rendered: prefix-based generation
    # Default pattern: {prefix}_{col} for single-arg, {prefix}_{arg1}_{arg2} for multi-arg
    if is_count_star:
        # count(*) -> just prefix (e.g., "num")
        return prefix

    if vars_dict.get("distinct"):
        # `count(distinct id)` is not `count(id)`: the name says so.
        prefix = f"{prefix}_distinct"
    # prefix_col, or prefix_a_b for several: the arguments that are columns,
    # in the order written. One that is not (`0`, `a + 1`, `'-'`) has no
    # name to give and is left out: `coalesce(x, 0, y)` is `coalesce_x_y`.
    named = []
    i = 1
    while f"arg{i}" in vars_dict:
        if vars_dict[f"arg{i}"]:
            named.append(str(vars_dict[f"arg{i}"]))
        i += 1
    if named:
        return "_".join([prefix, *named])

    # No column name available (complex expression) - return None
    # User should provide explicit alias
    return None


def _written_aggregate(expr: exp.Expr, named: bool = True) -> exp.Anonymous | None:
    """The call an aggregate of the user's own was written as, to name it by.

    `revenue(amount, status)` is `revenue_amount_status` whatever it expands
    to, when the function is declared an aggregate. One that is not declared
    and whose expansion has an aggregate in it is named the same way where
    the expansion has no name (`named` false): `SUM(CASE ...)`, `(a - b) / c`.
    """
    origin = origin_of(expr, "call")
    if origin is None:
        return None
    if not (is_declared_aggregate(expr) or (not named and has_aggregate(expr))):
        return None
    return exp.Anonymous(
        this=origin.name.lower(), expressions=[arg.copy() for arg in origin.args]
    )


def _name(
    expr: exp.Expr, settings: CompileSettings, qualified: bool = False
) -> str | None:
    """The alias an unaliased projection gets, or None."""
    if isinstance(expr, exp.Alias):
        return None
    written = _written_aggregate(expr)
    if written is not None:
        return _generate_alias(written, written.name, settings, qualified)
    name = None
    # Function calls, and what a function name was expanded to (a shifted
    # Sunday week is a parenthesized subtraction).
    if isinstance(expr, exp.Func) or ALIAS_FUNC_META in expr.meta:
        name = _generate_alias(expr, _written_function_name(expr), settings, qualified)
    if name is None:
        written = _written_aggregate(expr, named=False)
        if written is not None:
            return _generate_alias(written, written.name, settings, qualified)
    return name


def auto_alias_names(
    expressions: list[exp.Expr], settings: CompileSettings
) -> list[str | None]:
    """The alias auto-aliasing gives each projection; None where it gives none.

    Two projections of one SELECT should not get the same name
    (`# users, # orders` are both a count of an `id`): a generated name that
    another projection also has is rebuilt with the argument's table in it,
    and is not given at all where that does not tell them apart.
    """
    names = [_name(e, settings) for e in expressions]
    written = [
        e.alias_or_name
        for e in expressions
        if isinstance(e, exp.Alias)
        or (isinstance(e, exp.Column) and not isinstance(e.this, exp.Star))
    ]
    taken = Counter([*written, *(name for name in names if name)])
    names = [
        _name(e, settings, qualified=True) or name if name and taken[name] > 1 else name
        for e, name in zip(expressions, names, strict=True)
    ]
    # A name two different columns would still share names neither: a later
    # step that wrote it could mean either (`coalesce(a, 0), coalesce(a, 1)`
    # are both `coalesce_a`). The same expression twice is one column.
    taken = Counter([*written, *(name for name in names if name)])
    return [
        None
        if name
        and taken[name] > 1
        and (
            name in written
            or any(
                other == name and e != expressions[at] for at, other in enumerate(names)
            )
        )
        else name
        for e, name in zip(expressions, names, strict=True)
    ]


def _add_alias_to_expression(
    expr: exp.Expr,
    alias: str,
) -> exp.Alias:
    """Wrap an expression with an Alias node."""
    return exp.Alias(this=expr, alias=alias)


def apply_auto_aliasing(
    statement: exp.Expr,
    settings: CompileSettings,
) -> exp.Expr:
    """Apply auto-aliasing to function calls in a statement.

    Traverses the AST and adds aliases to function calls that don't have them.

    Args:
        statement: SQLGlot expression (typically a SELECT statement)
        settings: CompileSettings with alias configuration

    Returns:
        Modified statement with auto-aliases added
    """
    # Skip if no alias configuration is set
    # Note: We still apply default prefixes even without explicit config
    # This enables basic auto-aliasing out of the box

    def visit(node: exp.Expr) -> exp.Expr:
        """Recursively visit AST nodes and add aliases where needed."""
        # Handle SELECT expressions
        if isinstance(node, exp.Select):
            # Process SELECT expressions
            new_expressions: list[exp.Expr] = []
            names = auto_alias_names(node.expressions, settings)
            for expr, alias in zip(node.expressions, names, strict=True):
                if alias:
                    new_expressions.append(_add_alias_to_expression(expr, alias))
                elif isinstance(expr, exp.Func) or ALIAS_FUNC_META in expr.meta:
                    new_expressions.append(expr)
                elif isinstance(expr, exp.Alias):
                    # Already has explicit alias - don't change it
                    # But recursively process nested expressions for any nested functions
                    new_this = visit(expr.this)
                    new_expressions.append(
                        exp.Alias(this=new_this, alias=expr.args["alias"])
                    )
                else:
                    # Recursively process nested expressions
                    new_expressions.append(visit(expr))
            node.set("expressions", new_expressions)

        # Recursively visit children (skip expressions for SELECT since we handled them above)
        # Also skip GROUP BY, ORDER BY, etc. where aliases are not valid
        skip_keys = {"expressions"} if isinstance(node, exp.Select) else set()

        # Don't add aliases in GROUP BY, ORDER BY, WHERE, HAVING, etc.
        no_alias_contexts = (exp.Group, exp.Order, exp.Where, exp.Having, exp.Join)
        in_no_alias_context = isinstance(node, no_alias_contexts)

        for key, value in node.args.items():
            if key in skip_keys:
                continue

            if key == "expressions" and isinstance(value, list):
                # For non-SELECT expressions (GROUP BY, ORDER BY, etc.), don't add aliases
                new_list = []
                for item in value:
                    if isinstance(item, exp.Expr):
                        # Only a projection, or a pivot's aggregate, is named:
                        # inside function arguments, IN lists, UNNEST, ...
                        # an alias is a syntax error.
                        if in_no_alias_context or not isinstance(node, exp.Pivot):
                            new_list.append(visit(item))
                        elif alias := _name(item, settings):
                            new_list.append(_add_alias_to_expression(item, alias))
                        elif isinstance(item, exp.Func) or ALIAS_FUNC_META in item.meta:
                            new_list.append(item)
                        elif isinstance(item, exp.Alias):
                            # Already has explicit alias - don't change it
                            # But recursively process nested expressions
                            new_this = visit(item.this)
                            new_list.append(
                                exp.Alias(this=new_this, alias=item.args["alias"])
                            )
                        else:
                            new_list.append(visit(item))
                    else:
                        new_list.append(item)
                node.set(key, new_list)
            elif isinstance(value, exp.Expr):
                node.set(key, visit(value))
            elif isinstance(value, list):
                new_list = []
                for item in value:
                    if isinstance(item, exp.Expr):
                        new_list.append(visit(item))
                    else:
                        new_list.append(item)
                node.set(key, new_list)

        return node

    result = visit(statement.copy())

    return result
