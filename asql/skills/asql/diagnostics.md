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

Some errors have no code yet. Those are plain one-line messages that say
what was expected.

A warning can be silenced for one query with
`SET ignore_diagnostics = 'WARN-CODE';` as its first line. An error cannot.

## Errors

### ERR-AGGREGATE-IN-GROUP-BY

An aggregate inside GROUP BY. No database accepts an aggregate as a grouping key. After a query that starts with SELECT, `group by region ( sum(amount) as rev )` is read by SQL's rules, as a call to a function named `region`, where the aggregate block was almost certainly meant: start the query with `from`. In a query that starts with `from`, the aggregate was written among the keys, or the parenthesis after the last key was read as the arguments of a function of that name (`group by year ( sum(amount) )`): name the aggregate with `as`, which only an aggregate block allows.

- Message: {aggregate} is an aggregate inside GROUP BY: {reading}
- Fix: {remedy}

### ERR-ALIAS-NOT-REUSABLE

An alias is reused where its expression cannot be repeated. ASQL lets a select refer to an alias defined earlier in the same select, and compiles the reference by repeating the aliased expression. That is not possible when repeating it changes the result, as for `random()`, or is not valid SQL, as for a window function inside another window function or an aggregate.

- Message: Cannot reuse the alias '{alias}' in `{expression}`: {reason}
- Fix: Move the expressions that use '{alias}' into a following stage, for example `select *, <expression> as <name>`.

### ERR-ARGUMENT-COUNT

A call with the wrong number of arguments. A function, or a `def`, was called with more or fewer arguments than it declares. The message lists its parameters in order.

- Message: {name}() takes {wanted} ({parameters}), got {count}
- Fix: Call {name}() with {wanted}: {name}({parameters}).

### ERR-ARGUMENT-EMPTY

An argument with nothing in it. A step made with `def` was called with an empty argument, as in `recent(, 5)`. Each argument is put into the step's body in place of its parameter, and an empty one would leave a hole there.

- Message: {name}(): no value given for `{parameter}`
- Fix: Write a value for `{parameter}` in the call to {name}().

### ERR-ARGUMENTS-REFUSED

A function that cannot take these arguments. The function exists and has no reading for the arguments it was given: a call with no arguments to a function that needs one, or a column where a literal is required.

- Message: {name}() cannot be called with these arguments
- Fix: Check what {name}() takes in the function reference: an argument is missing, or is of a kind the function does not accept.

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

- Message: Relationship "{relationship}" (entity "{entity}") has no attribute "{attribute}"; the attributes of {entity} are: {available}
- Fix: Use one of the attributes the graph declares for {entity} ({available}), or declare {attribute} on the model whose grain is {entity}.

### ERR-BUCKET-LABEL-COUNT

`bucket` has a different number of labels than ranges. The boundaries `[0, 60, 100]` make two ranges, 0 to 60 and 60 to 100, and each label names one of them in order. With more or fewer labels ASQL cannot tell which range a label is for.

- Message: bucket: {boundaries} boundaries make {ranges} ranges, but {labels} labels were given
- Fix: Give {ranges} labels, one per range, or leave the labels out.

### ERR-BUCKET-USAGE

`bucket` called without usable boundaries. `bucket` compiles to a CASE with one branch per range, so the ranges have to be known when the query is compiled: a literal list of at least two boundaries, or `start`, `end` and a positive `width` to generate them from.

- Message: bucket takes a value and its boundaries, and {problem}
- Fix: Write bucket(amount, [0, 100, 1000]), optionally with one label per range, or bucket(amount, start=0, end=100, width=10).

### ERR-CLOSED-STAGE-REFERENCE

A name from before a stage boundary. A step that reads the result of the steps before it (a `where` after a `limit`, a second `group by`) makes ASQL close those steps into a CTE. After that point the original tables are out of reach: only the columns the stage outputs can be named.

- Message: `{written}` cannot be read here: the steps before it were closed into a stage, {why}
- Fix: {advice}

### ERR-COMPARISON-CHAIN

A comparison whose operand is a comparison. `1 < x < 10` is `(1 < x) < 10` in SQL: a boolean compared with 10, which some databases refuse and others answer. `a > 1 & b > 1` is the same shape, because `&` inside an expression is the bitwise operator and binds tighter than `>`: `a > (1 & b) > 1`. Conditions are joined with `and`; a comparison that is meant as a value is written in parentheses, `(a > 1) = flag`.

- Message: `{written}` compares the result of a comparison{reading}
- Fix: {remedy}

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

### ERR-DATEDIFF-NO-UNIT

A three-argument date difference that names no unit. A `datediff` with three arguments has two values and a unit. A bare word is the unit by its full name or plural (`day`, `months`); any other bare word is a column, also one that abbreviates a unit: `datediff(a, b, c)` is not a difference in centuries and `datediff(x, y, d)` not one in days, because tables do have columns called `c` and `d`. A string is a unit in any spelling the databases use (`'d'`, `'dd'`, `'days'`). `datediff(end, start)` with no unit is days.

- Message: `{written}` names no unit{abbreviation}
- Fix: Write the unit last (`datediff(end, start, day)`) or first (`datediff('day', start, end)`): second, minute, hour, day, week, month, quarter or year for the whole units elapsed; decade, century, millennium, millisecond, microsecond and nanosecond are left to the database.

### ERR-DATEDIFF-TWO-UNITS

A date difference whose first and last arguments both name a unit. `datediff` takes its unit last (`datediff(end, start, day)`) or first, as DuckDB and Snowflake write it (`datediff('day', start, end)`). With columns named `day` and `quarter`, `datediff(day, a, quarter)` could be either, and the two readings give different numbers. A string is always the unit and a qualified name always a column.

- Message: `{written}` is ambiguous: both `{first}` and `{last}` name a unit
- Fix: Write the unit as a string, last (`datediff(end, start, 'day')`) or first (`datediff('day', start, end)`), and qualify a column that is named like a unit with its table (`t.day`).

### ERR-DEF-EXPANSION-LIMIT

Definitions that expand to more than the limit. A definition is expanded in place where it is used. One that uses another several times is that many times its size, and a few levels of that make a query too large to compile in reasonable time. What the definitions of one statement expand to is counted, and the statement is refused past the limit. The limit is a setting of the caller's, not of the query: a `SET` cannot raise it.

- Message: {name}(): the definitions used here expand to more than {limit} {unit} (the `{setting}` setting)
- Fix: A definition that uses another one several times multiplies in size at every level: use fewer levels, or compute the shared value once in an earlier step (`extend ... as name`) and pass the column.

### ERR-DEF-KEYWORD-PARAMETER

A keyword as a parameter name. A definition's body is ASQL text in which each parameter name is replaced by its argument. A parameter called `limit`, `left` or `date` would be read in the body as that keyword, not as the parameter.

- Message: def {name}: `{parameter}` is a keyword and cannot name a parameter
- Fix: Choose another name for the parameter, for example `{parameter}_value`.

### ERR-DEF-NAME-TAKEN

A definition whose name is in use. A `def` may stand in for a plain SQL function, but not for one of ASQL's own functions or steps, for one a loaded plugin registers or defines, nor for an earlier definition: the meaning of a name does not change part-way through a file. The message says which of these has the name.

- Message: def {name}: `{name}` is already {taken}
- Fix: Choose another name for the definition.

### ERR-DEF-PARAMETERS

A definition's parameter list is not usable. The parameters of a definition are replaced by name in its body, so each needs a distinct, plain name: `def ratio(a, b) = a / b`.

- Message: def {problem}
- Fix: Give each parameter its own name, made of letters, digits and underscores.

### ERR-DEF-RECURSION

A definition that calls itself. A definition is expanded in place where it is used, so one that uses itself would expand without end.

- Message: `{name}` calls itself: a definition cannot call itself
- Fix: Remove the call to `{name}` from its own body.

### ERR-DEF-RESERVED-NAME

A definition named after SQL syntax. Calls such as `trim(...)`, `cast(...)` and `extract(...)` are read with a grammar of their own (`cast(x as int)`), before any function by that name is looked up, so a definition with the name could never be called.

- Message: def {name}: `{name}` has its own syntax in SQL and cannot be redefined
- Fix: Choose another name for the definition.

### ERR-DEF-STEP-CYCLE

Step definitions that call each other in a circle. A step made with `def` is expanded in place where it is used. Two steps that use each other would expand without end.

- Message: Step definitions call each other in a circle: {chain}
- Fix: Remove one of the calls in {chain}: a step's body cannot lead back to itself.

### ERR-DEF-TOO-DEEP

Definitions that stand on too many levels of other definitions. A definition that uses another grows a little with each level, and every level is copied again by the next. Past a fixed number of levels the expanded query is deeper than can be compiled.

