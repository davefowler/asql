# ASQL errors and warnings

```text
error[ERR-CODE]: what is wrong, with the names from the query
  Fix: what to write instead
  At: line 3, column 31
  Docs: https://analyticsql.com/reference/errors.html#err-code
```

An error stops the compile: there is no SQL. A warning comes with the SQL.
With `--json` the same content is data: `diagnostics` holds the warnings and
`diagnostic` the error, each with `code`, `message`, `fix` and `span`. In the
messages below, `{name}` stands for a name from the query.

Most errors have no code yet. Those are one-line messages ending in
`Line N, Col: M`; the message says what was expected at that place.

A warning can be silenced for one query with
`SET ignore_diagnostics = 'WARN-CODE';` as its first line. An error cannot.

## Errors

### ERR-ALIAS-NOT-REUSABLE

An alias is reused where its expression cannot be repeated. ASQL lets a select refer to an alias defined earlier in the same select, and compiles the reference by repeating the aliased expression. That is not possible when repeating it changes the result, as for `random()`, or is not valid SQL, as for a window function inside another window function or an aggregate.

- Message: Cannot reuse the alias '{alias}' in `{expression}`: {reason}
- Fix: Move the expressions that use '{alias}' into a following stage, for example `select *, <expression> as <name>`.

### ERR-ATTRIBUTE-AMBIGUOUS

An attribute is declared on several models. `buyer.country` is read from the one model whose grain is the relationship's entity and that declares the attribute. With two such models the values could differ, and ASQL does not pick one.

- Message: Attribute "{attribute}" of entity "{entity}" is declared on several models ({owners})
- Fix: Keep it on one model in the graph.

### ERR-ATTRIBUTE-GRAIN-NOT-UNIQUE

An attribute lives on a model with a compound grain. Reading an attribute joins the model that declares it. The join is safe when that model has one row per entity. A model with one row per entity and date, for example, would repeat the querying model's rows once per date.

- Message: Attribute "{attribute}" of entity "{entity}" is only declared on model "{owner}", whose grain ({grain}) does not make the join many-to-one
- Fix: Declare the attribute on a model whose grain is {entity} alone; point-in-time joins are not supported yet.

### ERR-ATTRIBUTE-NOT-FOUND

A relationship has no attribute of that name. `relationship.name` in a query over a graph model is an attribute of the relationship's entity, declared on the model whose grain is that entity. The name is not among them: a typo, or a column of the model that the graph does not expose as an attribute.

- Message: Relationship "{relationship}" (entity "{entity}") has no attribute "{attribute}"
- Fix: Use one of the attributes the graph declares for {entity}: {available}.

### ERR-BUCKET-LABEL-COUNT

`bucket` has a different number of labels than ranges. The boundaries `[0, 60, 100]` make two ranges, 0 to 60 and 60 to 100, and each label names one of them in order. With more or fewer labels ASQL cannot tell which range a label is for.

- Message: bucket: {boundaries} boundaries make {ranges} ranges, but {labels} labels were given
- Fix: Give {ranges} labels, one per range, or leave the labels out.

### ERR-BUCKET-USAGE

`bucket` called without usable boundaries. `bucket` compiles to a CASE with one branch per range, so the ranges have to be known when the query is compiled: a literal list of at least two boundaries, or `start`, `end` and a positive `width` to generate them from.

- Message: bucket takes a value and its boundaries, and {problem}
- Fix: Write bucket(amount, [0, 100, 1000]), optionally with one label per range, or bucket(amount, start=0, end=100, width=10).

### ERR-COUNT-ENTITY-AMBIGUOUS

`# table` could count more than one key. `# users` counts distinct users by the column of the query that identifies one. When `users` is in the query under two aliases, or two columns reference it (a buyer and a seller), each gives a different count.

- Message: Ambiguous '# {entity}': {reason}
- Fix: Use `#(distinct <column>)` to name the key explicitly.

### ERR-COUNT-ENTITY-NO-KEY

`# table` has no key to count. `# users` counts distinct users by the table's primary key when the table is in the query, and otherwise by a column of the query that references it, found from the schema's relationships or the `<table>_id` naming convention. This error means the schema gives none of them.

