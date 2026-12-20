"""Visual ASQL round trips must not change a query's meaning.

Every UI built on Visual ASQL renders from
``sqlglot.transpile(asql_text, read="asql", write="visual_asql")`` and writes
back through ``asql.json_schema.json_to_asql``. Users toggle freely between
the visual and text modes, so for every ASQL query ``q`` and target dialect
``d`` the invariant is::

    asql.transpile(q, write=d)[0]  ≡  asql.transpile(json_to_asql(visual(q)), write=d)[0]

"≡" compares sqlglot ASTs after normalization (parentheses and comments are
stripped), so cosmetic differences such as ``NOT a IN (…)`` versus
``NOT (a IN (…))`` pass while any dropped clause or substituted operator
fails.
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import expressions as own
from asql.dialect import ASQL
from asql.dialect.generator import using_to_on
from asql.errors import ASQLDialectError, ASQLError, ASQLResolutionError
from asql.json_schema import json_to_asql
from asql.playground.examples import get_all_examples_flat
from asql.playground.schema import PLAYGROUND_SCHEMA
from asql.schema import Schema

DIALECTS = ["duckdb", "postgres", "snowflake"]

# (id, asql query). The first block reproduces the failures from the audit
# (finding C12); the rest covers the operators the visual builder exposes.
CASES: list[tuple[str, str]] = [
    # --- audit reproductions -------------------------------------------
    ("schema_qualified_from", "from main.opportunities"),
    (
        "schema_qualified_join",
        "from main.opportunities & main.accounts on opportunities.account_id = accounts.id",
    ),
    ("quoted_column_where", "from users where `Last Name` = 'x'"),
    ("cross_join", "from a * b"),
    ("cross_join_quoted", "from a * `my table`"),
    ("cross_join_quoted_alias", "from a * `my table` as `m t` select a.x, `m t`.y"),
    ("cross_join_quoted_schema", "from a * `my db`.b as c select a.x, c.y"),
    ("cross_join_schema", "from main.a * main.`b c`"),
    ("cross_join_next_line", "from a\n* `b`\nwhere a.x > 1"),
    (
        "inner_join_quoted_schema",
        "from a & `my db`.`b` as `c d` on a.id = `c d`.id",
    ),
    ("quoted_table", "from `my schema`.`my table`"),
    (
        "quoted_group_by",
        "from t group by `my col` ( sum(`the amt`) as `Total Amt` )",
    ),
    ("quoted_order_by", "from t order by -`my col`"),
    ("quoted_select", "from t select `my col`, a as `My A`"),
    ("quoted_except", "from t except `my col`"),
    ("quoted_rename", "from t rename `my col` as `your col`"),
    ("quoted_extend", "from t extend `a b` * 2 as `c d`"),
    ("quoted_join", "from t & `other t` on t.id = `other t`.id"),
    ("quoted_qualified_select", "from a & b on a.id = b.aid select a.`my col`, b.z"),
    ("dotted_name", "from t group by `a.b` ( count(*) as n ) order by `a.b`"),
    ("dotted_name_select", "from `s.t` select `a.b`, `x.y` as `p.q`"),
    ("digit_name", "from t group by `1st` ( count(*) as n ) order by -`1st`"),
    ("sql_join_using", "SELECT * FROM a JOIN b USING (id)"),
    ("reserved_word_names", "from `order` select `select`, `limit` order by -`limit`"),
    ("sql_date_trunc", 'from events group by date_trunc("month", date) ( # as n )'),
    (
        "select_star_alias_base_table",
        "from orders select *, price * quantity as total, year(date) as year",
    ),
    ("sql_select_star_alias", "SELECT *, x AS y FROM t"),
    ("per_number", "from orders per customer_id number by -order_date"),
    ("per_rank_alias", "from orders per customer_id rank by -amount as r"),
    ("slugify", "from products select name, slugify(name) as slug"),
    (
        "days_since",
        "from t select days_since(created_at) as age, days since created_at as age2",
    ),
    ("running_sum", "from t select a, running_sum(b) as rb order by a"),
    ("rolling_avg", "from t select a, rolling_avg(b, 7) as r7 order by a"),
    (
        "bucket",
        "from t select bucket(amount, [0, 10, 100, 1000], ['low', 'mid', 'high']) as tier",
    ),
    ("fill_forward", "from t select fill_forward(x) as fx order by d"),
    (
        "sql_subquery_join",
        "SELECT * FROM a JOIN (SELECT id FROM b) AS s ON a.id = s.id",
    ),
    ("except", "from users except amount"),
    ("except_sql", "SELECT * EXCLUDE (amount) FROM users"),
    ("like", "from users where name like 'A%'"),
    ("ilike", "from users where name ilike 'a%'"),
    ("not_like", "from users where name not like 'A%'"),
    ("contains", "from users where name contains 'x'"),
    ("icontains", "from users where name icontains 'x'"),
    ("starts_with", "from users where name starts with 'J'"),
    ("starts_with_column", "from users where name starts with prefix"),
    ("not_ends_with_column", "from users where not email ends with domain"),
    ("contains_percent", "from users where name contains '50%'"),
    ("contains_underscore_and_escape", "from users where name contains 'a_b!'"),
    ("icontains_column", "from users where name icontains lower(nick)"),
    ("ends_with", "from users where name ends with 'son'"),
    ("matches", "from users where name matches '^J.*'"),
    # SQL's own functions stay the database's through the JSON.
    ("regexp_like_function", "from users where regexp_like(name, '^J')"),
    ("greatest_and_max", "from t select greatest(a, b) as g, max(a, b) as m"),
    (
        "week_numbers",
        "from t select extract(week from d) as w, week_of_year(d + 1) as w2, "
        "week of year d as w3",
    ),
    ("parens_or_and", "from t where (a = 1 or b = 2) and c = 3"),
    ("parens_and_or", "from t where a = 1 or (b = 2 and c = 3)"),
    ("parens_arith", "from t where (a + b) * 2 > c - 1"),
    ("extend", "from t extend amount * 2 as dbl"),
    ("extend_then_where", "from t extend amount * 2 as dbl where dbl > 10"),
    ("distinct", "from t select distinct a"),
    ("distinct_sql", "SELECT DISTINCT a FROM t"),
    ("distinct_star", "from t distinct"),
    # --- operators -----------------------------------------------------
    ("between", "from t where a between 1 and 5"),
    ("not_between", "from t where a not between 1 and 5"),
    ("in", "from t where a in (1, 2)"),
    ("in_strings", "from t where country in ('US', 'UK')"),
    ("not_in", "from t where a not in (1, 2)"),
    ("in_subquery", "from t where a in (from u select id)"),
    ("is_null", "from t where a is null"),
    ("is_not_null", "from t where a is not null"),
    ("eq_null", "from t where a == null and b != null"),
    ("not_expr", "from t where not a"),
    ("boolean_literals", "from t where active = true and deleted = false"),
    ("arithmetic", "from t where a + b * 2 > c - 1 and d / 2 >= 3 and e % 2 = 0"),
    ("concat", "from t select first || ' ' || last as full_name"),
    ("string_escapes", 'from t where a = "it\'s" and b = \'say "hi"\''),
    ("negative_number", "from t where a = -1 and b = -(c)"),
    ("ternary", "from orders select amount > 1000 ? 'high' : 'low' as tier"),
    (
        "when",
        "from users select when status is 'active' then 'A', is 'pending' then 'P', otherwise 'U' as lbl",
    ),
    ("coalesce_operator", "from users select name ?? 'Unknown' as display_name"),
    ("coalesce_function", "from users select coalesce(name, 'Unknown') as n"),
    ("cast", "from t select x::int as xi, cast(y as text) as yt"),
    ("date_literal", "from t where d >= @2024-01-01"),
    ("relative_date", "from t where created_at < 30 days ago"),
    ("date_arithmetic", "from t where d > created_at + 7 days"),
    ("function_nested", "from t select upper(trim(name)) as n, round(amount, 2) as r"),
    ("unaliased_function", "from t select upper(name)"),
    ("select_star_table", "from a & b on a.id = b.aid select a.*, b.z"),
    ("table_alias", "from users as u where u.x = 1"),
    ("join_aliases", "from users u & orders o on u.id = o.user_id"),
    # --- aggregation ---------------------------------------------------
    ("count_star", "from t group by a ( count(*) as n )"),
    ("count_hash", "from t group by a ( # as n )"),
    ("count_distinct", "from t group by a ( count(distinct b) as n )"),
    ("count_hash_distinct", "from t group by a ( #(distinct b) as n )"),
    ("count_table", "from orders group by status ( # users as c )"),
    ("agg_qualified", "from a & b on a.id = b.aid group by a.x, b.y ( sum(b.v) as s )"),
    (
        "agg_expression",
        "from t group by a ( sum(b * c) as s, max(d) - min(d) as spread )",
    ),
    ("month_group", "from t group by month(created_at) ( sum(amount) as total )"),
    (
        "month_group_alias",
        "from t group by month(created_at) as m ( sum(amount) as total )",
    ),
    ("week_group", "from t group by week(created_at) ( sum(amount) as total )"),
    (
        "year_group_multi",
        "from t group by year(created_at), region ( sum(amount) as total )",
    ),
    ("group_bare", "from t group by a, b"),
    ("having", "from t group by a ( sum(b) as s ) having s > 1"),
    ("having_count", "from t group by a ( # as n ) having # > 1"),
    ("group_then_where", "from t group by a ( sum(b) as s ) where s > 10"),
    (
        "group_then_where_order",
        "from t group by a ( sum(b) as s ) where s > 10 order by -s limit 5",
    ),
    ("stash_then_continue", "from t where a = 1 stash as act group by b ( # as n )"),
    ("stash_then_from", "from t where a = 1 stash as act\n\nfrom act select b"),
    ("union_three", "from a union from b union all from c"),
    ("intersect_then_union", "from a intersect from b union from c"),
    ("union_then_intersect", "from a union from b intersect from c"),
    # Printed as DAY_OF_WEEK(d), which must read back counting from 0.
    ("day_of_week", "from t select day of week d as dow"),
    ("day_of_week_filter", "from t where day of week d in (0, 6)"),
    ("union_order_limit", "from a union from b order by x limit 2"),
    ("union_by_name", "from a union by name from b"),
    # A side that keeps its first rows in an order keeps its ORDER BY.
    ("union_side_ordered_limit", "from a order by x limit 2 union all from b"),
    (
        "union_right_side_ordered_limit",
        "from a union all (from b order by x limit 2)",
    ),
    ("union_with_stash", "from a where x = 1 stash as s select y union from b"),
    (
        "union_staged_both_sides",
        "from t extend a + 1 as d where d > 2 union all from u extend a + 1 as d",
    ),
    (
        "union_pipeline_rhs",
        "from t select a, b union all from u group by a (sum(b) as b)",
    ),
    (
        "stash_then_join",
        "from a where x = 1 stash as a1\n\nfrom b & a1 on b.id = a1.id",
    ),
    ("sql_cte", "WITH c AS (SELECT a FROM t WHERE a > 1) SELECT * FROM c"),
    ("sql_cte_join", "WITH c AS (SELECT a FROM t) SELECT * FROM u JOIN c ON u.a = c.a"),
    ("sql_cte_union", "WITH c AS (SELECT 1 AS a UNION SELECT 2 AS a) SELECT * FROM c"),
    ("group_sql_interleaved", "SELECT SUM(b) AS s, a FROM t GROUP BY a"),
    # --- joins ---------------------------------------------------------
    ("inner_join", "from a & b on a.id = b.a_id where b.x = 1"),
    ("left_join", "from a &? b on a.id = b.a_id"),
    ("right_join", "from a ?& b on a.id = b.a_id"),
    ("full_join", "from a ?&? b on a.id = b.a_id"),
    ("sql_joins", "SELECT * FROM a LEFT JOIN b ON a.id = b.a_id CROSS JOIN c"),
    ("join_and_condition", "from a & b on a.id = b.a_id and a.k = b.k"),
    ("explode", "from posts explode tags as tag select post_id, tag"),
    # --- ordering and paging -------------------------------------------
    ("order_limit_offset", "from t order by -a, b limit 10 offset 5"),
    ("order_sql_desc", "from t order by a DESC, b"),
    ("order_nulls", "from t order by a nulls last, b DESC NULLS FIRST"),
    ("order_expression", "from t order by -upper(name), lower(x)"),
    ("limit_only", "from t limit 10"),
    ("limit_twice", "from t order by a limit 10 limit 2"),
    ("limit_offset_twice", "from t order by a limit 5 offset 2 limit 10 offset 1"),
    (
        "limit_twice_order_before_renaming_select",
        "from t order by a select a as k, -a as a limit 10 limit 2",
    ),
    (
        "limit_twice_order_after_select",
        "from t select -a as a order by a limit 10 limit 2",
    ),
    (
        "limit_twice_order_keys_selected",
        "from t order by a, -b select b, a, a * 2 as c limit 10 limit 2",
    ),
    (
        "offset_twice_order_before_renaming_select",
        "from t order by a select a as k, -a as a offset 2 offset 3",
    ),
    # --- misc stages ---------------------------------------------------
    ("sample_n", "from orders sample 100"),
    ("sample_pct", "from orders sample 10%"),
    ("sample_per", "from products sample 100 per category"),
    ("qualify", "from t qualify row_number() over (partition by a order by b) = 1"),
    ("per_first", "from events per user_id first by created_at"),
    (
        "window_select",
        "from t select a, sum(b) over (partition by a order by c) as running",
    ),
    ("union", "from a union from b"),
    ("union_all", "from a where x = 1 union all from b where y = 2"),
    ("replace", "from users replace name with upper(name)"),
    ("rename", "from users rename id as user_id, name as full_name"),
    (
        "column_ops_combined",
        "from customers except internal_id rename name as customer_name replace email with lower(email)",
    ),
    (
        "column_ops_reordered",
        "from users replace email with lower(email) rename name as customer_name",
    ),
    ("spine", "from orders spine by month(created_at) ( sum(amount) as s )"),
    (
        "pivot",
        'from orders pivot sum(amount) by status values ("pending", "shipped") group by customer_id',
    ),
    ("unpivot", "from quarterly_metrics unpivot q1, q2, q3, q4 into quarter, value"),
    # pivot / unpivot after a step, and of a parenthesized source
    (
        "pivot_after_where",
        "from orders where amount > 0 "
        'pivot sum(amount) by status values ("pending", "shipped") group by customer_id',
    ),
    (
        "pivot_after_select",
        "from orders select customer_id, status, amount "
        'pivot sum(amount) by status values ("pending", "shipped") group by customer_id',
    ),
    (
        "pivot_after_join",
        "from orders & customers on orders.customer_id = customers.id "
        'pivot # by status values ("pending", "shipped") group by region',
    ),
    (
        "pivot_after_limit",
        "from orders order by -amount limit 10 "
        'pivot # by status values ("pending", "shipped") group by customer_id',
    ),
    (
        "pivot_then_steps",
        'from orders pivot # by status values ("pending", "shipped") '
        "group by customer_id where pending_num > 0 select customer_id",
    ),
    (
        "pivot_parenthesized_source",
        "from (from orders & customers on orders.customer_id = customers.id "
        "select customers.region, orders.status) "
        'pivot # by status values ("pending", "shipped") group by region',
    ),
    (
        "unpivot_after_where",
        "from quarterly_metrics where region = 'north' "
        "unpivot q1, q2 into quarter, value",
    ),
    (
        "unpivot_after_join",
        "from quarterly_metrics & regions on quarterly_metrics.region_id = regions.id "
        "unpivot q1, q2 into quarter, value",
    ),
    # an `order by` before a select that gives its key's name to another column
    (
        "order_before_select_shadowed",
        "from orders order by created_at select id, amount as created_at",
    ),
    (
        "order_before_select_shadowed_window",
        "from orders order by created_at limit 5 "
        "select id, amount as CREATED_AT, prior(id) as p",
    ),
    (
        "order_before_replace_shadowed",
        "from orders order by created_at replace created_at with amount",
    ),
    (
        "order_inherited_shadowed",
        "from orders select id, amount, created_at order by created_at "
        "select id, amount as created_at, prior(id) as p",
    ),
    # several ordering columns in a ranking step
    ("per_first_two_keys", "from orders per customer_id first by -order_date, -id"),
    ("per_last_two_keys", "from orders per customer_id last by order_date, id"),
    ("per_first_desc_word", "from orders per customer_id first by order_date desc, id"),
    ("per_rank_two_keys", "from orders per customer_id rank by -amount, id as r"),
    ("rank_two_keys", "from orders rank by -amount, id as r"),
    ("number_two_keys", "from orders number by -order_date, id as n"),
    ("dense_rank_two_keys", "from orders dense rank by -amount, -id as r"),
    (
        "deduplicate_two_keys",
        "from orders deduplicate by customer_id order by -order_date, -id",
    ),
    ("multi_statement", "from a where x = 1;\nfrom b where y = 2"),
    (
        "def_expression",
        "def safe_divide(a, b) = a / nullif(b, 0)\n"
        "from orders group by region ( sum(amount) as revenue, sum(refunds) as refunds )\n"
        "extend safe_divide(refunds, revenue) as refund_rate",
    ),
    (
        "def_nested_in_where",
        "def net(a, b) = a - b\ndef margin(a, b) = net(a, b) / nullif(a, 0)\n"
        "from orders where margin(amount, cost) > 0.2 select id, net(amount, cost) as n",
    ),
    (
        "def_step",
        "def dedupe(keys, o) = per keys first by o\n"
        "def paid() = where status = 'paid'\n"
        "from orders paid() dedupe([customer_id, region], -created_at) select id, amount",
    ),
    (
        "def_shared_by_statements",
        "def double(x) = x * 2;\nfrom a select double(x) as y;\nfrom b select double(z) as w",
    ),
    ("def_body_is_a_call", "def f(x) = month(x)\nfrom t group by f(d) ( # as n )"),
    # A body that is a query: the definition is a parameterized source.
    (
        "def_source",
        "def big_orders(low) = (from orders where amount > low)\n"
        "from big_orders(100) select id, amount",
    ),
    (
        "def_source_aliased_and_grouped",
        "def big_orders(low) = (from orders where amount > low)\n"
        "from big_orders(100) as b group by b.region ( sum(b.amount) as total )",
    ),
    (
        "def_source_joined",
        "def big_orders(low) = (from orders where amount > low)\n"
        "from users & big_orders(100) as b on users.id = b.user_id "
        "select users.id, b.amount",
    ),
    (
        "def_source_in_condition",
        "def big_spenders(low) = (from orders where amount > low select user_id)\n"
        "from users where id in big_spenders(100) select id",
    ),
    (
        "def_source_and_expression",
        "def big_orders(low) = (from orders where amount > low)\n"
        "def net(a, b) = a - b\n"
        "from big_orders(100) select net(amount, cost) as n",
    ),
    # A call under a word operator, or under another call (PR #34 re-review).
    ("call_under_contains", "from t where slugify(name) contains '1' select id"),
    ("call_under_starts_with", "from t where slugify(name) starts with 'a' select id"),
    ("call_under_ends_with", "from t where upper(slugify(name)) ends with 'Z'"),
    ("days_since_under_contains", "from t where days_since(d) contains '1'"),
    (
        "def_call_under_contains",
        "def f(x) = x * 2\nfrom t where f(a) contains '1' select id",
    ),
    (
        "def_call_under_starts_with",
        "def f(x) = x * 2\nfrom t where f(a) starts with '1' and f(b) ends with '0'",
    ),
    (
        "def_around_over_shorthand",
        "def same(x) = x\n"
        "from t group by cohort, d ( sum(x) as x ) "
        "select cohort, d, same(running_sum(x) over cohort) as r order by d",
    ),
    (
        "over_shorthand_on_a_call",
        "from t group by cohort, d ( sum(x) as x ) "
        "select cohort, d, running_sum(x) over cohort as r order by d",
    ),
    (
        "def_body_nested_calls",
        "def f(x) = slugify(month(x))\nfrom t select f(d) as m, days_since(d) as s",
    ),
    # --- audit 2026-11-30, V5-V15 ----------------------------------------
    ("count_entity_select", "from orders select # users as c"),
    (
        "count_entity_having",
        "from orders group by status ( # as n ) having # users > 2",
    ),
    (
        "set_before_query",
        "SET week_start = 'sunday';\nfrom t group by week(d) ( # as n )",
    ),
    (
        "set_between_statements",
        "from a select x;\nset week_start = 'sunday';\nset auto_spine = false;\n"
        "from t group by week(d) ( # as n )",
    ),
    (
        "set_after_def",
        "def f(x) = week(x)\nSET week_start = 'sunday';\nfrom t group by f(d), week(e) ( # as n )",
    ),
    (
        "set_before_def",
        "SET week_start = 'sunday';\ndef f(x) = week(x)\nfrom t group by f(d) ( # as n )",
    ),
    ("limit_percent", "from t limit 10 percent"),
    ("limit_percent_sql", "SELECT * FROM t LIMIT 10 PERCENT"),
    ("fetch_with_ties", "SELECT * FROM t ORDER BY a FETCH FIRST 5 ROWS WITH TIES"),
    ("fetch_rows_only", "SELECT a FROM t ORDER BY a OFFSET 2 FETCH FIRST 5 ROWS ONLY"),
    ("try_cast", "from t select try_cast(a as int) as b where try_cast(c as date) > d"),
    (
        "datediff",
        "from t select datediff(e, s, month) as m, date_diff('day', s, e) as d, "
        "datediff(e, s) as n where months_since(s) > 2",
    ),
    ("left_after_comma", "SELECT a, LEFT(name, 2) FROM t"),
    (
        "step_words_as_functions",
        "from t select a, left(name, 2) as l, right(name, 1) as r, "
        "replace(name, 'a', 'b') as swapped where a > 1",
    ),
    ("string_agg_order", "from t group by k ( string_agg(a, ',' order by b) as s )"),
    (
        "string_agg_forms",
        "from t select string_agg(a, ',') as s, string_agg(a) as s3, "
        "string_agg(distinct a, ',' order by a) as s2",
    ),
    ("double_negative", "from t where a = - -1 and b = -(-c) select - -d as e"),
    ("order_by_negated_desc", "from t order by - -y, -(-x)"),
    ("explode_twice", "from posts explode tags as tag explode cats as cat"),
    (
        "explode_twice_then_steps",
        "from posts explode tags as tag explode tag as t2 where t2 > 1 select post_id",
    ),
    (
        "sql_join_then_explode",
        "from posts cross join unnest(tags) as tag explode cats as cat",
    ),
    ("positional_parameter", "from t where a = $1 and b > $2"),
    (
        "positional_parameter_names",
        "from t where $1 = 1 group by $1 ( sum($2) as n ) order by -$1",
    ),
    (
        "quoted_plain_names",
        "from `Foo` as `Bar` & `Baz` as `Q` on `Bar`.x = `Q`.`Y` "
        "select `Bar`.x as `Total`, `Bar`.`Z`",
    ),
    (
        "quoted_plain_names_grouped",
        "from t where `Foo` = 1 group by `Foo`, `Bar` as `G` "
        "( sum(`Amt`) as `S`, #(`x y`) as n ) order by -`Foo`",
    ),
    (
        "quoted_operator_names",
        "from t where `a+b` = 1 select `a+b`, `$1`, `123`, `x.y`, `a b` order by -`a+b`",
    ),
    ("quoted_operator_names_grouped", "from t group by `a+b` ( sum(`c-d`) as s )"),
    ("unquoted_unicode_name", "from t select café, `café` as c2 where café = 1"),
    (
        "unquoted_keyword_names",
        "from t where format = 1 select a as case, format, t.comment, b as `case` "
        "order by -format",
    ),
    (
        "unquoted_keyword_names_grouped",
        "from t group by format, x + 1 as end ( sum(key) as all, max(y) as top )",
    ),
    ("quoted_names_column_ops", "from t except `Foo`, `a+b` rename bar as `Baz`"),
    ("tablesample_no_method", "SELECT * FROM t TABLESAMPLE (10 PERCENT)"),
    ("tablesample_bernoulli", "SELECT * FROM t TABLESAMPLE BERNOULLI (10 PERCENT)"),
    ("tablesample_system", "SELECT * FROM t TABLESAMPLE SYSTEM (10 PERCENT)"),
    (
        "with_recursive",
        "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 5) "
        "SELECT * FROM r",
    ),
    (
        "comments_everywhere",
        "-- header\nfrom orders -- source\n& customers on orders.cid = customers.id -- join\n"
        "where amount > 10 -- filter\n  and status = 'x' /* two\nlines */\n"
        "group by region ( sum(amount) as total )\nhaving total > 5 -- having\n"
        "order by -total -- order\nlimit 10 -- limit\n",
    ),
]

# From the review of #53: a step printed where its text does not compile to
# the query it was read from.
_JOINED = "from orders & customers on orders.customer_id = customers.id "
CASES += [
    # A ranking step after a join shares the SELECT with the join's columns.
    ("per_after_join", _JOINED + "per customers.region first by -orders.amount"),
    (
        "deduplicate_after_join",
        _JOINED + "deduplicate by customers.region order by -orders.amount",
    ),
    ("number_after_join", _JOINED + "number by -orders.amount as n"),
    # `*, expr AS name` is `extend` only where `extend` would build it.
    (
        "sql_star_and_column_ordered_in_tmp_cte",
        "WITH __tmp1 AS (SELECT *, a + 1 AS d FROM t ORDER BY a LIMIT 3) "
        "SELECT * FROM __tmp1",
    ),
    (
        "sql_star_and_column_distinct_in_tmp_cte",
        "WITH __tmp1 AS (SELECT DISTINCT *, a + 1 AS d FROM t) SELECT * FROM __tmp1",
    ),
    (
        "sql_star_and_column_in_another_tmp_cte",
        "WITH __tmp5 AS (SELECT *, a + 1 AS d FROM t) SELECT * FROM __tmp5",
    ),
    (
        "sql_star_and_column_in_tmp_ctes_out_of_order",
        "WITH __tmp2 AS (SELECT *, a + 1 AS d FROM t), "
        "__tmp1 AS (SELECT *, d + 1 AS e FROM __tmp2) SELECT * FROM __tmp1",
    ),
    (
        "sql_star_and_column_in_tmp_cte_read_twice",
        "WITH __tmp1 AS (SELECT *, a + 1 AS d FROM t) "
        "SELECT * FROM __tmp1 JOIN __tmp1 AS o ON o.a = __tmp1.a",
    ),
    # One projection whose parts read what another part removes.
    ("sql_exclude_and_read", "SELECT * EXCLUDE (a, b), f(a) AS b FROM t"),
    ("sql_rename_and_read", "SELECT * EXCLUDE (a, c), a AS z, a + 1 AS c FROM t"),
    ("sql_replace_and_read", "SELECT * EXCLUDE (a, c), a + 1 AS c, c AS z FROM t"),
    # Before `over` the call is a window; it is written back as the call.
    (
        "arg_min_before_over",
        "from orders select customer_id, "
        "arg_min(id, d) over (partition by customer_id) as first, "
        "arg_max(id, d) over (partition by customer_id) as last",
    ),
    (
        "sql_replace_twice_reading",
        "SELECT * EXCLUDE (a, c), c + 1 AS a, a + 1 AS c FROM t",
    ),
    (
        "sql_exclude_rename_replace",
        "SELECT * EXCLUDE (a, b, c), b AS z, c + 1 AS c FROM t",
    ),
    # A star projection beside another clause: `except`, `rename` and
    # `replace` after a `group by` (or reading a DISTINCT, QUALIFY or LIMIT)
    # are another query.
    # A step spelling beside a column ASQL names for itself: the name is
    # the plain writer's, with and without the spelling.
    (
        "sql_exclude_unaliased_function",
        "WITH x AS (SELECT upper(a), b FROM t) SELECT * EXCLUDE (b) FROM x",
    ),
    (
        "sql_exclude_unaliased_aggregate",
        "WITH x AS (SELECT a, sum(b) FROM t GROUP BY a) SELECT * EXCLUDE (a) FROM x",
    ),
    ("sql_exclude_grouped", "SELECT * EXCLUDE (a) FROM t GROUP BY b, c"),
    ("sql_rename_grouped", "SELECT * EXCLUDE (a), a AS z FROM t GROUP BY a, b"),
    ("sql_replace_grouped", "SELECT * EXCLUDE (a), SUM(a) AS a FROM t GROUP BY b"),
    (
        "sql_exclude_having",
        "SELECT * EXCLUDE (a) FROM t GROUP BY b HAVING COUNT(*) > 1",
    ),
    ("sql_exclude_distinct", "SELECT DISTINCT * EXCLUDE (a) FROM t"),
    ("sql_rename_distinct", "SELECT DISTINCT * EXCLUDE (a), a AS z FROM t"),
    (
        "sql_exclude_qualify",
        "SELECT * EXCLUDE (a) FROM t "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY b ORDER BY c) = 1",
    ),
    (
        "sql_replace_qualify",
        "SELECT * EXCLUDE (a), a + 1 AS a FROM t "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY b ORDER BY c) = 1",
    ),
    ("sql_exclude_limit", "SELECT * EXCLUDE (a) FROM t ORDER BY b LIMIT 3"),
    ("sql_rename_limit", "SELECT * EXCLUDE (a), a AS z FROM t LIMIT 3 OFFSET 1"),
    ("sql_extend_grouped", "SELECT *, COUNT(*) AS n FROM t GROUP BY ALL"),
]

# From the fifth review of #53: a star's exclusions and a key that starts
# with a minus, through the JSON.
CASES += [
    (
        "sql_exclude_after_cte_null_test",
        "WITH x AS (SELECT * FROM t WHERE c = NULL) "
        "SELECT * EXCLUDE (a), a AS z FROM x ORDER BY b",
    ),
    ("sql_exclude_null_test", "SELECT * EXCLUDE (b) FROM t WHERE a = NULL"),
    ("sql_window_key_minus", "SELECT *, RANK() OVER (ORDER BY -y) AS n FROM t"),
    ("sql_order_minus_desc", "SELECT * FROM t ORDER BY -y DESC"),
    ("sql_order_minus_desc_nulls", "SELECT * FROM t ORDER BY -y DESC NULLS FIRST"),
    ("sql_order_minus_sum_desc", "SELECT * FROM t ORDER BY -y + z DESC"),
    (
        "sql_except_and_a_column_of_that_name",
        "from t select * except (a, c), c + 1 as c",
    ),
]

# An integer subscript is a position from zero on every target; sqlglot moves
# it only when it is said to be one (30.41), so the JSON has to keep that.
CASES += [
    ("subscript_first_element", "from t select a[0] as x"),
    ("subscript_nested", "from t select a[0][1] as x where a[2] > 1"),
    ("subscript_of_an_array", "from t select [10, 20, 30][1] as x"),
    ("subscript_key_and_slice", "from t select m['k'] as v, name[1:3] as n"),
    ("subscript_computed_and_negative", "from t select a[i] as x, a[-1] as y"),
]


@pytest.mark.parametrize("read", ["postgres", "duckdb", "bigquery"])
def test_a_subscript_read_from_sql_is_the_same_element_after_the_json(
    read: str,
) -> None:
    """`a[1]` of a database that counts from one is ASQL's `a[0]`, in the
    JSON and in the text read back from it."""
    sql = "SELECT a[1] AS x FROM t"
    (text,) = sqlglot.transpile(sql, read=read, write="visual_asql")
    back = json_to_asql(json.loads(text))
    assert ("a[0]" if read != "bigquery" else "a[1]") in back, back
    assert _normalize(asql.transpile(back, write=read)[0], read) == _normalize(
        asql.transpile(asql.transpile(sql, read=read, write="asql")[0], write=read)[0],
        read,
    )
    (bracket,) = sqlglot.parse_one(
        asql.transpile(back, write=read)[0], read=read
    ).find_all(exp.Bracket)
    assert bracket.expressions[0].to_py() - bracket.index_offset == (
        0 if read != "bigquery" else 1
    )


# Queries ASQL refuses, with a code: written as JSON and read back, they
# are refused the same way, never read as a query that compiles.
_REFUSED_AFTER_THE_JSON = [
    (
        "exclude_after_cte_over_join",
        "WITH x AS (SELECT a, c FROM t) SELECT * EXCLUDE (a) FROM x JOIN u ON u.id = x.c",
    ),
    (
        "exclude_after_grouped_cte_over_left_join",
        "WITH x AS (SELECT a, c FROM t GROUP BY a, c HAVING COUNT(*) > 1) "
        "SELECT * EXCLUDE (a) FROM x LEFT JOIN u ON u.id = x.c",
    ),
    ("exclude_over_left_join", "SELECT * EXCLUDE (a) FROM t LEFT JOIN u ON u.id = t.a"),
]


# ASQL's own nodes (`asql/expressions.py`): every class there, built on a
# column and on a parenthesised expression and printed by its spelling. A
# class added to that module is a case here without being named.
_NOT_AN_EXPRESSION = {
    own.Definition: "a statement of `def` lines, not a part of a query",
    own.Spine: "a `group by` key only; `spine_*` cases above",
}


def _own_nodes() -> list[tuple[str, exp.Expr]]:
    classes = [
        node
        for _, node in inspect.getmembers(own, inspect.isclass)
        if node.__module__ == own.__name__
        and issubclass(node, exp.Expression)
        and node not in _NOT_AN_EXPRESSION
        and not any(sub.__module__ == own.__name__ for sub in node.__subclasses__())
    ]
    texts = {
        name: sqlglot.parse_one(text, read=ASQL)
        for name, text in (("column", "a"), ("expression", "(a || b)"))
    }
    return [
        (
            f"own_{node.__name__}_on_{name}",
            node(
                **{
                    arg: text.copy()
                    if arg == "this"
                    else [exp.Literal.number(3)]
                    if arg == "expressions"
                    else exp.Literal.number(3)
                    for arg in node.arg_types
                }
            ),
        )
        for node in classes
        for name, text in texts.items()
    ]


_OWN_NODES = _own_nodes()
CASES += [
    (name, f"from t select {node.sql(dialect=ASQL)} as x") for name, node in _OWN_NODES
]


@pytest.mark.parametrize(("name", "node"), _OWN_NODES, ids=[n for n, _ in _OWN_NODES])
def test_an_asql_node_is_read_back_as_itself(name: str, node: exp.Expr) -> None:
    """The spelling of each of ASQL's nodes is read as that node again: from
    the text, from the text ASQL writes, and from the text the JSON gives."""
    query = f"from t select {node.sql(dialect=ASQL)} as x"
    (written,) = asql.transpile(query, write="asql")
    (visual,) = sqlglot.transpile(query, read="asql", write="visual_asql")
    assert "raw" not in visual, visual
    for text in (query, written, json_to_asql(json.loads(visual))):
        (tree,) = sqlglot.parse(text, read=ASQL)
        assert tree is not None
        assert node in list(tree.find_all(type(node))), text


def _through_the_json(query: str, read: str) -> list[str]:
    # Read as ASQL, the writer compiles it, and refuses it there.
    (visual,) = sqlglot.transpile(query, read=read, write="visual_asql")
    return asql.transpile(json_to_asql(json.loads(visual)))


@pytest.mark.parametrize("read", ["duckdb", "asql"])
@pytest.mark.parametrize(
    ("name", "query"),
    _REFUSED_AFTER_THE_JSON,
    ids=[c[0] for c in _REFUSED_AFTER_THE_JSON],
)
def test_a_refused_query_is_refused_after_the_json(
    name: str, query: str, read: str
) -> None:
    with pytest.raises(ASQLError) as compiled:
        asql.transpile(query)
    with pytest.raises(ASQLError) as again:
        _through_the_json(query, read)
    assert again.value.code == compiled.value.code == "ERR-STAR-COLUMN-NEEDS-TABLE"


# The 42 playground examples (the audit found 19 changed meaning and 5 failed).
# A function whose builder depends on the target (`targets=`).
CASES += [
    ("day_of_week_call", "from t select day_of_week(d) as dow"),
    ("day_of_week_spoken", "from t select day of week d as dow"),
    ("day_of_week_group", "from t group by day_of_week(d) (# as n)"),
]

# The steps after a stage closed over an ORDER BY read its rows in that
# order: by the name the stage's rows have the key under, also one a
# `select` gave it (`x as k`) where another column took its own (`-x as x`).
# The steps print as the stage and what reads it, and read back the same.
CARRIED_ORDER = [
    ("carried_order_where", "from t order by x limit 2 where y > 1"),
    ("carried_order_extend", "from t order by x limit 2 extend y * 2 as z"),
    ("carried_order_select", "from t order by x limit 2 select x, y"),
    (
        "carried_order_chain",
        "from t order by -x limit 3 where y > 1 limit 2 where y < 9",
    ),
    (
        "carried_renamed_where",
        "from t order by x select x as k, -x as x, y limit 2 where y > 1",
    ),
    (
        "carried_renamed_extend",
        "from t order by x select x as k, -x as x, y limit 2 extend y * 2 as z",
    ),
    (
        "carried_renamed_select",
        "from t order by x select x as k, -x as x, y limit 2 select y",
    ),
    (
        "carried_renamed_chain",
        "from t order by x select x as k, -x as x, y limit 3 extend y * 2 as z where z > 1 limit 2",
    ),
    # A stage the user names, read on in the order of its rows.
    ("carried_stash", "from t order by x limit 3 stash as s where y > 1"),
    (
        "carried_stash_renamed",
        "from t order by x select x as k, -x as x, y limit 3 stash as s where y > 1",
    ),
    (
        "carried_stash_after_steps",
        "from t order by x select x as k, -x as x, y limit 3 extend y * 2 as z "
        "stash as s where z > 1 limit 2",
    ),
    (
        "carried_stash_read_again",
        "from t order by x limit 3 stash as s\n\nfrom s where y > 1",
    ),
]
CASES += CARRIED_ORDER

# Where the writers have to say an order in so many words.
CASES += [
    # A WITH RECURSIVE is printed in SQL's shape, where no pipeline goes on
    # from a stage: the order a stage is read in is written out.
    (
        "carried_order_recursive",
        "from t recurse(parent_id) order by x limit 3 extend y * 2 as z",
    ),
    # Raw SQL whose ORDER BY was written before the projection that shadows
    # its key reads the input column, not the alias.
    (
        "order_before_a_shadowing_alias_in_a_subquery",
        "from (from t order by x select -x as x, y limit 3) s select y",
    ),
    # An `order by` written before an `extend` is printed before it.
    ("order_before_extend", "from t order by -y, x extend x + 100 as z"),
    # SQL runs QUALIFY before DISTINCT: printed `qualify ... distinct`.
    (
        "qualify_then_distinct",
        "from t qualify row_number() over (partition by y order by x) = 1 distinct",
    ),
    # A position sorted by descending is `2 desc`, never `-2`.
    ("positional_descending", "from t order by 2 desc, 1"),
    # A `with recursive` whose stage is read in the order of a key a
    # `select` renamed.
    (
        "carried_renamed_recursive",
        "from t recurse(parent_id) order by x select x as k, -x as x, y limit 3 where y > 0",
    ),
    # A stage read in order inside a subquery, which the JSON carries as
    # SQL text: the ORDER BY written there too.
    (
        "carried_order_in_a_scalar_subquery",
        "from t select y, (from t as t2 order by x limit 9 where y > 0 select y "
        "limit 1) as first_y limit 1",
    ),
    (
        "carried_order_in_a_from_subquery",
        "from (from t order by x limit 9 where y > 0) s limit 3",
    ),
    # `stash as s` of rows sorted by a key a `select` renamed, read by name.
    (
        "carried_stash_renamed_qualified",
        "from t order by x select x as k, -x as x, y limit 3 stash as s where s.y > 0",
    ),
    (
        "carried_stash_renamed_joined",
        "from t order by x select x as k, -x as x, y limit 3 stash as s & u on s.y = u.y",
    ),
    # A `distinct on` that keeps the first row of a stage read in order.
    (
        "carried_order_distinct_on",
        "from t order by x limit 4 where y > 1 distinct on (z) group by z (# as n)",
    ),
    # A position on a column auto-alias names.
    ("carried_position_unnamed", "from t select upper(y), x order by 1 desc select x"),
]

CASES += [
    (f"playground:{category}:{title}", query)
    for category, title, query in get_all_examples_flat()
]

# Every runnable example in the docs (` ```asql-play ` blocks).
_DOCS_DIR = Path(__file__).resolve().parent.parent / "docs"
CASES += [
    (f"docs:{path.relative_to(_DOCS_DIR)}#{index}", block.strip())
    for path in sorted(_DOCS_DIR.rglob("*.md"))
    for index, block in enumerate(
        re.findall(r"```asql-play\n(.*?)```", path.read_text(), re.S), start=1
    )
]

# Docs examples that rely on the playground schema (join inference, column
# operators) are parsed with it on both sides of the round trip.
_SCHEMA = Schema.from_dict(
    {"tables": {t: {"columns": cols} for t, cols in PLAYGROUND_SCHEMA.items()}}
)


_ALIAS_CTE = re.compile(r"_alias\d+_(\d+)")


def _cosmetic(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.Paren):
        return node.this
    if isinstance(node, exp.Identifier) and _ALIAS_CTE.fullmatch(node.this):
        # alias_reuse numbers its CTEs from a process-global counter
        return exp.Identifier(this=_ALIAS_CTE.sub(r"_alias_\1", node.this))
    if isinstance(node, exp.Star) and node.args.get("except_"):
        # EXCLUDE (a, b) is a set
        node.set("except_", sorted(node.args["except_"], key=lambda c: c.sql()))
    if (
        isinstance(node, exp.Not)
        and isinstance(node.this, exp.Is)
        and isinstance(node.this.expression, exp.Null)
    ):
        # NOT a IS NULL  ≡  a IS NOT NULL
        inner = node.this
        return exp.Is(this=inner.this, expression=exp.Null(), negate=True)
    if (
        isinstance(node, exp.Join)
        and not node.args.get("kind")
        and not (node.args.get("side"))
    ):
        node.set("kind", "INNER")  # JOIN  ≡  INNER JOIN
    options = node.args.get("limit_options") if isinstance(node, exp.Fetch) else None
    if isinstance(node, exp.Fetch) and not (
        options and (options.args.get("percent") or options.args.get("with_ties"))
    ):
        # FETCH FIRST n ROWS ONLY  ≡  LIMIT n
        return exp.Limit(expression=node.args.get("count"))
    return node


def _normalize(sql: str, dialect: str) -> exp.Expr:
    """Parse SQL and drop everything that carries no meaning."""
    tree = sqlglot.parse_one(sql, read=dialect)
    tree = tree.transform(_cosmetic)
    for select in tree.find_all(exp.Select):
        # USING (id) with every column qualified  ≡  ON a.id = b.id, which
        # is how ASQL writes it.
        using_to_on(select)
    for node in tree.walk():
        node.comments = None
    return tree


def _needs_schema(query: str) -> bool:
    try:
        sqlglot.parse(query, read="asql")
    except ASQLResolutionError:
        return True
    return False


def _settings(schema: Schema | None) -> dict:
    # What the docs build compiles examples with (docs/macros.py).
    return {"schema": schema, "infer_join_keys": True} if schema else {}


def _visual(query: str, schema: Schema | None = None) -> list[list[dict]]:
    read = ASQL(**_settings(schema)) if schema else "asql"
    return [
        json.loads(js)
        for js in sqlglot.transpile(query, read=read, write="visual_asql")
    ]


# Docs examples whose *original* compilation is already wrong, so there is no
# correct output to round-trip to. Each is a parser bug tracked separately.
_KNOWN_BROKEN: dict[str, str] = {}


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(("name", "query"), CASES, ids=[c[0] for c in CASES])
def test_round_trip_preserves_meaning(name: str, query: str, dialect: str) -> None:
    for marker, reason in _KNOWN_BROKEN.items():
        if marker in query:
            pytest.xfail(reason)
    schema = _SCHEMA if _needs_schema(query) else None
    pipelines_per_statement = _visual(query, schema)

    try:
        expected = asql.transpile(query, write=dialect, **_settings(schema))
    except ASQLDialectError:
        # e.g. column operators without a schema on dialects lacking EXCLUDE:
        # the round trip must fail the same way, not silently succeed.
        assert len(pipelines_per_statement) == 1
        back = json_to_asql(pipelines_per_statement[0])
        with pytest.raises(ASQLDialectError):
            asql.transpile(back, write=dialect, **_settings(schema))
        return

    assert len(pipelines_per_statement) == len(expected)
    for pipelines, expected_sql in zip(pipelines_per_statement, expected, strict=True):
        if not pipelines:
            # an empty statement (a `;` followed only by comments)
            assert sqlglot.parse(expected_sql, read=dialect) in ([], [None])
            continue
        back = json_to_asql(pipelines)
        # A stage the compiler closed is never a name in the text.
        assert "__tmp" in query or "__tmp" not in back, back
        actual_sql = asql.transpile(back, write=dialect, **_settings(schema))[0]
        want = _normalize(expected_sql, dialect)
        got = _normalize(actual_sql, dialect)
        assert got == want, (
            f"\n--- original ASQL ---\n{query}"
            f"\n--- regenerated ASQL ---\n{back}"
            f"\n--- expected {dialect} ---\n{want.sql(dialect)}"
            f"\n--- got {dialect} ---\n{got.sql(dialect)}"
        )


@pytest.mark.parametrize(("name", "query"), CASES, ids=[c[0] for c in CASES])
def test_unsupported_nodes_are_explicit(name: str, query: str) -> None:
    """Anything the visual form can't model is a `raw` node holding ASQL text."""

    def walk(node: object) -> None:
        if isinstance(node, dict):
            assert node.get("type") != "unknown", node
            if node.get("type") == "raw":
                assert isinstance(node.get("asql"), str) and node["asql"].strip()
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for pipelines in _visual(query, _SCHEMA if _needs_schema(query) else None):
        walk(pipelines)
        for pipeline in pipelines:
            assert pipeline["from"].get("table") or pipeline["from"].get("raw"), (
                pipeline
            )
            assert "error" not in pipeline["from"], pipeline