- Message: def {name}: definitions that use other definitions go more than {levels} levels deep here
- Fix: Use fewer levels: write the repeated part once, or compute it in an earlier step (`extend ... as name`) and pass the column.

### ERR-EMPTY-AGGREGATE-BLOCK

An aggregate block with nothing in it. `group by region ( sum(amount) as revenue )` computes the aggregates in the parentheses per group. With `()` there is nothing to compute. A bare `group by region`, without parentheses, is the way to list the distinct groups.

- Message: Empty aggregate block after `{after}`
- Fix: Add an aggregate, for example `{after} ... ( # as n )`, or remove the parentheses to group without aggregating.

### ERR-EMPTY-QUERY

There is no query. The text held no statement: it was empty, or only comments. The `asql` command says the same of `SET` and `def` lines with no statement after them: they change how a statement compiles and produce no SQL of their own.

- Message: The query is empty: there is no statement in it
- Fix: Write a query, starting with `from`: `from orders limit 10`.

### ERR-FANOUT-COLUMN-UNDECIDED

An unqualified column decides whether a join inflates an aggregate. The schema says the join repeats one table's rows, and the query has a SUM, COUNT or AVG. Whether that aggregate is inflated depends on which table its columns come from, and so does the rewrite that protects it. An unqualified name that the schema places in neither table, or in both, leaves that open, and ASQL does not guess.

- Message: Fanout: cannot tell which table `{column}` belongs to ({where}), and the join between {one} and {many} repeats {one} rows, so the answer decides which aggregates are inflated
- Fix: Please qualify it (`<table>.{column}`) or list the tables' columns in the schema. Write `SET fanout_protection = false;` before the query to keep the joined-row result.

### ERR-FANOUT-UNPROTECTED

A join would inflate an aggregate. The schema says one row of a table matches many rows of the table it is joined to, so the join repeats the first table's rows, and a SUM, COUNT or AVG over them counts each one several times. ASQL normally rewrites such a query so the many side is aggregated before the join. This error means the rewrite does not apply to this query's shape, and compiling it as written would return a number that is too large. MIN, MAX and DISTINCT aggregates are not affected by repeated rows and never raise it.

- Message: Fanout: {aggregate} would count each {tables} row once per matching {many} row ({many}.{fk_column} references {one}), and the query cannot be rewritten to prevent it: {reason}
- Fix: {advice} Write `SET fanout_protection = false;` before the query to keep the joined-row result.

### ERR-FOREIGN-STEP

Another language's word for a pipeline step. The word is how PRQL, dplyr, pandas, polars or a SQL dialect starts the step, and ASQL has one word for each step: `where` for `filter`; `extend` for `derive`, `mutate` and `with_columns`; `limit` for `take`, `head` and `top`; `order by` for `sort` and `arrange`; `group by keys ( aggregates )` for `aggregate`, `summarize` and `summarise`; `select distinct` or `deduplicate by` for a `distinct` with columns. The words are not reserved: a table or a column called `filter` or `top` is read as that name. The error is given where the word stands in a step's place, which is where the query with ASQL's step written there reads on, and never for the table after `from`. A plugin's steps name such words of their own, and a word a plugin names is its step's.

- Message: `{word}` is another language's word for this step; ASQL's is `{step}`
- Fix: {fix}

### ERR-GROUP-KEY-OR-CALL

A name before a parenthesis that reads two ways. A parenthesis that ends `group by` is the aggregate block unless the word before it is a function. A function of the database's own is not known to ASQL, so `group by region (median_of(amount))` can be the key `region` with the database's aggregate `median_of`, or the database's function `region` called on `median_of(amount)`. An alias decides: inside the parentheses it makes them a block, after them a key.

- Message: `{name} ({inside})` after `{after}` reads two ways: the key `{name}` and an aggregate block, or a call to a function `{name}`; neither `{name}` nor `{inner}` is a function ASQL knows
- Fix: For a key and a block, name the aggregate: `{after} {name} ({inside} as total)`. For a call, name the key: `{after} {name}({inside}) as key`.

### ERR-HAVING-WITHOUT-GROUP

A `having` with no `group by` to filter. `having` belongs to the `group by` (or `spine by`) before it and is applied to that query's groups. Written before the `group by`, after a step that closes the grouped query (`limit`, another `select`), or with no grouping at all, it has no groups to filter; it used to be printed as a HAVING all the same, which the database refused or applied to a `group by` written after it. `where` after a `group by` does what `having` does.

- Message: `having` filters the groups of the `group by` it follows, and {found}
- Fix: Write `where`: it filters the rows of the step before it, grouped or not.

### ERR-HIVE-ORDERING

A Hive ordering clause. `sort by`, `cluster by` and `distribute by` are Hive clauses. Every other database's SQL has no place for them, so they would vanish from the compiled query; ASQL refuses them instead.

- Message: `{keyword}` is not ASQL
- Fix: Use `order by` (`order by -col` for descending).

### ERR-INVALID-DATE-LITERAL

A date literal that is not a date. `@2025-01-10` is a date and `@2025-01-10T09:30` a timestamp. The month, day, hour, minute and second are checked when the query is read, so `@2025-02-30` is refused here and not by the database.

- Message: @{literal} is not {kind}
- Fix: Write a calendar date as @YYYY-MM-DD and a time after it as THH:MM:SS, for example @2025-01-31T09:30.

### ERR-JOIN-AMBIGUOUS-LEFT

A join could attach to more than one earlier table. In `from a & b & c` the new table is joined to the previous one when the schema relates them, by a relationship it declares or one it inferred from the column names alike; a relationship of an earlier table never replaces it. When the previous table has none, the earlier tables are tried; if two of them qualify, ASQL does not pick one, because the two joins return different rows. A role alias with a column of its own (`& users as owner`, `owner_id`) says which when the schema declares a relationship on that column, or, with `infer_join_keys` on, when a table has it; without either the alias is only a name, and the condition has to be written.

- Message: Cannot tell which table '{table}' joins to: the schema relates it to more than one table already in the query, which allows {options}
- Fix: Write the condition you mean after '{table}': {options}.

### ERR-JOIN-AMBIGUOUS-RELATIONSHIP

Two tables are related in more than one way. The schema declares several relationships between the same two tables, such as a buyer and a seller that both reference users. Each gives a different join, so ASQL asks which one is meant instead of taking the first.

Relationships read off the column names (`Schema.infer_relationships`, which loading a schema from YAML or dbt runs) are weighed this way, where the schema declares none between the two tables and no role alias picks one: a key named for the joined table alone (`user_id`, or `users_id`, to `users`) is the join, whatever keys named for a role as well there are (`owner_user_id`). Two keys named for the table alone (`data_id` and `datum_id` to `data`, whose name has both singulars) are refused, and so are two or more keys that all name a role (`created_by_user_id` and `assigned_to_user_id`) with none for the table alone: which of them comes first among the table's columns is not a reason to join on it. `on <column>` says which, and so does an alias that is the role (`users as owner` joins on `owner_user_id`).

- Message: Tables "{from_table}" and "{to_table}" are related several ways ({names}), each a different join: {options}
- Fix: Say which key to follow: {options}. The condition can also be written in full, `on {from_table}.<key> = {to_table}.<key>`.

### ERR-JOIN-KEY-NOT-FOUND

The `on <column>` shorthand names a key ASQL cannot place. `& users on user_id` is short for an equality between a foreign key and the key it references. ASQL completes it from a relationship in the schema, from the tables' column lists, or, when `infer_join_keys` is on, from the `<table>_id` naming convention. This error means none of them says which column of the other table the key matches.

- Message: Cannot expand `on {column}` to join '{left}' to '{right}': no schema relationship or column metadata identifies the key, and the column name does not match exactly one of the two tables
- Fix: Write the full condition, e.g. `on {left}.{column} = {right}.id`, provide a schema, or enable `infer_join_keys` (`SET infer_join_keys = true`) to use the `<table>_id` naming convention.

### ERR-JOIN-NO-RELATIONSHIP

A join has no condition and the schema has no relationship. A join written without `on` takes its condition from a relationship declared in the schema. Guessing the key from column names is off by default, because a wrong guess compiles to a query that runs and returns the wrong rows. With `infer_join_keys` on, the key is `<table>_id` on the earlier table (`orders.user_id = users.id`), or `<alias>_id` when the joined table is given a name that says its role (`& users as owner` joins on `owner_id`). A schema that lists the earlier table's columns must have that column, and must not say it refers to another table; without one the name has to be a word that does not shorten the table's (`u`, `usr`, `u2` are not roles). A table joined to itself is joined on the role's column only. The message says which of these failed.

- Message: Cannot infer how to join '{left}' to '{right}': no `on` clause, and no relationship between the tables in the schema ({reason})
- Fix: Add one, e.g. `join {right} on {example}`, or define the relationship in your schema.{setting} For a cartesian product use `* {right}`.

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