- Message: Cannot resolve '# {entity}': {reason}
- Fix: Use `#(distinct <column>)` to name the key explicitly.

### ERR-COUNT-ENTITY-UNKNOWN

`# name` names neither a column nor a table. `# orders` counts orders: the rows with an `orders` column when a table of the query has one, the distinct keys of the `orders` table otherwise. The schema lists every table of this query, and the name is in none of them and is not a table, so it is most likely a typo.

- Message: Cannot resolve '# {name}': it is neither a column of the query tables ({tables}) nor a schema table
- Fix: Use `#(col)` to count a column or `#(distinct col)` to count distinct values.

### ERR-DATE-UNIT-COMPARED-WITH-NUMBER

A date truncation compared with a number. In ASQL `month(created_at)` is the first day of the month, not the number 1 to 12, so that grouping by it keeps the year. Comparing it with a number is a type error in some databases and silently false in others.

- Message: {unit}({column}) truncates to the start of the {unit} (a date), so it cannot be compared with the number {number}
- Fix: Use extract({unit} from {column}) for the {unit} number, or compare {column} against a date range.

### ERR-FANOUT-COLUMN-UNDECIDED

An unqualified column decides whether a join inflates an aggregate. The schema says the join repeats one table's rows, and the query has a SUM, COUNT or AVG. Whether that aggregate is inflated depends on which table its columns come from, and so does the rewrite that protects it. An unqualified name that the schema places in neither table, or in both, leaves that open, and ASQL does not guess.

- Message: Fanout: cannot tell which table `{column}` belongs to ({where}), and the join between {one} and {many} repeats {one} rows, so the answer decides which aggregates are inflated
- Fix: Please qualify it (`<table>.{column}`) or list the tables' columns in the schema. Write `SET fanout_protection = false;` before the query to keep the joined-row result.

### ERR-FANOUT-UNPROTECTED

A join would inflate an aggregate. The schema says one row of a table matches many rows of the table it is joined to, so the join repeats the first table's rows, and a SUM, COUNT or AVG over them counts each one several times. ASQL normally rewrites such a query so the many side is aggregated before the join. This error means the rewrite does not apply to this query's shape, and compiling it as written would return a number that is too large. MIN, MAX and DISTINCT aggregates are not affected by repeated rows and never raise it.

- Message: Fanout: {aggregate} would count each {tables} row once per matching {many} row ({many}.{fk_column} references {one}), and the query cannot be rewritten to prevent it: {reason}
- Fix: {advice} Write `SET fanout_protection = false;` before the query to keep the joined-row result.

### ERR-JOIN-AMBIGUOUS-LEFT

A join could attach to more than one earlier table. In `from a & b & c` the new table is joined to the previous one when the schema relates them. When it does not, the earlier tables are tried; if two of them qualify, ASQL does not pick one, because the two joins return different rows.

- Message: Cannot tell which table '{table}' joins to: the schema relates it to more than one table already in the query
- Fix: Write the condition, {options}.

### ERR-JOIN-AMBIGUOUS-RELATIONSHIP

Two tables are related in more than one way. The schema declares several relationships between the same two tables, such as a buyer and a seller that both reference users. Each gives a different join, so ASQL asks which one is meant instead of taking the first.

- Message: Tables "{from_table}" and "{to_table}" are related several ways ({names})
- Fix: Write the join condition with on, naming the key to follow: `on {from_table}.<key> = {to_table}.<key>`.

### ERR-JOIN-KEY-NOT-FOUND

The `on <column>` shorthand names a key ASQL cannot place. `& users on user_id` is short for an equality between a foreign key and the key it references. ASQL completes it from a relationship in the schema, from the tables' column lists, or, when `infer_join_keys` is on, from the `<table>_id` naming convention. This error means none of them says which column of the other table the key matches.

- Message: Cannot expand `on {column}` to join '{left}' to '{right}': no schema relationship or column metadata identifies the key, and the column name does not match exactly one of the two tables
- Fix: Write the full condition, e.g. `on {left}.{column} = {right}.id`, provide a schema, or enable `infer_join_keys` (`SET infer_join_keys = true`) to use the `<table>_id` naming convention.