_STAR_REPLACE = [
    "SELECT * REPLACE (a + 1 AS a) FROM t",
    "SELECT * REPLACE (a + 1 AS a) FROM t WHERE b",
    "SELECT * EXCLUDE (x) REPLACE (a + 1 AS a), 2 AS k FROM t",
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", _STAR_REPLACE)
def test_sql_star_replace_is_kept_in_the_select(sql: str, dialect: str) -> None:
    """`SELECT * REPLACE (...)` read from SQL is one `select`, with the star
    and its modifier as they are: in the ASQL text and through the JSON."""
    (text,) = sqlglot.transpile(sql, read="duckdb", write="asql")
    (js,) = sqlglot.transpile(sql, read="duckdb", write="visual_asql")
    pipelines = json.loads(js)
    assert [t["type"] for t in pipelines[0]["transforms"]][-1] == "select"
    assert "raw" not in js
    (expected,) = sqlglot.transpile(sql, read="duckdb", write=dialect)
    want = _normalize(expected, dialect)
    for back in (text, json_to_asql(pipelines)):
        if dialect == "postgres":
            # No `* REPLACE` there, and no schema to list the columns from.
            with pytest.raises(ASQLDialectError):
                asql.transpile(back, write=dialect)
            continue
        (actual,) = asql.transpile(back, write=dialect)
        assert _normalize(actual, dialect) == want, back


# What the user wrote must come back as written, not as what it expanded to:
# (case name, text the regenerated ASQL has, text it must not have).
_SPELLED = [
    ("call_under_contains", "slugify(name) contains '1'", "REGEXP_REPLACE"),
    ("call_under_starts_with", "slugify(name) starts with 'a'", "REGEXP_REPLACE"),
    ("call_under_ends_with", "slugify(name)", "REGEXP_REPLACE"),
    ("days_since_under_contains", "days_since(d) contains '1'", "DATEDIFF"),
    ("def_call_under_contains", "f(a) contains '1'", "a * 2"),
    ("def_call_under_starts_with", "f(a) starts with '1'", "a * 2"),
    ("def_call_under_starts_with", "f(b) ends with '0'", "b * 2"),
    ("def_around_over_shorthand", "same(running_sum(x) over cohort)", "COALESCE"),
    ("over_shorthand_on_a_call", "running_sum(x) over cohort", "COALESCE"),
    ("def_body_nested_calls", "f(d) as m, days_since(d) as s", "REGEXP_REPLACE"),
    ("arg_min_before_over", "arg_min(id, d) over", "FIRST_VALUE"),
    ("arg_min_before_over", "arg_max(id, d) over", "FIRST_VALUE"),
]


@pytest.mark.parametrize(("name", "written", "expansion"), _SPELLED)
def test_calls_come_back_as_written(name: str, written: str, expansion: str) -> None:
    query = dict(CASES)[name]
    (pipelines,) = _visual(query)
    back = json_to_asql(pipelines)
    assert written.lower() in back.lower(), back
    assert expansion.lower() not in back.lower(), back


# --- steps -----------------------------------------------------------------
#
# A step is written back by its registration, from its operands.

# (name, query, the step as the regenerated ASQL must have it)
_STEPS = [
    ("sample_n", "from orders where amount > 1 sample 5", "sample 5"),
    ("sample_percent", "from orders sample 10%", "sample 10%"),
    ("sample_per", "from orders sample 3 per region", "sample 3 per region"),
    ("explode", "from posts explode tags as tag", "explode tags as tag"),
    (
        "explode_after_join",
        "from posts & authors on posts.author_id = authors.id explode tags as tag",
        "explode tags as tag",
    ),
    (
        "extend",
        "from orders extend amount * 2 as double",
        "extend amount * 2 as double",
    ),
    (
        "extend_stashed",
        "from orders extend amount * 2 as double stash as doubled where double > 3",
        "extend amount * 2 as double",
    ),
    ("rename", "from users rename id as user_id", "rename id as user_id"),
    ("replace", "from users replace email with lower(email)", "replace email with"),
    ("except", "from users except password", "except password"),
    (
        "per_first",
        "from orders per customer_id first by -created_at, -id",
        "per customer_id first by -created_at, -id",
    ),
    (
        "per_last",
        "from orders per customer_id last by created_at",
        "per customer_id last by created_at",
    ),
    (
        "per_number",
        "from orders per customer_id number by -created_at as nth where nth < 3",
        "per customer_id number by -created_at as nth",
    ),
    (
        "per_dense_rank",
        "from orders per region dense rank by -amount",
        "per region dense rank by -amount",
    ),
    (
        "number_by",
        "from orders number by -amount as position",
        "number by -amount as position",
    ),
    ("rank_by", "from orders rank by -amount", "rank by -amount"),
    (
        "dense_rank_by",
        "from orders dense rank by -amount as r",
        "dense rank by -amount as r",
    ),
    (
        "deduplicate",
        "from events deduplicate by user_id, kind order by -created_at",
        "deduplicate by user_id, kind order by -created_at",
    ),
    (
        "pivot_grouped",
        "from sales pivot sum(amount) by channel values ('web', 'store') "
        "group by region",
        "pivot sum(amount) by channel values",
    ),
    (
        "unpivot",
        "from q unpivot q1, q2 into quarter, value",
        "unpivot q1, q2 into quarter, value",
    ),
    ("second_limit", "from orders order by -amount limit 3 limit 2", "limit 2"),
]


def _written(text: str) -> str:
    """ASQL text without what a writer is free to choose: case, the blanks
    of a line break, the kind of quote, how descending is spelled."""
    text = " ".join(text.lower().replace('"', "'").split())
    return re.sub(r"(\w+) desc\b", r"-\1", text)


def _assert_same_sql(
    written: str, query: str, plugins: list[asql.Plugin] | None = None
) -> None:
    """`written` compiles to what `query` does, on every dialect that has
    the query at all (`except` without a schema is not Postgres's to say)."""
    compiled = 0
    for dialect in DIALECTS:
        try:
            (expected,) = asql.transpile(query, write=dialect, plugins=plugins)
        except ASQLDialectError:
            continue
        (got,) = asql.transpile(written, write=dialect, plugins=plugins)
        assert _normalize(got, dialect) == _normalize(expected, dialect), written
        compiled += 1
    assert compiled, query


@pytest.mark.parametrize(("name", "query", "step"), _STEPS, ids=[s[0] for s in _STEPS])
class TestStepsComeBackAsWritten:
    def test_through_the_visual_json(self, name: str, query: str, step: str) -> None:
        (pipelines,) = _visual(query)
        back = json_to_asql(pipelines)
        assert step in _written(back), back
        _assert_same_sql(back, query)

    def test_as_asql_text(self, name: str, query: str, step: str) -> None:
        (text,) = asql.transpile(query, write="asql")
        assert step in _written(text), text
        _assert_same_sql(text, query)

    def test_the_json_has_no_raw_pipeline(
        self, name: str, query: str, step: str
    ) -> None:
        # A step the form has no transform for is a `raw` transform in its
        # pipeline, not the whole pipeline as text.
        (pipelines,) = _visual(query)
        assert not any(pipeline.get("raw") for pipeline in pipelines), pipelines


def _plugin_steps() -> asql.Plugin:
    """Three ways a plugin's step is written back."""
    plugin = asql.Plugin("roundtrip")

    # 1. A shape: parsing, printing and the JSON from one description.
    @plugin.step("top", shape="<n:number> by <key:ordering>", writes=("order", "limit"))
    def top(lowering, query, operands):
        return query.order_by(*operands.key, copy=False).limit(operands.n, copy=False)

    # 2. A `parse` half that returns a record, and a `print` of it.
    def read_recent(p):
        days = p.expect(p._parse_number(), "a number of days", after="recent")
        return asql.Operands(days=days)

    @plugin.step(
        "recent",
        parse=read_recent,
        print=lambda operands, w: f"recent {w.sql(operands.days)}",
        writes=("where",),
    )
    def recent(lowering, query, operands):
        cutoff = exp.Interval(
            this=exp.Literal.string(operands.days.name), unit=exp.var("DAY")
        )
        since = exp.Sub(this=exp.CurrentDate(), expression=cutoff)
        return query.where(exp.column("created_at") >= since, copy=False)

    # 3. Nothing: the step is written as the text it was parsed from.
    @plugin.step(
        "newest",
        parse=lambda p: p.expect(p._parse_column(), "a column", after="newest"),
        writes=("order",),
    )
    def newest(lowering, query, key):
        return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

    return plugin


_PLUGIN_STEPS = [
    ("shape", "from orders where amount > 1 top 5 by -revenue, id", "top 5 by"),
    ("shape_then_select", "from orders top 3 by amount select id, amount", "top 3 by"),
    ("hooks", "from orders recent 7 select id", "recent 7"),
    (
        "no_hooks",
        "from orders where amount > 1 newest created_at limit 3",
        "newest created_at",
    ),
    (
        "all_three",
        "from orders recent 30 newest created_at stash as fresh top 2 by -amount",
        "top 2 by",
    ),
]


@pytest.mark.parametrize(
    ("name", "query", "step"), _PLUGIN_STEPS, ids=[s[0] for s in _PLUGIN_STEPS]
)
class TestAPluginStepRoundTrips:
    plugin = _plugin_steps()

    def test_asql_to_json_to_asql_is_the_same_sql(
        self, name: str, query: str, step: str
    ) -> None:
        registry = ASQL.with_plugins([self.plugin]).REGISTRY
        (js,) = asql.transpile(query, write="visual_asql", plugins=[self.plugin])
        back = json_to_asql(json.loads(js), registry)
        assert step in _written(back), back
        _assert_same_sql(back, query, [self.plugin])
        # And read as the visual dialect reads it.
        assert asql.transpile(
            js, read="visual_asql", write="duckdb", plugins=[self.plugin]
        ) == asql.transpile(back, write="duckdb", plugins=[self.plugin])

    def test_asql_to_asql_text_is_the_same_sql(
        self, name: str, query: str, step: str
    ) -> None:
        (text,) = asql.transpile(query, write="asql", plugins=[self.plugin])
        assert step in _written(text), text
        _assert_same_sql(text, query, [self.plugin])


def test_a_plugin_transform_is_structured_in_the_json() -> None:
    plugin = _plugin_steps()
    (js,) = asql.transpile(
        "from orders recent 7 top 5 by -revenue select id newest id",
        write="visual_asql",
        plugins=[plugin],
    )
    transforms = [
        {k: v for k, v in transform.items() if k not in ("id", "output_columns")}
        for pipeline in json.loads(js)
        for transform in pipeline["transforms"]
    ]
    assert transforms[0] == {"type": "recent", "days": "7"}
    assert transforms[1] == {
        "type": "top",
        "n": "5",
        "key": [{"expression": "revenue", "direction": "desc"}],
    }
    # No hook and no shape: the text, in a raw transform.
    assert transforms[-1] == {"type": "raw", "asql": "newest id"}