- Message: Cannot infer the join condition for a subquery: {why} (a condition names a column of each side, as in `{example}`)
- Fix: Write the condition, e.g. `{example}`.

### ERR-JSON-MISSING-OPERAND

A transform in the visual JSON lacks part of its step. A plugin's step registered with a `shape` is kept in the visual JSON as a transform that holds each operand of the step as text. One without an operand the step requires has no step to be read back as: writing the rest would print a step that does not parse, or another step.

- Message: The {type} transform in the visual JSON has no `{operand}`; the step is written `{step}`
- Fix: Give the transform `{operand}`, as text.

### ERR-JSON-NO-PIPELINE

Visual JSON with no pipeline. Visual ASQL JSON is a pipeline object, or a list of pipeline objects for a query of several statements. An empty list holds nothing to compile. (An empty object is a pipeline without a source: `ERR-JSON-NO-SOURCE`.)

- Message: The visual JSON has no pipeline: it is {found}
- Fix: Pass one pipeline object, with a `from` and a list of `transforms`, or a list of such objects, one per statement.

### ERR-JSON-NO-SOURCE

A pipeline in the visual JSON without a source. Every pipeline starts from a table, a subquery or a stashed CTE. The `from` object of this one names none.

- Message: A pipeline in the visual JSON has no source: {found}
- Fix: Set `from.table` to the table's name; a source the form cannot model goes in `from.raw` as ASQL text.

### ERR-JSON-UNKNOWN-TYPE

An unknown node type in the visual JSON. Each transform and each expression in the visual JSON has a `type` that says how to print it as ASQL. A type this version does not know is refused: skipping the node would drop part of the query. A `raw` node carries ASQL text as it is.

- Message: Unknown {kind} type {type} in visual JSON
- Fix: Use a {kind} type the visual schema lists, or carry text the form cannot model in a node of type "raw", with the text under "asql".

### ERR-JSON-WRONG-VALUE

A value of the wrong kind in the visual JSON. Each field of the visual JSON is read as one kind of value: a name or an expression as text, the columns of a `select` as a list, a condition as text or as a node object. A number where a condition belongs, or a list where a name does, has no ASQL to be written as, and is refused where it is found. So is nothing (null, empty text) where a step needs a value: a `where` with no condition is not left out. The message names the field by its path from the top of the JSON (`[0].transforms[2].condition`: the first pipeline, its third transform).

- Message: {where} in the visual JSON holds {problem}
- Fix: Give the field a value of the kind the visual schema lists for it: text for a name or an expression, a list where there may be several, an object with a `type` for a node. A node of type "raw" carries ASQL text as it is, under "asql".

### ERR-METRIC-IN-WHERE

A metric is used in a `where` before the grouping. A `where` before `group by` filters rows one at a time, and a metric has a value only for a group of rows. A `where` written after the group by block filters the groups.

- Message: Metric "{metric}" is an aggregate and cannot be used in a where before group by
- Fix: Filter after the group by block, where {metric} has a value.

### ERR-METRIC-JOIN-NEEDS-FANOUT-PROTECTION

A metric over a join with fanout protection off. Fanout protection is what proves that a join does not repeat the rows a metric aggregates: it aggregates the many side before the join. With `fanout_protection` off a plain aggregate keeps the joined-row result, which is the caller's choice; a metric has one meaning, defined in the graph, so ASQL does not compute it over rows it cannot show are unrepeated.

- Message: Metrics over a join need a group by with fanout protection on, so the join cannot multiply the metric's rows; {metrics} is computed with `fanout_protection` off
- Fix: Leave `fanout_protection` on for the query that computes {metrics} (remove `SET fanout_protection = false`), or aggregate the metric in its own step and join the result instead.

### ERR-METRIC-JOIN-NEEDS-GROUP-BY

A metric over a join without a `group by`. With a join in the query, ASQL has to show that the join does not repeat the rows a metric aggregates. It does that for a grouped select, where fanout protection can aggregate the many side first. A select without a `group by` is not rewritten, so nothing checks the join.

- Message: Metrics over a join need a group by with fanout protection on, so the join cannot multiply the metric's rows; the select of {metrics} has no group by
- Fix: Add a `group by` to the select of {metrics}, or aggregate the metric in its own step and join the result instead.

### ERR-METRIC-UNSAFE-JOIN

A metric is computed over a join that can add or repeat rows. A metric is an aggregate over its model's rows. A join that repeats those rows, or an outer join that adds rows with no match, changes what the aggregate sees, and the metric would no longer mean what the graph defines.

- Message: Metrics {metrics} cannot be computed over the join to {joins}: ASQL can only prove a join safe when it follows a declared many-to-one relationship or fanout protection rewrites it, and the join adds no unmatched rows
- Fix: Aggregate the metric in its own step and join the result instead.

### ERR-METRIC-WRONG-MODEL

A metric is queried from a model that does not define it. A metric's expression aggregates columns of the model it is declared on. From another model those columns do not exist, and joining the models to reach them could repeat rows.

- Message: Metric "{metric}" is defined on model "{metric_model}", not "{model}"
- Fix: Query it from {metric_model}: `from {metric_model} ...`.

### ERR-MISSING-EXPRESSION

An expression is missing. A step or an operator that takes a value was written without one: `where` with no condition, `select` with no columns, `a ??` with nothing to fall back to, `on` followed directly by the next step. The position is where the value should have started.

- Message: Expected {what} after `{after}`
- Fix: Write {what} after `{after}`, or remove `{after}`.

### ERR-MISSING-KEYWORD

A word the step needs is missing. Several steps are written with a fixed word between their parts: `explode tags as tag`, `per user_id first by created_at`, `rename a as b`, `replace a with upper(a)`, `unpivot a, b into name, value`, `deduplicate by id order by updated_at`. The step was started and that word did not follow.

- Message: Expected `{keyword}` after {after}
- Fix: Write `{keyword}` after {after}.

### ERR-MISSING-NAME

A name is missing. A place that takes a name has none, or has something that cannot be one: `total as` at the end of a step, `stash as` with no name for the CTE, `rename` with no column, a `def` whose parameter list holds something other than names.

- Message: Expected {what} after `{after}`
- Fix: Write {what} after `{after}`.

### ERR-MISSING-NUMBER

A number is missing. `limit`, `offset` and `sample` take a literal number. They were followed by something else, or by nothing. The depth in `recurse(column, depth)` is a whole number.

- Message: Expected a number after `{after}`
- Fix: Write a number after `{after}`, for example `{after} 10`.

### ERR-MISSING-OPEN-PAREN

An opening parenthesis is missing. `recurse` and a step made with `def` are called with their arguments in parentheses, like a function. The name was not followed by `(`.

- Message: Expected `(` after `{after}`
- Fix: Write the arguments in parentheses: `{after}(...)`.

### ERR-NESTED-TOO-DEEPLY

A query nested too deeply to compile. A query is read and printed one level of nesting inside another, and there is a limit to how many levels fit: several hundred parentheses or calls inside each other, or a sum of a thousand terms. The same applies to SQL given for translation and to the visual JSON.

- Message: The query is nested too deeply to compile: too many levels of parentheses, of nested calls, or of definitions that use other definitions
- Fix: Compute the inner part in an earlier step (`extend ... as name`) and use the column.

### ERR-NO-ASQL-SPELLING

SQL that ASQL cannot spell. Converting SQL to ASQL met a clause ASQL has no syntax for: a locking clause, `ORDER SIBLINGS BY`, `ORDER BY ... WITH FILL`, the SEARCH or CYCLE clause of a recursive CTE, a join option. Dropping it would change what the query returns, so the conversion stops. Where ASQL has another way to get the same rows the fix names it; otherwise the query stays in SQL, which ASQL also reads.

- Message: Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}
- Fix: {advice}

### ERR-NOT-A-QUERY

A statement that is an expression, not a query. A statement is a pipeline (`from orders ...`), a SQL statement, a `SET` or a `def`. Text that reads as a column, a call or an operator on its own (`month(created_at)`, `stash as x` with no query before it, `a + b`) would be handed to the database as it is, where it is not a statement.

- Message: `{written}` is an expression, not a query: it reads no table
- Fix: Start the statement with `from <table>`; an expression belongs in one of the steps after it.

### ERR-NOT-IMPLEMENTED

A spelling the compiler does not implement. The language reference describes some features as planned: `rollup(...)` and `cube(...)` as grouping keys, `guarantee(...)` in a spine, a `pivot` that finds its own values, `SET dialect`, a `stash` read by a later statement. Each was once read as something else (a column and its aliases, an unknown function, a clause the database refuses) and emitted. They are refused until they exist, and the fix names what gives the same rows today.

- Message: {what} is not implemented
- Fix: {instead}

### ERR-NOW-ARGUMENTS

