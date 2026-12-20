---
description: "def names an expression or a pipeline step in an ASQL query file; it is expanded at compile time and works the same on every warehouse."
---

# Definitions (`def`)

`def` gives a name to an expression you would otherwise repeat. It is ASQL's
answer to SQL functions and dbt macros: defined in the query file, expanded
when the query is compiled, and the same on every warehouse.

```asql-play
def safe_divide(a, b) = a / nullif(b, 0)

from orders
  group by region (
    sum(amount) as revenue,
    sum(discount) as discounts
  )
  extend safe_divide(discounts, revenue) as discount_rate
```

The definition itself produces no SQL. Each call is replaced by the body, with
the parameters replaced by the arguments.

## Why not a SQL function

| | `def` | `CREATE FUNCTION` / `CREATE MACRO` |
|---|---|---|
| Where it runs | Expanded at compile time | Created in the warehouse |
| Needs permission to create objects | No | Yes |
| Works on | Every target dialect | The one it was written for |

## Arguments are expressions

An argument is substituted as a whole, so it stays one operand wherever the
body uses it, and a call stays one operand wherever it is written:

```asql-play
def margin(price, cost) = (price - cost) / price

from products
  select
    name,
    100 * margin(sale_price + 1, cost) as margin_pct
```

Here `sale_price + 1` is divided as a unit, and `margin(...)` is multiplied as
a unit. Text-substitution macros get both of these wrong unless every use is
parenthesized by hand.

## The body is ASQL

Anything an expression can be: ASQL's date syntax, `when`, other functions,
and definitions that came before it.

```asql-play
def is_recent(d) = d > 30 days ago
def net(amount, discount) = amount - discount
def net_rate(amount, discount) = net(amount, discount) / nullif(amount, 0)

from orders
  where is_recent(created_at)
  select id, net(amount, discount) as net_amount, net_rate(amount, discount) as rate
```

## A pipeline as the body

A parenthesized pipeline makes a parameterized source:

```asql-play
def big_orders(minimum) = (from orders where amount > minimum)

from big_orders(500)
  group by region ( # as orders )
```

It can be used wherever a subquery can, including `in`:

```asql-play
def big_spenders(minimum) = (from orders where amount > minimum select customer_id)

from customers
  where id in big_spenders(1000)
  select name, tier
```

## Pipeline steps as the body

When the body starts with a step keyword, the definition is a step. It is used
in a pipeline as `name(arguments)`:

```asql-play
def latest_per(keys, sort_key) = per keys first by sort_key
def paid() = where status = "paid"

from orders
  paid()
  latest_per(customer_id, -created_at)
  select customer_id, amount, created_at
```

A body can hold several steps, and each is staged exactly as if it had been
written at the point of use:

```asql-play
def top_by(key, n) =
  group by key ( sum(amount) as total )
  order by -total
  limit n

from orders
  where status = "paid"
  top_by(region, 3)
```

Arguments to a step are placed into its body like this:

- `[a, b]` is a list, placed as `a, b`. Use it where the step takes several
  columns: `latest_per([customer_id, region], -created_at)`.
- A single name, call or parenthesized expression is placed as written, with
  an optional leading `-` kept as the sort direction.
- Any other expression is parenthesized, so `over(1 + 1)` in
  `where amount > n * 2` compares against `(1 + 1) * 2`.

A step body runs to the start of the query (`from` or `with`) or to the next
`def`. The parentheses are required at the use, also with no arguments
(`paid()`).

## Rules

- A definition must come before its first use, and applies to every statement
  after it in the file.
- Each call must pass exactly the parameters the definition names.
- A definition cannot call itself.
- A call is replaced by the definition's body, so a definition that uses
  another one twice is twice its size, and ten such levels a thousand times.
  What the definitions of one statement expand to is limited (50,000 syntax
  nodes by default, the `max_def_expansion` setting), and definitions may
  stand on each other 50 levels deep; past either, the query is an error that
  names the definition. Compute a value that is needed several times once,
  in an earlier step (`extend ... as name`), and pass the column.
- A step definition cannot take the name of an existing step (`where`,
  `sample`, ...).
- A parameter is replaced wherever its name appears as a bare word in the
  body, so do not name a parameter after a column or a word the body needs.
- A parameter cannot be the count of a relative date: `7 days ago` takes a
  number as written, so `def recent(n) = d > n days ago` does not parse
  (whatever the parameter is called). Write `def recent(n) = days_since(d) < n`.
- A name that ASQL already defines (`month`, `days_since`, ...) or that the
  file already defined cannot be defined again. A plain SQL function name can:
  the definition is used in place of the warehouse's function.
- Parameter names are matched case-insensitively against bare column names in
  the body. Write `t.amount` or `` `amount` `` to mean a column that shares a
  parameter's name.

## Sharing definitions across files

A definition lives in the file it is written in. To share a set, put the
`def` statements in a file of their own and name it as a plugin:

```asql
-- macros.asql
def safe_divide(a, b) = a / nullif(b, 0)
def paid() = where status = "paid"
```

```python
asql.transpile(query, plugins=["macros.asql"])
```

or list it in `asql.config.yaml`, where a relative path is resolved against
the config file:

```yaml
plugins:
  - macros.asql
```

A shared file may hold only `def` statements. A query file can build on the
shared definitions but cannot redefine one. For definitions that need logic,
see [Extending ASQL](../learn-more/plugins.md).