### ERR-JOIN-NO-RELATIONSHIP

A join has no condition and the schema has no relationship. A join written without `on` takes its condition from a relationship declared in the schema. Guessing the key from column names is off by default, because a wrong guess compiles to a query that runs and returns the wrong rows.

- Message: Cannot infer how to join '{left}' to '{right}': no `on` clause, and no relationship between the tables in the schema
- Fix: Add one, e.g. `join {right} on {example}`, or define the relationship in your schema. To guess keys from the `<table>_id` naming convention instead, enable `infer_join_keys` (`SET infer_join_keys = true`). For a cartesian product use `* {right}`.

### ERR-JOIN-OUTER-AFTER-WHERE

A right or full join follows a `where` that follows other joins. A `where` before a right or full join filters the left side before the join, so that the rows the join adds for unmatched right-side rows are kept. With one table on the left ASQL moves the filter into a subquery. With joins already on the left there is no single source to move it into, and leaving it in the outer WHERE would drop the unmatched rows.

- Message: A {kind} join after a `where` that follows earlier joins is ambiguous: the filter would apply after the earlier joins, but a right/full join needs the filtered result first
- Fix: Name the filtered result in its own stage with `stash as`, then join to it.

### ERR-JOIN-SOURCE-NEEDS-ALIAS

Join to a FROM subquery that has no alias. A join without `on`, or with the `on <column>` shorthand, is completed from the tables already in the query. When the only one is a subquery without an alias there is no name to look up in the schema or to qualify the key with.

- Message: Cannot infer the join condition for '{table}': the FROM subquery has no alias
- Fix: Alias it, e.g. `from (from orders ...) as o & {table} on ...`, or write the full condition.

### ERR-JOIN-SUBQUERY-NEEDS-ON

A joined subquery has no condition. ASQL infers a join condition from the schema's relationships or from column names, and both are known per table. A subquery is not a table of the schema, so a join to one has to say how its rows match.

- Message: Cannot infer the join condition for a subquery: it has no `on`
- Fix: Write the condition, e.g. `& (from users ...) as u on u.id = orders.user_id`.

### ERR-METRIC-IN-WHERE

A metric is used in a `where` before the grouping. A `where` before `group by` filters rows one at a time, and a metric has a value only for a group of rows. A `where` written after the group by block filters the groups.

- Message: Metric "{metric}" is an aggregate and cannot be used in a where before group by
- Fix: Filter after the group by block, where {metric} has a value.

### ERR-METRIC-JOIN-NEEDS-GROUP-BY

A metric over a join without a protected `group by`. With a join in the query, ASQL has to show that the join does not repeat the rows a metric aggregates. It does that for a grouped select, where fanout protection can aggregate the many side first. Without a `group by`, or with `fanout_protection` off, nothing checks the join.

- Message: Metrics over a join need a group by with fanout protection on, so the join cannot multiply the metric's rows; {metrics} has neither
- Fix: Aggregate the metric in its own step and join the result instead, or add a `group by` and leave `fanout_protection` on.

### ERR-METRIC-UNSAFE-JOIN

A metric is computed over a join that can add or repeat rows. A metric is an aggregate over its model's rows. A join that repeats those rows, or an outer join that adds rows with no match, changes what the aggregate sees, and the metric would no longer mean what the graph defines.

- Message: Metrics {metrics} cannot be computed over the join to {joins}: ASQL can only prove a join safe when it follows a declared many-to-one relationship or fanout protection rewrites it, and the join adds no unmatched rows
- Fix: Aggregate the metric in its own step and join the result instead.

### ERR-METRIC-WRONG-MODEL

A metric is queried from a model that does not define it. A metric's expression aggregates columns of the model it is declared on. From another model those columns do not exist, and joining the models to reach them could repeat rows.

- Message: Metric "{metric}" is defined on model "{metric_model}", not "{model}"
- Fix: Query it from {metric_model}: `from {metric_model} ...`.

### ERR-NOW-ARGUMENTS