`now()` called with arguments. `now()` is the current timestamp. Some databases accept a precision or a time zone as an argument; ASQL has one spelling that compiles the same way for every target.

- Message: now() takes no arguments, and was given {arguments}
- Fix: Write `now()`; for a moment in the past write `7 days ago`.

### ERR-ORDER-BEFORE-SELECT-NAMES-OUTPUT

An `order by` names a column that a later step defines. Steps run in the order they are written, so an `order by` orders the rows of the steps before it and its names are their columns. `from orders order by -total select region, amount * 2 as total` asks for an ordering by `total` before `total` exists. With a schema ASQL knows the table has no such column and says so.

- Message: `order by {key}` is written before the step that defines `{key}`, and the rows it orders have no column `{key}`
- Fix: Move the `order by` after the `select` (or the step that names `{key}`): `... select ..., ... as {key} order by {key}`.

### ERR-ORDER-DIRECTION-TWICE

An ordering column has its direction twice. The ordering of `per ... first by`, `last by`, `rank by`, `number by`, `dense rank by` and `deduplicate ... order by` takes a direction as a `-` before the column or as `desc` / `asc` after it. With both, `-amount desc` could mean descending said twice or the reverse of descending, so it is not read as either.

- Message: `-{column} {word}` gives the direction of the ordering twice: `-` before the column and `{word}` after it
- Fix: Write `-{column}` or `{column} desc` for the largest first, `{column}` or `{column} asc` for the smallest first.

### ERR-ORDER-KEY-NEEDS-TABLE

An `order by` before a `select` names a column of one of several tables. An `order by` written before a `select` orders by a column of the rows read, also when the select gives that name to another column. To keep the two apart in SQL the column is written with its table. With a join and no schema that says which table has the column, or with the column in more than one table, ASQL asks for the table.

- Message: `order by {key}` is written before a step that names an output `{key}`, and the query reads {tables}: which table's `{key}` it orders by cannot be told
- Fix: Write the table before the column (`order by <table>.{key}`) to order by that table's column, or move the `order by` after the `select` to order by the output named `{key}`.

### ERR-ORDER-NOT-KEPT

The rows cannot be read back in the order they were sorted in. A step that cannot be merged into the query so far (a `where` or a second `limit` after a `limit`, a window step after a `select`) reads its rows as a table, and a table has no order: the ordering is given again on the query that reads it. A key the rows hold is read there by name, and a key they do not hold is carried along in a column that is not returned. That cannot be done for a left-out key when the rows are `distinct` (`select distinct status order by created_at limit 5 where ...`: another column would change which rows are equal), for a key that reads a column the select leaves out together with an alias of a window function, an aggregate or another alias, for a position (`order by 2`) under a `*` whose columns are not known when a step gives the rows other columns (name the column, or pass a `schema=`), nor after a plugin's step that reads the rows it was given in a way that loses their order (beside other rows, or `distinct` rows without the key). A plugin step that returns rows it did not read at all has no order to keep.

- Message: This `{step}` reads the rows so far, in their order, and they cannot be read in the order of `{key}`: {why}
- Fix: {remedy}

### ERR-ORDER-POSITION-AFTER-STAR

`order by <number>` counts across `*` where a window needs the ordering. A running or rolling window, `prior()` and `next()` without their own `over (order by ...)` are ordered by the expression the query's `order by` names. A position is looked up in the select list as written, and `*` there stands for however many columns the table has, so a position at or after it could be any of them, or the window itself.

- Message: `order by {position}` counts columns at or after `*` in the select list, and the columns `*` stands for are not known where {function} takes its ordering from the query
- Fix: Order by the column's name in place of {position}, or write an explicit `over (order by ...)` on the function.

### ERR-ORDER-POSITION-OUT-OF-RANGE

`order by <number>` names a column the query does not have. `order by 2` sorts by the second selected column. A window function that takes its ordering from the query needs the expression behind that position, and there is none when the number is larger than the select list.

- Message: `order by {position}`: the query has no column {position}; it selects {count}
- Fix: Order by a position from 1 to {count}, or by the column's name.

### ERR-ORDERED-PICK-KEYS

first/last in an aggregate block with several ordering keys. Inside an aggregate block `first(x order by d)` compiles to ARG_MIN(x, d) and `last` to ARG_MAX, which compare one value. Ordering by several keys needs a row-per-group step, which `per ... first by` is.

- Message: {function}(x order by ...) in an aggregate block takes one ordering key, and this one has {count}
- Fix: Order by a single key, or deduplicate before grouping: `per <keys> {function} by <key>`.

### ERR-PER-OPERATION

`per` without an operation. `per <columns>` names the groups and must be followed by what happens inside each one: `first by` / `last by` keep a single row, `number by`, `rank by` and `dense rank by` add a column.

- Message: Expected `first`, `last`, `number`, `rank` or `dense rank` after the columns of `per`, found {found}
- Fix: Say what to do within each group: `per user_id first by -created_at` keeps one row, `per user_id number by created_at` numbers them.

### ERR-PICK-OUTSIDE-GROUP

arg_max / arg_min with no group and no `over`. `arg_max(x, k)` is `x` on the row where `k` is largest, among a group of rows. In an aggregate block the group is the block's; before `over (...)` it is the window's. A bare call in a `select` was compiled as a window over every row, which returns the same value on each: neither the one row an aggregate gives nor a value per group.

- Message: `{call}` is outside an aggregate block and has no `over`: it is one value for a group of rows, and the query does not say which rows
- Fix: For one value a group, write it in an aggregate block: `group by <key> ({call} as <name>)`. For that value on every row, say over which rows: `{call} over (partition by <key>)`.

### ERR-PIVOT-GROUP-KEY-NOT-COLUMN

`group by` after `pivot` has a key that is not a plain column. A `group by` after a pivot names the columns that stay as rows; ASQL compiles it by selecting those columns into the pivot's source. An expression has no column in that source to select.

- Message: pivot ... group by only accepts plain key columns; got {keys}
- Fix: Compute the expression under a name in a step before the pivot, and group by that name.

### ERR-PIVOT-GROUP-WITH-AGGREGATES

`group by` after `pivot` has its own aggregates or select list. In `pivot sum(amount) by status ... group by region` the pivot computes one value per region and status. A second set of aggregates on the same `group by` would have to be computed over the pivoted rows, which is a different query.

- Message: pivot ... group by cannot be combined with an aggregate block or select list; the pivot's aggregate already defines the values
- Fix: Write the keys alone, `pivot ... group by region`, and aggregate further in a following step.

### ERR-PLUGIN-HOOK-RAISED

A plugin's hook that raised an exception. A hook of a plugin (a function, a step, an operator, a pass, a syntax layer, a spelling, a setting's `validate`) raised an exception that is neither an ASQL error nor a sqlglot one: a `KeyError`, a `ZeroDivisionError`. The error names the plugin and the hook, and carries the exception as its `__cause__`. An ASQL error a hook raises (`ASQLCompilationError`, or a code the plugin declared) is how it refuses a query, and is reported as it is.

- Message: The {hook} of the plugin `{plugin}` raised {error}
- Fix: This is a mistake in the plugin `{plugin}`, not in the query. The exception is this error's `__cause__`. A hook that means to refuse a query raises `ASQLCompilationError`.

### ERR-PLUGIN-HOOK-RESULT

A plugin's hook that returned the wrong kind of thing. What a plugin's hook returns is checked where it is called: a step returns the query, a pass a query or `None` (the query as it is), a function, an operator or a syntax layer an expression, a spelling text. Anything else (a column from a step, text from a function, `None` from a function that forgot its `return`) would be compiled into SQL that is not the query, or fail somewhere unrelated, so it is refused here, with the plugin and the hook by name. The query is not at fault.

- Message: The {hook} of the plugin `{plugin}` returned {returned}, not {wanted}
- Fix: This is a mistake in the plugin `{plugin}`, not in the query: have the {hook} return {wanted}.

### ERR-QUARTERS-NOT-WHOLE-MONTHS

A number of quarters that is not a whole number of months. `2 quarters ago` is written as an interval of 6 months, which every database has. `1.5 quarters` would be 4.5 months: PostgreSQL reads the half as 15 days, DuckDB drops it, and Trino and Oracle reject the interval. A whole number of months is the same date everywhere.

- Message: {number} quarters is {months} months, and a part of a month is not the same length of time on every database
- Fix: Write a number of quarters that comes to whole months (`2 quarters ago`), or the days you mean (`135 days ago`).

### ERR-RECURSE-AFTER-STEP

`recurse` follows a step it cannot carry into the recursion. `recurse` compiles to a recursive CTE: the rows the `where` picks, then the table read again for each level below them. A join, a `group by`, a `select` or an `order by` written before it applies to the starting rows only and has no place in the levels that follow, so ASQL refuses it instead of dropping it.

- Message: recurse walks one table from the rows a `where` picks; {problem} before it would be lost
- Fix: Either write {problem} after recurse (`from employees where id = 1 recurse(manager_id) ...`), or name the rows so far with `stash as` and recurse over that name.

### ERR-RECURSE-NEEDS-TABLE

`recurse` over something that is not a named table. Each level of the recursion joins the table to the rows found so far, so the recursive CTE names the table more than once. A subquery, a sample or a pivot has no name to repeat, and repeating its text would evaluate it again with possibly different rows.

- Message: recurse needs a table to walk, not a subquery, a sampled or a pivoted table
- Fix: Name it first with `stash as` (`from (...) stash as nodes from nodes where id = 1 recurse(parent_id)`).

### ERR-RECURSE-OVER-RECURSE

`recurse` over the rows of another `recurse`. Each row a `recurse` returns says how many steps below a starting row it was found, in `_level`. A second `recurse` over those rows would write a second `_level` beside the first, which no database accepts in one table, and which of the two a later step means could not be told.

- Message: recurse adds a `_level` column, and the rows it would walk are those of a `recurse` already: they have one
- Fix: Give the first level another name, and the rows one, before walking again (`... recurse(parent_id) rename _level as depth stash as walked recurse(parent_id)`), or drop it the same way with `except _level`.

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

### ERR-SCHEMA-SET-INLINE

The schema set with SET. The schema is an object (tables, columns, relationships), not a value a `SET` statement can spell. It is given to `asql.compile()` or `asql.transpile()` as the `schema` argument.

- Message: The schema cannot be set inline with `SET {setting}`
- Fix: Pass the schema to the call: `asql.transpile(query, schema=...)`.

### ERR-SETTING-NOT-INLINE

A setting only the caller can set. Some settings are limits the program that compiles the query puts on it, such as how much its definitions may expand to. A query that could `SET` one could lift its own limit, so these are given to `asql.compile()` or `asql.transpile()` as arguments only.

- Message: `{setting}` cannot be set inline with `SET {setting}`
- Fix: Pass it to the call: `asql.transpile(query, {setting}=...)`.

### ERR-SETTING-VALUE

SET gives a setting a value it does not take. A setting takes a number, `true` or `false`, or one of a few words, according to its declaration: `SET week_start = 'tuesday'` is refused because `week_start` is 'monday' or 'sunday'. `ignore_diagnostics` takes the codes of declared warnings only.

- Message: {problem}
- Fix: Give the setting a value it takes; the message says which.

### ERR-SHORTHAND-OUTSIDE-GROUP

An aggregate's underscore shorthand in a `select` with no `group by`. `sum_amount` is `sum(amount)` in a grouped stage (`group by region (sum_amount)`), where a column that is not a key could not stand. In a `select` or `extend` with no `group by` a name is a column, whatever it starts with: `total_amount` and `min_price` are ordinary column names. So without a schema the name is passed to the database as written. With a schema that lists every table the step reads, ASQL can see that there is no such column and that its base (`amount`) is one, and says what to write for the aggregate over all rows: the call, `sum(amount)`, or the spaced form, `sum amount`. The fix keeps the column's name (`total(amount) as total_amount`), since the call alone is named `sum_amount`. A key of the group is a column too: `group by status, total_amount (# as n)` groups by the column `total_amount`.

- Message: `{name}` is not a column of what this step reads, and it is an aggregate only in a `group by`: write `{call}`
- Fix: Write `{call}` in place of `{name}`.

### ERR-SPINE-NO-SOURCE

`spine` in a query that reads no table. The values a spine fills in come from the query's own source: the first and last date in it, or the distinct values of a column. A query without a FROM has nothing to read them from.

- Message: spine needs a source to read its values from, and the query has none
- Fix: Start the query with `from <table>`.

### ERR-SPINE-OUTSIDE-GROUP-BY

`spine(...)` used where it is not a grouping key. `spine(x)` is not a function with a value: it tells the grouping to emit a row for every value of `x`, including those with no data. In a `select`, a `where` or an aggregate there is no grouping for it to act on.

- Message: spine(...) marks a `group by` key to fill gaps for; it cannot be used anywhere else
- Fix: Write it as a grouping key, `group by spine(month(created_at)) (...)` or `spine by month(created_at) (...)`.

### ERR-SPINE-UNIT

A spine by minutes or seconds is not filled. A date spine generates every period between the first and the last, so that a period without rows is in the result. The series is written for hours and the units above them; a spine by `minute(...)` or `second(...)` used to return only the periods that had rows, as the query without `spine` does, and is refused so that a missing minute is not read as filled.

- Message: spine by {unit}: a spine fills the gaps of hours, days, weeks, months, quarters and years, not of {unit}s
- Fix: Spine by `hour(...)` or a coarser unit, or group by the {unit} without `spine` to get the {unit}s that have rows.

### ERR-SPINE-UNITS-DO-NOT-NEST

Two spine keys truncate one column to units that do not nest. Two spine keys over the same date column are filled from one series: the finer unit is generated and the coarser one is derived from it, as a month is from its days. A week can span two months or two years, so no single series of weeks gives each month its rows.

- Message: spine by {unit} and {fine_unit} of the same column: {fine_unit}s do not nest in {unit}s
- Fix: Spine by one unit and derive the other in the projection.

### ERR-SPINE-WITH-ROLLUP

`spine` in a `group by` that also has ROLLUP or CUBE. A spine joins the grouped rows to the full list of key values so that missing combinations appear with zeros. ROLLUP and CUBE add subtotal rows whose keys are NULL, which the join to the spine would drop or duplicate.

- Message: spine cannot be combined with ROLLUP or CUBE in one `group by`
- Fix: Fill the gaps in one stage (`spine by ...`) and add the subtotals in the next.

### ERR-SQL-ALL-SHORTHAND

GROUP BY ALL or ORDER BY ALL that cannot be spelled out. `GROUP BY ALL` and `ORDER BY ALL` stand for the columns of the SELECT list, and ASQL writes those columns out. It cannot when the list has `*`, a window function or an unnamed column: the columns are not known from the query text.

- Message: Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}
- Fix: {advice}

### ERR-SQL-DISTINCT-ON

A DISTINCT ON that is not one row-per-key step. `SELECT DISTINCT ON (keys) ... ORDER BY keys, tie_break` becomes `per keys first by tie_break` when its keys and ordering all read the source rows, or all read the projection. One that mixes the two, names a column by position, or is combined with QUALIFY has no single place in a pipeline.

- Message: Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}
- Fix: {advice}

### ERR-SQL-GROUPING-SETS

ROLLUP, CUBE or GROUPING SETS. `group by` in ASQL groups at one level. ROLLUP, CUBE, GROUPING SETS and WITH TOTALS return several levels of grouping in one result, which an aggregate block cannot express.

- Message: Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}
- Fix: Write one query per grouping level and combine them with `union all`.

### ERR-SQL-JOIN-KIND

A kind of join ASQL does not have. ASQL has inner, left, right, full and cross joins. SEMI and ANTI joins, and joins with a method (ASOF, NATURAL, POSITIONAL), have no ASQL word. A semi or anti join is a filter on a subquery; the others need their matching rule written as an ON condition.

- Message: Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}
- Fix: {advice}

### ERR-SQL-JOIN-USING

JOIN ... USING that ASQL cannot write as ON. ASQL joins are written with ON. `a JOIN b USING (id)` is rewritten to `on a.id = b.id` when it is the first join of a SELECT. After another join, USING does not say which earlier table the column comes from, and under FULL JOIN the merged column is neither side's, so the rewrite would be a guess. `SELECT *` over USING returns the merged column once and over ON once per table, so that too is refused: list the columns.

- Message: Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}
- Fix: {advice}

### ERR-SQL-LIMIT-VARIANT

A LIMIT that is not a row count. `limit` in ASQL takes a number of rows. `LIMIT 10 PERCENT`, `FETCH FIRST 5 ROWS WITH TIES` and ClickHouse's `LIMIT n BY key` keep a set of rows that depends on the data; ASQL says those with `sample`, a rank filter, or `per ... number by`.

- Message: Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}
- Fix: {advice}

### ERR-SQL-SAFE-FUNCTION

A TRY_ or SAFE function. `TRY_TO_NUMBER(x)` and BigQuery's `SAFE.` prefix return NULL where the plain function raises. ASQL would print the plain function, and the converted query would fail on the rows the original tolerated. `TRY_CAST` is the one such form ASQL writes.

- Message: Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}
- Fix: {advice}

### ERR-STAR-COLUMN-NEEDS-TABLE

`except`, `rename` or `replace` on `*` names no table in a query with joins. In a query with joins `*` expands to one `table.*` per table, and each column a star excludes or renames moves to the star of the table it is qualified with (`except users.password_hash`, `* rename (users.name as user_name)`). An unqualified name, or one qualified with a table that is not in the query, has no star to go to. A `* replace (... as a)` cannot say a table at all, as its name is an alias: write it on the table's star, or as the `replace` step with a qualified column.