`now()` called with arguments. `now()` is the current timestamp. Some databases accept a precision or a time zone as an argument; ASQL has one spelling that compiles the same way for every target.

- Message: now() takes no arguments, and was given {arguments}
- Fix: Write `now()`; for a moment in the past write `7 days ago`.

### ERR-ORDER-POSITION-OUT-OF-RANGE

`order by <number>` names a column the query does not have. `order by 2` sorts by the second selected column. A window function that takes its ordering from the query needs the expression behind that position, and there is none when the number is larger than the select list.

- Message: `order by {position}`: the query has no column {position}; it selects {count}
- Fix: Order by a position from 1 to {count}, or by the column's name.

### ERR-PIVOT-GROUP-KEY-NOT-COLUMN

`group by` after `pivot` has a key that is not a plain column. A `group by` after a pivot names the columns that stay as rows; ASQL compiles it by selecting those columns into the pivot's source. An expression has no column in that source to select.

- Message: pivot ... group by only accepts plain key columns; got {keys}
- Fix: Compute the expression under a name in a step before the pivot, and group by that name.

### ERR-PIVOT-GROUP-WITH-AGGREGATES

`group by` after `pivot` has its own aggregates or select list. In `pivot sum(amount) by status ... group by region` the pivot computes one value per region and status. A second set of aggregates on the same `group by` would have to be computed over the pivoted rows, which is a different query.

- Message: pivot ... group by cannot be combined with an aggregate block or select list; the pivot's aggregate already defines the values
- Fix: Write the keys alone, `pivot ... group by region`, and aggregate further in a following step.

### ERR-RECURSE-AFTER-STEP

`recurse` follows a step it cannot carry into the recursion. `recurse` compiles to a recursive CTE: the rows the `where` picks, then the table read again for each level below them. A join, a `group by`, a `select` or an `order by` written before it applies to the starting rows only and has no place in the levels that follow, so ASQL refuses it instead of dropping it.

- Message: recurse walks one table from the rows a `where` picks; {problem} before it would be lost
- Fix: Either {move} (`from employees where id = 1 recurse(manager_id) ...`), or name the rows so far with `stash as` and recurse over that name.

### ERR-RECURSE-NEEDS-TABLE

`recurse` over something that is not a named table. Each level of the recursion joins the table to the rows found so far, so the recursive CTE names the table more than once. A subquery, a sample or a pivot has no name to repeat, and repeating its text would evaluate it again with possibly different rows.

- Message: recurse needs a table to walk, not a subquery, a sampled or a pivoted table
- Fix: Name it first with `stash as` (`from (...) stash as nodes from nodes where id = 1 recurse(parent_id)`).

### ERR-RELATIONSHIP-ALIAS-CLASH

A table alias has the name of a relationship. `buyer.country` reads the `country` attribute through the `buyer` relationship of the graph. A table joined under the alias `buyer` makes the same text mean a column of that table, and ASQL does not guess which was meant.

- Message: "{relationship}" is both a relationship on model "{model}" and a table alias in this query
- Fix: Rename the alias: give the table another name after `as`.

### ERR-RELATIONSHIP-PREDICATE-KEY

An attribute is read through a relationship keyed by a predicate. ASQL reads `relationship.attribute` by joining the model that owns the attribute on the relationship's key. It builds that join from a key given as field-to-column equalities; a key given as a SQL predicate cannot be turned into a join it can prove many-to-one.

- Message: Relationship "{relationship}" on model "{model}" uses a predicate key; only equality-map keys can be traversed
- Fix: Declare the key as a mapping of the entity's key fields to columns of "{model}", or join the model that has the attribute explicitly.

### ERR-ROLLING-WINDOW-SIZE

A rolling function's window size is not a positive whole number. `rolling_avg(amount, 7)` averages the current row and the six before it. The size becomes part of the window frame, which SQL only accepts as a literal count of rows: not a column, an expression, zero or a fraction.

- Message: a rolling function takes the window size as a whole number of rows, and was given {size}
- Fix: Write the number of rows, e.g. rolling_sum(amount, 7); for a total over all earlier rows use the running_ form.