- Message: `{column}` in except/rename/replace {problem}: the joined tables are {tables}
- Fix: With a join, say which of {tables} the column belongs to: the steps `except <table>.{column}`, `rename <table>.{column} as <name>` and `replace <table>.{column} with <expression>`, or `* rename (<table>.{column} as <name>)` in a select. A REPLACE on a star goes on the star of its table: `<table>.* replace (<expression> as {column})`.

### ERR-STASH-NAME-TAKEN

A stash named as a CTE the query has. `stash as name` names the rows so far as a CTE. Two CTEs of one query cannot share a name: the database refuses the WITH clause, or reads one of them where the other was meant.

- Message: `stash as {name}`: the query already has a CTE named `{name}`
- Fix: Give this stash another name, for example `stash as {name}2`.

### ERR-STEP-AFTER-BARE-GROUP

A step that reads the output of a bare `group by`. `group by region` without an aggregate block does not yet say which columns the grouped query has. A step that works on those columns has to come after something that names them.

- Message: `{step}` after a bare `group by` has nothing to read
- Fix: Add an aggregate block or a select before `{step}`.

### ERR-STEP-AFTER-LIMIT

A step after the limit of a set operation. In `from a union all from b limit 2 where x`, SQL gives the limit to the whole union, while the `where` reads as part of the last query: the two readings disagree about which rows are filtered. ASQL does not choose one. Parentheses say which is meant.

- Message: `{clause}` comes after the limit of a set operation
- Fix: Put the set operation in parentheses and continue after it (`from (... union all ...) limit 2 {clause} ...`), or move `{clause}` before the limit if it belongs to the last query.

### ERR-STEP-PRINT-HOOK

A step's print hook that does not write the step. A step is written back, as ASQL or from the visual JSON, by the `print` of its registration: a function of the step's operands that returns its text (a `str`, or a list of them for several lines). Here it returned no text, a line that is empty, or something that is not a `str`: the query would be written without the step, so the conversion stops.

- Message: Cannot write the query back with the step `{step}`: {why}
- Fix: In the plugin: make the `print` hook of `{step}` return the step as text.

### ERR-STEP-WORD-OR-COLUMN

A word reads as a function's column or as the next step. A function may be written without parentheses (`max amount`), and a column may have the name of a step. A step word after such a function is its column wherever a step does not start: `max sample` is `max(sample)`, and `order by month` followed by `sample 10` is the column `month` and a step. `stash as name` is the one step that starts the way an aliased column ends, so ASQL asks which was meant.

- Message: `{function} {word} as ...` reads two ways: `{function}({word})` under an alias, or the column `{function}` and then a `{word}` step
- Fix: Write `{function}({word})` to call the function on the column `{word}`, or `{function} | {word} as ...` to start the step.

### ERR-SYNTAX

The query cannot be read. The parser stopped at a token it could not fit into the query, and no more specific code describes the mistake. The message is the parser's own; the position is the token it stopped at, and `error.context` shows the query text around it.

- Message: {message}
- Fix: Correct the query at the position given. The usual causes are a missing comma or operator, an unclosed parenthesis or quote, and a misspelled step name.

### ERR-TARGET-CALENDAR-INTERVAL-TYPE-UNKNOWN

Month or year arithmetic on a value of unknown type on BigQuery. BigQuery adds a month or a year to a DATE or DATETIME but not to a TIMESTAMP, which ASQL converts to DATETIME for the arithmetic and back. Which form to write depends on the operand's type, and a wrong guess is a query BigQuery rejects.

- Message: Can't compile month/year arithmetic on BigQuery for `{operand}`: its type is unknown, and BigQuery handles TIMESTAMP and DATE differently
- Fix: Declare the column's type in the schema, or cast it (`{operand}::DATE`, `{operand}::TIMESTAMP`).

### ERR-TARGET-DISTINCT-ON-ORDER

A `distinct on` sorted by a key PostgreSQL cannot sort by again. PostgreSQL wants the `DISTINCT ON` expressions to lead the `ORDER BY`: `order by x distinct on (g)` is sorted by `g, x` there, which keeps the same row for each `g`, and a `SELECT` around it sorts the rows by `x`. That `SELECT` reads `x` from the rows by its name. Under a `*` whose columns are not known, a name that a named column of the rows has too (an alias that shadows the key), or a column of one table of a join, could be another column, and ASQL stops.

- Message: The rows of `distinct on` are sorted by `{key}`, and PostgreSQL sorts them by the `on` keys first: the rows are sorted again after, by `{key}` read from the rows, where its name could be another column of theirs
- Fix: Select the key under a name of its own and sort by that (`select ..., t.id as tid order by tid desc distinct on (g)`), or pass `schema=`.

### ERR-TARGET-EVALUATES-TWICE

The target's SQL would evaluate a value more than once. Some databases have no function for what ASQL means, and the SQL that gives the same answer names a value several times: `max(a, b)` on MySQL is `GREATEST(COALESCE(a, b), COALESCE(b, a))`, so that a NULL is ignored, and a difference in months compares its two dates part by part. A column or `now()` is the same each time. `random()`, `uuid()` and a subquery are not: two calls of `random()` are two numbers, and the larger of two draws is not the draw. ASQL counts the value in the SQL the target is given and stops when it stands there more often than in the query. A column computed in an earlier step is evaluated once per row.

- Message: {what} on {target} evaluates each value more than once, and `{value}` is {reason}
- Fix: Compute it in a step before, under a name, and use the name: `select *, {value} as once`, then `once` where `{value}` stood.

### ERR-TARGET-INTERVAL-NEEDS-TYPE

An interval added to a value SQLite cannot tell is a date or a timestamp. SQLite has no interval type. `d + 7 days` compiles to `DATE(d, '7 DAY')` when `d` is a date and to `DATETIME(d, '7 DAY')` when it is a timestamp; the first returns a date, so on a timestamp it would drop the time, and the second would add a time to a date. A column says neither, so the cast has to. An interval subtracted from `now()`, as in `created_at >= 7 days ago`, needs none.

- Message: {target} adds an interval with DATE() or DATETIME(), and the type of the value it is added to or subtracted from is not written: DATE() would drop the time of a timestamp
- Fix: Cast the value: `order_date::date + 7 days` for a date, `created_at::timestamp + 7 days` for a timestamp.

### ERR-TARGET-NESTED-DIFFERENCES

Date differences inside one another, on a target that spells them out. Where the database has no function that counts whole months, ASQL writes the count out from the parts of both dates, naming each date some seven times. A month difference whose own argument is a month difference is that many times the SQL again; past two levels ASQL stops and asks for the inner one as a column.

- Message: Differences in months or years inside one another, {depth} deep: on {target} each one writes its values several times, so the SQL multiplies at every level
- Fix: Compute the inner difference in a step before, under a name: `select *, datediff(end_date, start_date, month) as x`, then use `x`.

### ERR-TARGET-NO-ARG-MAX

The target dialect has no arg_max / arg_min. `first(x order by k)` and `last(...)` in an aggregate block are `ARG_MIN` / `ARG_MAX`: the value of one column on the row where another is smallest or largest. Dialects without the function and without an ordered `ARRAY_AGG` to take the first element of have no aggregate that does this.

- Message: {target} has no {function}(): `{written}`, one value for each group, cannot be compiled for it
- Fix: Use a window (`first(x order by k) over g`) or a correlated subquery instead.

### ERR-TARGET-NO-COMPREHENSION

The target dialect cannot express a list comprehension. `[x * 2 for x in xs]` compiles to `list_transform` / `transform` with a lambda where the dialect has them, and to an `ARRAY(SELECT ... FROM UNNEST(...))` subquery elsewhere. MySQL, SQLite, Redshift and T-SQL have neither form.

- Message: {target} cannot express the list comprehension `[{written}]`: it has neither array functions that take a lambda nor an array subquery over UNNEST
- Fix: Unnest the array into rows in a query of its own and aggregate them back, or compute the list before loading.

### ERR-TARGET-NO-DATE-SPINE

The target dialect cannot generate a date spine. `spine by month(created_at)` builds the list of every month in range with the database's series generator (`generate_series`, `GENERATE_DATE_ARRAY`, ...). Dialects without one would need a recursive query or a numbers table that ASQL does not assume exists.

- Message: A date spine needs a series generator, which {target} does not have
- Fix: Join a calendar table instead, or spine a column whose values exist in the data (`spine by region`).

### ERR-TARGET-NO-EXPLODE

The target dialect has no arrays to turn into rows. `explode tags as tag` gives one row per element of the array `tags`, which is `UNNEST` (or `FLATTEN`, `EXPLODE`) on the databases that have arrays. SQLite has none: a list there is text, or JSON that only `json_each` reads, with other columns than an unnested array has. Rows in a second table, joined, are the same data on every dialect.