### ERR-SPINE-NO-SOURCE

`spine` in a query that reads no table. The values a spine fills in come from the query's own source: the first and last date in it, or the distinct values of a column. A query without a FROM has nothing to read them from.

- Message: spine needs a source to read its values from, and the query has none
- Fix: Start the query with `from <table>`.

### ERR-SPINE-OUTSIDE-GROUP-BY

`spine(...)` used where it is not a grouping key. `spine(x)` is not a function with a value: it tells the grouping to emit a row for every value of `x`, including those with no data. In a `select`, a `where` or an aggregate there is no grouping for it to act on.

- Message: spine(...) marks a `group by` key to fill gaps for; it cannot be used anywhere else
- Fix: Write it as a grouping key, `group by spine(month(created_at)) (...)` or `spine by month(created_at) (...)`.

### ERR-SPINE-UNITS-DO-NOT-NEST

Two spine keys truncate one column to units that do not nest. Two spine keys over the same date column are filled from one series: the finer unit is generated and the coarser one is derived from it, as a month is from its days. A week can span two months or two years, so no single series of weeks gives each month its rows.

- Message: spine by {unit} and {fine_unit} of the same column: {fine_unit}s do not nest in {unit}s
- Fix: Spine by one unit and derive the other in the projection.

### ERR-SPINE-WITH-ROLLUP

`spine` in a `group by` that also has ROLLUP or CUBE. A spine joins the grouped rows to the full list of key values so that missing combinations appear with zeros. ROLLUP and CUBE add subtotal rows whose keys are NULL, which the join to the spine would drop or duplicate.

- Message: spine cannot be combined with ROLLUP or CUBE in one `group by`
- Fix: Fill the gaps in one stage (`spine by ...`) and add the subtotals in the next.

### ERR-STAR-COLUMN-NEEDS-TABLE

`except` names a column without its table in a query with joins. In a query with joins `*` expands to one `table.*` per table, and each excluded column has to move to the star of the table that owns it. An unqualified name, or one qualified with a table that is not in the query, has no star to go to.

- Message: `{column}` in except/rename/replace does not say which of the joined tables ({tables}) it belongs to
- Fix: With a join, say which table the column belongs to, e.g. `{example}`.

### ERR-TARGET-CALENDAR-INTERVAL-TYPE-UNKNOWN

Month or year arithmetic on a value of unknown type on BigQuery. BigQuery adds a month or a year to a DATE or DATETIME but not to a TIMESTAMP, which ASQL converts to DATETIME for the arithmetic and back. Which form to write depends on the operand's type, and a wrong guess is a query BigQuery rejects.

- Message: Can't compile month/year arithmetic on BigQuery for `{operand}`: its type is unknown, and BigQuery handles TIMESTAMP and DATE differently
- Fix: Declare the column's type in the schema, or cast it (`{operand}::DATE`, `{operand}::TIMESTAMP`).

### ERR-TARGET-NO-ARG-MAX

The target dialect has no arg_max / arg_min. `first(x order by k)` and `last(...)` in an aggregate block are `ARG_MIN` / `ARG_MAX`: the value of one column on the row where another is smallest or largest. Dialects without the function and without an ordered `ARRAY_AGG` to take the first element of have no aggregate that does this.

- Message: {target} has no {function}(): `first(x order by k)` inside an aggregate block cannot be compiled for it
- Fix: Use a window (`first(x order by k) over g`) or a correlated subquery instead.

### ERR-TARGET-NO-COMPREHENSION

The target dialect cannot express a list comprehension. `[x * 2 for x in xs]` compiles to `list_transform` / `transform` with a lambda where the dialect has them, and to an `ARRAY(SELECT ... FROM UNNEST(...))` subquery elsewhere. MySQL, SQLite, Redshift and T-SQL have neither form.

- Message: {target} cannot express the list comprehension `[{written}]`: it has neither array functions that take a lambda nor an array subquery over UNNEST
- Fix: Unnest the array into rows in a query of its own and aggregate them back, or compute the list before loading.

### ERR-TARGET-NO-DATE-SPINE