- Message: {target} has no array type and no UNNEST: `explode` cannot be compiled for it
- Fix: Keep the elements as rows of a table of their own and join it: `from posts & post_tags on post_tags.post_id = posts.id`.

### ERR-TARGET-NO-FILL

The target dialect cannot skip NULLs in a window. `fill_forward(x)` is the last value of `x` that is not NULL, up to the current row: `LAST_VALUE(x IGNORE NULLS)` over the rows so far, and `fill_backward` is `FIRST_VALUE` over the rows that follow. PostgreSQL, MySQL and SQLite have no IGNORE NULLS, and without it the function returns the current row's own value, NULLs included. The same result takes two steps there: a running `count(x)` goes up by one at each value that is not NULL, so it numbers the runs a value fills, and the one value of a run is its `max`. Partition both windows alike to fill within groups, and write the fill's own `nulls first` / `nulls last` in the count's ordering.

- Message: {target} has no IGNORE NULLS in a window function, needed by {written}{others}
- Fix: Write each fill as two steps. First number the runs of rows one value fills: an `extend` with a `count` of the value over the fill's own window (its `partition by` and its `order by`). Then, in the next step, take the `max` of the value over the fill's partition and that count. For a fill backward the count runs over the ordering reversed: each key's direction turned round (`desc` for `asc`, `asc` for `desc`) and its NULLs at the other end (`nulls first` for `nulls last`, `nulls last` for `nulls first`). The functions reference shows both under "Gap-Filling Functions": https://analyticsql.com/reference/functions.html#gap-filling-functions

### ERR-TARGET-NO-PIVOT

The target dialect has no PIVOT. `pivot sum(amount) by region values ('east', 'west')` compiles to the `PIVOT` clause of DuckDB, BigQuery and Snowflake. PostgreSQL, MySQL and SQLite have no such clause. What it computes is one aggregate per listed value, grouped by the remaining columns, and that can be written out on any dialect.

- Message: {target} has no PIVOT: `pivot` cannot be compiled for it
- Fix: Write one aggregate per value in a `group by` block, each over the rows of its value: `group by day (sum(case when region = 'east' then amount end) as east, sum(case when region = 'west' then amount end) as west)`.

### ERR-TARGET-NO-TIME-ZONES

The target dialect has no time zones. `created_at::PST` reads a timestamp in a time zone, with the zone's daylight-saving rules. SQLite stores dates as text and knows two zones only, UTC and the one of the machine it runs on, so the same query would return other hours on another machine.

- Message: {target} has no time zones: a value cannot be moved to one (`created_at::UTC`)
- Fix: Where the offset is fixed, shift the value by it: `created_at::timestamp - 8 hours`. A zone with daylight saving has no fixed offset: convert the values before loading them.

### ERR-TARGET-NO-TRY-CAST

The target dialect has no cast that returns NULL on failure. `try_cast(x as type)` is NULL for a value that does not convert. DuckDB, BigQuery (`SAFE_CAST`), Snowflake and Redshift have such a cast; PostgreSQL, MySQL and SQLite do not. A plain `CAST` fails on the rows `try_cast` is there for (on SQLite it returns 0, or the number the text starts with), so the compiler does not pick it.

- Message: {target} has no try_cast{why}
- Fix: Write a plain cast (`{cast}`) where the input is clean, or test the value first (`{test} ? {cast} : null`{kept}).

### ERR-TARGET-NOT-COVERED

ASQL does not know how the target dialect does this. What a query means is the same on every database, and the SQL that gives that meaning is not: one database's `LIKE` ignores case, another's date difference counts the boundaries crossed, a third's week number starts on Sunday. For each such construct ASQL holds a table of how each target dialect does it. A dialect with no entry gets the form the SQL standard defines, where there is one (`LIKE ... ESCAPE`, `EXTRACT(MONTH FROM d)`). Where there is none (a week number, a date difference, a regular expression) it is refused: the SQL another database gets could run there and return different rows.

- Message: {what} cannot be compiled for {target}: ASQL has an entry for how {known} do it, and none for {target}
- Fix: Compile for one of {known}, or write that part in {target}'s own SQL.

### ERR-TARGET-ORDER-KEY-NEEDS-SCHEMA

An ordering carried through a stage on a dialect without `* EXCLUDE`. A step that reads the rows so far as a table (a `where` after a `limit`, a window step after a `select`) reads them from a stage, and a stage has no order: the ordering is given again on the query that reads it. A key that is not a column of those rows (`order by customers.name` over a join's `*`, `order by x select -x as x`) is carried in a column added for it and left out of the result. With a `*` that takes `* EXCLUDE (...)` on DuckDB, BigQuery and Snowflake; for the other dialects ASQL has to list the remaining columns, and can only do that when the schema names them.

- Message: The rows are sorted by `{key}`, which the rows of the next step do not have under that name, so it is carried in a column of its own; {target} cannot leave that column out of `*` without a schema
- Fix: Pass `schema=`, or list the columns in a `select` before the step, or sort by a column the rows keep (`select ..., customers.name as customer order by customer`).

### ERR-TARGET-REGEXP-FLAGS

The target's REGEXP_REPLACE takes no flags argument. A fourth argument of text is the flags on DuckDB and PostgreSQL. Other engines read that argument as the position to start at (Snowflake, MySQL, Oracle), take three arguments (BigQuery), or have no flags at all, so the same SQL fails there or runs without the flag. A pattern that spells out what the flag would say (`[A-Za-z]` for ignoring case) is read the same by all of their regular expressions. A flag at the start of the pattern (`(?i)` to ignore case, `(?s)` for a dot that matches a newline) is documented for DuckDB, PostgreSQL, BigQuery, MySQL 8, Spark, Databricks, Trino and ClickHouse. It is not for Snowflake, Oracle or Redshift, which take case-insensitivity only as a parameter after the position and occurrence: ASQL writes `(?i)` there as part of the pattern, unchanged, and what the engine makes of it has not been checked. `'g'` alone is not a flag: `regexp_replace` replaces every match on every target.

- Message: `regexp_replace(..., '{flags}')`: {target}'s REGEXP_REPLACE does not take flags as its fourth argument
- Fix: Say in the pattern what the flag would, which any regular expression reads: for `i`, both cases (`'[A-Za-z]+'`); for `s`, `[\s\S]` where `.` should match a newline. Where the engine's documentation has flags inside the pattern (BigQuery, MySQL 8, Spark, Databricks, Trino, ClickHouse), put them at its start: `'(?{flags})...'`.

### ERR-TARGET-STAR-COLUMN-CASE

A quoted name differs by case from a column a `*` is listed as. A dialect that reads an unquoted name in upper case (Oracle) has `"date"` and `"DATE"` as two columns. Where ASQL writes a `*` as its columns there, a column the step itself does not name is listed from the schema, and a schema's lower-case `date` cannot say which of the two the table has: it is taken as what an unquoted name reads, `"DATE"`. A quoted name elsewhere in the query that differs from it by case alone (a later step's `` `date` ``) would then name a column the list does not return, so the query is refused instead. ASQL does not work out whether that name refers to this column: the same name quoted for another table's column is refused too, and naming the columns in the step always compiles.

- Message: The rows of {step} are chosen by a row-number column on {target}, so their `*` is written as its columns, one of them {listed}; the query also names {written}, which is another column on {target}
- Fix: If {written} is a column of that step's rows, name the columns in the step instead of `*`, {written} among them, or spell the column in the schema in the case the database has it. If it is another table's column or an alias, name the step's columns instead of `*` all the same: the list is then yours, and nothing is compared.

### ERR-TARGET-STAR-DUPLICATE-COLUMN

Two columns of one name under a `*` the dialect has to list. A dialect without `QUALIFY` (PostgreSQL, MySQL, SQLite) computes the row number of `per ... first by`, `deduplicate by` and `sample ... per` in a column of a subquery, and one without `DISTINCT ON` does the same for `distinct on`. The query around it lists the columns to return by name, so that the row number is not one of them. After a join, `*` can hold two columns of one name (`orders.id` and `customers.id`), and a name that means two columns cannot be read from the subquery.

- Message: The rows of {step} have two columns named `{name}`; on {target} they are chosen by a row-number column in a subquery, whose columns can only be read by name
- Fix: Select the columns before the step, each under a name of its own (`select orders.id as order_id, customers.id as customer_id, ...`).

### ERR-TARGET-STAR-NEEDS-SCHEMA