The target dialect cannot generate a date spine. `spine by month(created_at)` builds the list of every month in range with the database's series generator (`generate_series`, `GENERATE_DATE_ARRAY`, ...). Dialects without one would need a recursive query or a numbers table that ASQL does not assume exists.

- Message: A date spine needs a series generator, which {target} does not have
- Fix: Join a calendar table instead, or spine a column whose values exist in the data (`spine by region`).

### ERR-TARGET-STAR-NEEDS-SCHEMA

`except` / `rename` / `replace` on a dialect without `* EXCLUDE`. DuckDB, BigQuery and Snowflake can write `* EXCEPT (password)`. For the other dialects ASQL expands `*` to the remaining columns, and it can only do that when the schema lists the table's columns.

- Message: Column operators ('except', 'rename', 'replace') require a schema on {target}, which cannot exclude columns from `*`
- Fix: Pass `schema=`, or list the columns in `select`.

### ERR-TARGET-UNSUPPORTED

The target dialect cannot express part of the query. The query parsed and every rewrite applied, and the SQL generator for the target dialect then met a construct the dialect has no syntax for. The alternative would be SQL without that part, which runs and answers a different question, so ASQL stops. The message quotes the generator's description of the construct.

- Message: {target} cannot express part of this query: {feature}
- Fix: Rewrite that part with constructs {target} has, or compile for a dialect that supports it.

### ERR-WINDOW-NEEDS-ORDER

A running, rolling or prior/next window has no ordering. A running total, a rolling average and `prior()` / `next()` depend on the order of the rows. ASQL takes it from the query's `order by` unless the function has its own `over (order by ...)`. Without either the database may read the rows in any order, and the result would look plausible and change from run to run.

- Message: {function} needs an ordering, and the query has no `order by`
- Fix: Add `order by` to the query, or write an explicit `over (order by ...)` on the function.

### ERR-WINDOW-ORDERED-BY-ITSELF

The query is ordered by the running window that needs its order. A running or rolling window without `over (order by ...)` takes the query's `order by`. When that `order by` names the window's own column, by alias or by position, the window would have to be ordered by its own result.

- Message: `order by {order}` orders the query by the running window itself, so the window has no ordering to accumulate over
- Fix: Order by the column it accumulates over, or write an explicit `over (order by ...)` on the function.

### ERR-WINDOW-SPEC-CLASH

`over` repeats a part the window already has. `running_sum(x) over region` adds a partition to the window the function already is. When the function's own window and the `over` both give a partition, an ordering or a frame, ASQL does not choose between them.

- Message: `{written}` sets {part} on a window that already has one
- Fix: Write a single `over (...)` with everything in it.

## Warnings

### WARN-FANOUT-COUNT-STAR

COUNT(*) beside a join that multiplies rows. `#` or `count(*)` in a query that joins a table to its many side counts the joined rows. ASQL protects the other aggregates in the query from the join, and that rewrite changes how many rows COUNT(*) sees, so the count may be neither the number of parent rows nor the number of child rows. Naming a column says which table's rows to count.

- Message: COUNT(*) counts joined rows at the current grain, and this join can multiply rows
- Fix: Use COUNT(<table>.<column>) or COUNT(DISTINCT ...) to count entities; keep COUNT(*) if joined rows are what you mean to count.

### WARN-RELATIVE-DATE-TYPE-UNKNOWN

Relative date compared with a column of unknown type on BigQuery. `7 days ago` compiles to CURRENT_TIMESTAMP minus an interval. Most databases compare that with a DATE column; BigQuery does not compare a DATE or DATETIME with a TIMESTAMP. When ASQL knows the column's type it counts from CURRENT_DATE or CURRENT_DATETIME instead. Without a type it assumes TIMESTAMP, which is right for TIMESTAMP columns and fails in BigQuery, with a type error, for the others.

- Message: {column} is compared with a relative date compiled as a TIMESTAMP, and the type of {column} is not known; BigQuery rejects the query if {column} is a DATE or DATETIME
- Fix: Pass a schema that gives the type of {column}, cast it ({column}::date), or write `SET relative_date_type = date;` before the query.