A `*` that leaves a column out, on a dialect without `* EXCLUDE`. DuckDB, BigQuery and Snowflake can write `* EXCEPT (password)`. For the other dialects ASQL expands `*` to the remaining columns, and it can only do that when the schema lists the table's columns. That is what `except`, `rename` and `replace` need there. So does a `*` after `per ... first by`, `deduplicate by`, `sample ... per` or `distinct on` on a dialect that has no `QUALIFY` or no `DISTINCT ON` (PostgreSQL, MySQL, SQLite): the rows are chosen by a row number computed in a column of a subquery, and `*` around it would return that column, one more than the same query returns on DuckDB. A `select` that names the columns, before or after the step, needs no schema.

- Message: {what} a schema on {target}, which cannot exclude columns from `*`
- Fix: Pass `schema=`, or list the columns in `select`.

### ERR-TARGET-UNSUPPORTED

The target dialect cannot express part of the query. The query parsed and every rewrite applied, and the SQL generator for the target dialect then met a construct the dialect has no syntax for. The alternative would be SQL without that part, which runs and answers a different question, so ASQL stops. The message quotes the generator's description of the construct.

- Message: {target} cannot express part of this query: {feature}
- Fix: Rewrite that part with constructs {target} has, or compile for a dialect that supports it.

### ERR-TRAILING-COMMA

A list ends with a comma. A list of columns or expressions ends in a comma with nothing after it, as in `select a, b,` or `group by region, ( # )`. A trailing comma is usually what is left of a deleted item, or a sign that one is missing, so ASQL asks instead of ignoring it.

- Message: Trailing comma: expected another expression after the `,` before {before}
- Fix: Remove the comma, or write the expression that should follow it.

### ERR-UNCLOSED

A parenthesis or bracket is not closed. An aggregate block, a call or a list comprehension was opened and the parser reached something that cannot be inside it before the closing `)` or `]`. The position is the first token that does not belong; the missing closer goes before it.

- Message: Expected `{closer}` to close {opened}
- Fix: Add `{closer}` where {opened} ends.

### ERR-UNCLOSED-QUOTE

A quote that is never closed. A string, or a quoted name, runs to the end of the query: its closing quote is missing, or a quote inside it ended it early and the next one opened another. The position is the quote that was left open.

- Message: The {quote} opened here has no closing {quote}
- Fix: Add the closing {quote}. Inside a string, a single quote is written twice (`'it''s'`).

### ERR-UNEXPECTED-TOKEN

A token that does not belong where it is. A step's expressions were read and something was left before the next step: `where x = 1 foo`, `select a b c`, `select a, , b`. ASQL does not skip what it cannot place, since that would turn a typo into a different query.

- Message: Unexpected {found}: expected {expected}
- Fix: Remove {found}, or write {expected} before it.

### ERR-UNIT-OF-DIFFERENCE

`days(...)` of something that is not a difference of two dates. `days(shipped_at - ordered_at)` is the whole days elapsed from `ordered_at` to `shipped_at`: the same count as `datediff(shipped_at, ordered_at, day)`, on every database. Databases disagree on what a subtraction of two dates is (a number of days, an interval, an error), so ASQL reads the two dates out of the subtraction and never asks the database for the difference itself. For that it has to see them: the argument is one subtraction, not a column that holds an interval.

- Message: {name}() counts the whole {unit}s between two dates, written as their difference, and was given {arguments}
- Fix: Write `{name}(end - start)`, or the same as `datediff(end, start, {unit})` or `{name}_between(end, start)`. To truncate a date to its {unit}, the function is `{unit}(d)`.

### ERR-UNKNOWN-SETTING

SET names a setting ASQL does not have. `SET name = value;` before a query sets a compiler option for the statements that follow. It is not passed to the database, so a name ASQL does not declare would do nothing; it is reported instead.

- Message: Unknown setting '{setting}'
- Fix: Use the name of an ASQL setting (see the settings reference). `SET` changes how ASQL compiles the statements after it; a database session setting belongs in the session, not in the query.

### ERR-UNKNOWN-STEP

A word where a pipeline step was expected. A query is `from` and a list of steps, each starting with its word: `where`, `select`, `group by`, `order by`, `limit`. A word that is none of them is read as a name where a name can stand (`from users wher` names the table `wher`), and the query stops making sense at the next token (`age`, in `from users wher age > 30`). Where such a word is one or two letters from a step word, the error is at the word and names that step. The step words are those of the language as it is loaded, a plugin's included.

- Message: `{word}` is not a pipeline step; `{step}` is
- Fix: Write `{step}` in place of `{word}`.

### ERR-WHEN-BARE-VALUE

A value where a `when` branch needs a test. A branch of `when` is one value, compared with the left side of the first branch (`when n is 1 then 'one', 2 then 'two'`), or a condition. In a condition every side of `and`, `or` and `not` is a test: a comparison, or a column or call that is a boolean. A number or string there is not compared with anything, and `2 or 3` is true for every row, so it is refused.

- Message: `{found}` in a `when` branch joins the value `{value}` with `and`, `or` or `not`, which tests nothing; write {instead}
- Fix: Write {instead}. For one of several values write `in`, as in `in (2, 3) then`.

### ERR-WINDOW-NEEDS-ORDER

A running, rolling or prior/next window has no ordering. A running total, a rolling average and `prior()` / `next()` depend on the order of the rows. ASQL takes it from the `order by` of the step the function is in, or of the rows that step reads (`group by ... order by month` and then `extend running_sum(revenue)`), unless the function has its own `over (order by ...)`. Without any of these the database may read the rows in any order, and the result would look plausible and change from run to run.

- Message: {function} needs an ordering, and the query has no `order by`
- Fix: Add an `order by` step before or after the step that holds the function, or write an explicit `over (order by ...)` on the function.

### ERR-WINDOW-ORDER-COLUMN-DROPPED

The ordering a window needs is by a column its rows do not have. A running or rolling window and `prior()` / `next()` take the ordering of the rows they read. In one pipeline the rows of each step stay in the order of the `order by` before it, even past a `select` or `except` that drops the column or a `replace` that gives its name to another: the compiler carries the key along. The rows of a query in parentheses (`from (from t order by d select a) ...`) or of a stage read by its name are a table, and their query's ordering can be taken only by a column they still have.

- Message: {function} needs an ordering, and the `order by {order}` of the query its rows are read from is by a column those rows do not have
- Fix: Keep `{order}` in the `select` of that query, write its steps in the same pipeline as the function instead of in parentheses, or write an explicit `over (order by ...)` on the function.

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

### WARN-GROUP-KEY-NOT-SELECTED

A `select` after `group by` leaves a grouping key out. `group by country (count(*) as n)` returns `country` and `n`: the keys of a `group by` with a block are columns already. Without a block the `select` that follows is the whole projection, as in SQL, so `from users group by country select count(*) as n` returns one count for each country and nothing that says which country a count is of. That is now and then what is wanted (the counts alone, to average them in the next step), so the query compiles as written. A key counts as returned when the `select` has it under any name, reads it in an expression, or has `*`. The warning is for rows the statement returns: its own, a branch of its union, and those a stage, a `from (...)` or a join passes on. Nothing is said where a later step folds the rows again (it groups or aggregates them, pivots them or keeps the `distinct` ones), nor of a grouped query inside `in (...)`, `exists (...)` or a scalar subquery.

- Message: the rows are grouped by {keys}, and the `select` that follows does not return {keys}: no column says which group a row is
- Fix: Add {keys} to the `select`, or write the aggregates in a block after the keys in place of the `select`, which keeps every key: `group by country (count(*) as n)`. Leave the query as it is if the groups need no name.

### WARN-ORDER-READS-INPUT-COLUMN

An `order by` before a `select` reads the input column, not the output of that name. `from orders order by created_at select id, amount as created_at` has two columns called `created_at`: the one the table has and the one the select makes. Steps run in the order written, so the ordering is by the table's. Without a schema ASQL cannot check that the table has such a column, and tells you which one it took.

- Message: `order by {key}` is written before the step that names an output `{key}`: the ordering reads the input column `{key}`, not the output named `{key}`
- Fix: Move the `order by` after the `select` to order by the output named `{key}`; leave it where it is to order by the input column.

### WARN-RELATIVE-DATE-TYPE-UNKNOWN

Relative date compared with a column of unknown type on BigQuery. `7 days ago` compiles to CURRENT_TIMESTAMP minus an interval. Most databases compare that with a DATE column; BigQuery does not compare a DATE or DATETIME with a TIMESTAMP. When ASQL knows the column's type it counts from CURRENT_DATE or CURRENT_DATETIME instead. Without a type it assumes TIMESTAMP, which is right for TIMESTAMP columns and fails in BigQuery, with a type error, for the others.

- Message: {column} is compared with a relative date compiled as a TIMESTAMP, and the type of {column} is not known; BigQuery rejects the query if {column} is a DATE or DATETIME
- Fix: Pass a schema that gives the type of {column}, cast it ({column}::date), or write `SET relative_date_type = date;` before the query.
