---
description: "Complete ASQL queries for common analytics tasks, each shown with the SQL it compiles to for different database dialects."
---

# Analytic SQL Examples

Real-world examples of Analytic SQL queries. Each example shows the Analytic SQL syntax alongside the generated SQL for different database dialects.

**Try these queries yourself:** [play.analyticsql.com](https://play.analyticsql.com)

## Table of Contents

1. [Basic Queries](#basic-queries)
2. [Filtering](#filtering)
3. [Aggregations](#aggregations)
4. [Sorting and Limiting](#sorting-and-limiting)
5. [Complex Queries](#complex-queries)

---

## Basic Queries

### Simple FROM

=== "ASQL"
    ```asql-play
    from users
    ```

=== "PostgreSQL"
    ```sql
    SELECT * FROM users
    ```

=== "MySQL"
    ```sql
    SELECT * FROM users
    ```

=== "BigQuery"
    ```sql
    SELECT * FROM users
    ```

=== "Snowflake"
    ```sql
    SELECT * FROM users
    ```

### FROM with WHERE

=== "ASQL"
    ```asql-play
    from users
    where status = "active"
    ```

=== "PostgreSQL"
    ```sql
    SELECT * FROM users WHERE status = 'active'
    ```

=== "MySQL"
    ```sql
    SELECT * FROM users WHERE status = 'active'
    ```

=== "BigQuery"
    ```sql
    SELECT * FROM users WHERE status = 'active'
    ```

=== "Snowflake"
    ```sql
    SELECT * FROM users WHERE status = 'active'
    ```

### FROM with SELECT

=== "ASQL"
    ```asql-play
    from users
    select name, email
    ```

=== "PostgreSQL"
    ```sql
    SELECT name, email FROM users
    ```

=== "MySQL"
    ```sql
    SELECT name, email FROM users
    ```

=== "BigQuery"
    ```sql
    SELECT name, email FROM users
    ```

=== "Snowflake"
    ```sql
    SELECT name, email FROM users
    ```

### FROM WHERE SELECT

=== "ASQL"
    ```asql-play
    from users
    where status = "active"
    select name, email
    ```

=== "PostgreSQL"
    ```sql
    SELECT name, email FROM users WHERE status = 'active'
    ```

=== "MySQL"
    ```sql
    SELECT name, email FROM users WHERE status = 'active'
    ```

=== "BigQuery"
    ```sql
    SELECT name, email FROM users WHERE status = 'active'
    ```

=== "Snowflake"
    ```sql
    SELECT name, email FROM users WHERE status = 'active'
    ```

---

## Filtering

### Comparison Operators

**ASQL:**
```asql-play
from users
where age < 18
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE age < 18
```

**ASQL:**
```asql-play
from users
where age > 65
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE age > 65
```

**ASQL:**
```asql-play
from users
where age >= 18
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE age >= 18
```

**ASQL:**
```asql-play
from users
where status != "inactive"
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE status <> 'inactive'
```

### NULL Checks

**ASQL:**
```asql-play
from users
where email is null
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE email IS NULL
```

**ASQL:**
```asql-play
from users
where email is not null
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE email IS NOT NULL
```

### Logical Operators

**ASQL:**
```asql-play
from users
where status = "active"
    and age >= 18
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE status = 'active' AND age >= 18
```

**ASQL:**
```asql-play
from users
where status = "active"
    or status = "pending"
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE status = 'active' OR status = 'pending'
```

**ASQL:**
```asql-play
from users
where not status = "inactive"
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE NOT status = 'inactive'
```

### Multiple Conditions

**ASQL:**
```asql-play
from users
where status = "active"
    and age >= 18
    and email is not null
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE status = 'active' AND age >= 18 AND email IS NOT NULL
```

### IN Operator

**ASQL:**
```asql-play
from users
where status in ("active", "pending", "verified")
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE status IN ('active', 'pending', 'verified')
```

**ASQL:**
```asql-play
from users
where age in (18, 19, 20, 21)
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE age IN (18, 19, 20, 21)
```

### NOT IN Operator

**ASQL:**
```asql-play
from users
where status not in ("inactive", "deleted", "banned")
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users WHERE NOT status IN ('inactive', 'deleted', 'banned')
```

---

## Aggregations

### GROUP BY with COUNT (#)

**ASQL:**
```asql-play
from users
group by country ( # as total_users )
```

**SQL (PostgreSQL):**
```sql
SELECT country, COUNT(*) AS total_users FROM users GROUP BY country
```

### GROUP BY with SUM

**ASQL:**
```asql-play
from sales
group by region ( sum(amount) as revenue )
```

**SQL (PostgreSQL):**
```sql
SELECT region, SUM(amount) AS revenue FROM sales GROUP BY region
```

### GROUP BY with AVG

**ASQL:**
```asql-play
from users
group by country ( avg(age) as avg_age )
```

**SQL (PostgreSQL):**
```sql
SELECT country, AVG(age) AS avg_age FROM users GROUP BY country
```

### Multiple Aggregations

**ASQL:**
```asql-play
from sales
group by region (
    sum(amount) as revenue,
    # as orders,
    avg(amount) as avg_order
)
```

**SQL (PostgreSQL):**
```sql
SELECT region, SUM(amount) AS revenue, COUNT(*) AS orders, AVG(amount) AS avg_order
FROM sales
GROUP BY region
```

### Multiple Grouping Columns

**ASQL:**
```asql-play
from sales
group by region, month(sale_date) as month ( sum(amount) as revenue )
```

**SQL (PostgreSQL):**
```sql
SELECT
  sales.region AS region,
  DATE_TRUNC('MONTH', sales.sale_date) AS month,
  SUM(sales.amount) AS revenue
FROM sales
GROUP BY
  sales.region,
  month
```

### GROUP BY with WHERE

**ASQL:**
```asql-play
from sales
where extract(year from sale_date) = 2024
group by region ( sum(amount) as revenue )
```

**SQL (PostgreSQL):**
```sql
SELECT
  sales.region AS region,
  SUM(sales.amount) AS revenue
FROM sales
WHERE
  EXTRACT(YEAR FROM sales.sale_date) = 2024
GROUP BY
  sales.region
```

### All Aggregation Functions

**ASQL:**
```asql-play
from sales
group by region (
    sum(amount) as total_revenue,
    avg(amount) as avg_order,
    # as order_count,
    min(amount) as min_order,
    max(amount) as max_order
)
```

**SQL (PostgreSQL):**
```sql
SELECT
    region,
    SUM(amount) AS total_revenue,
    AVG(amount) AS avg_order,
    COUNT(*) AS order_count,
    MIN(amount) AS min_order,
    MAX(amount) AS max_order
FROM sales
GROUP BY region
```

---

## Sorting and Limiting

### SORT Ascending

**ASQL:**
```asql-play
from users
order by name
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users ORDER BY name ASC
```

### SORT Descending

**ASQL:**
```asql-play
from users
order by -created_at
```

**SQL (PostgreSQL):**
```sql
SELECT
  users.id AS id,
  users.user_id AS user_id,
  users.name AS name,
  users.email AS email,
  users.phone AS phone,
  users.domain AS domain,
  users.country AS country,
  users.region AS region,
  users.city AS city,
  users.timezone AS timezone,
  users.status AS status,
  users.is_active AS is_active,
  users.age AS age,
  users.gender AS gender,
  users.channel AS channel,
  users.source AS source,
  users.campaign AS campaign,
  users.created_at AS created_at,
  users.updated_at AS updated_at,
  users.signup_date AS signup_date,
  users.last_login AS last_login,
  users.deleted_at AS deleted_at,
  users.password_hash AS password_hash,
  users.internal_notes AS internal_notes
FROM users
ORDER BY
  users.created_at DESC NULLS LAST
```

### Multiple Sort Columns

**ASQL:**
```asql-play
from users
order by -created_at, name
```

**SQL (PostgreSQL):**
```sql
SELECT
  users.id AS id,
  users.user_id AS user_id,
  users.name AS name,
  users.email AS email,
  users.phone AS phone,
  users.domain AS domain,
  users.country AS country,
  users.region AS region,
  users.city AS city,
  users.timezone AS timezone,
  users.status AS status,
  users.is_active AS is_active,
  users.age AS age,
  users.gender AS gender,
  users.channel AS channel,
  users.source AS source,
  users.campaign AS campaign,
  users.created_at AS created_at,
  users.updated_at AS updated_at,
  users.signup_date AS signup_date,
  users.last_login AS last_login,
  users.deleted_at AS deleted_at,
  users.password_hash AS password_hash,
  users.internal_notes AS internal_notes
FROM users
ORDER BY
  users.created_at DESC NULLS LAST,
  users.name NULLS FIRST
```

### TAKE/LIMIT

**ASQL:**
```asql-play
from users
limit 10
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users LIMIT 10
```

### GROUP BY + SORT

**ASQL:**
```asql-play
from users
group by country ( # as total_users )
order by -total_users
```

**SQL (PostgreSQL):**
```sql
SELECT country, COUNT(*) AS total_users
FROM users
GROUP BY country
ORDER BY total_users DESC
```

### Complete Pipeline

**ASQL:**
```asql-play
from users
where status = "active"
group by country ( # as total_users )
order by -total_users
limit 10
```

**SQL (PostgreSQL):**
```sql
SELECT country, COUNT(*) AS total_users
FROM users
WHERE status = 'active'
GROUP BY country
ORDER BY total_users DESC
LIMIT 10
```

### Sort by Column (Descending)

**ASQL:**
```asql-play
from users
order by -updated_at
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users ORDER BY updated_at DESC
```

**ASQL:**
```asql-play
from users
order by -updated_at, name
```

**SQL (PostgreSQL):**
```sql
SELECT * FROM users ORDER BY updated_at DESC, name ASC
```

The `-` prefix makes it easy to order by by columns in descending order. It also works with function calls like `order by -month(created_at)`.

---

## Complex Queries

### Complex Analytics Query

**ASQL:**
```asql-play
from sales
where status = "completed" and amount > 100
group by region, month(sale_date) as month (
    sum(amount) as revenue,
    # as order_count,
    avg(amount) as avg_order
)
order by -revenue
limit 20
```

**SQL (PostgreSQL):**
```sql
SELECT
  sales.region AS region,
  DATE_TRUNC('MONTH', sales.sale_date) AS month,
  SUM(sales.amount) AS revenue,
  COUNT(*) AS order_count,
  AVG(sales.amount) AS avg_order
FROM sales
WHERE
  sales.status = 'completed' AND sales.amount > 100
GROUP BY
  sales.region,
  month
ORDER BY
  revenue DESC NULLS LAST
LIMIT 20
```

### User Analytics

**ASQL:**
```asql-play
from users
where status = "active" and age >= 18 and email is not null
group by country (
    # as total_users,
    avg(age) as avg_age
)
order by -total_users
```

**SQL (PostgreSQL):**
```sql
SELECT
    country,
    COUNT(*) AS total_users,
    AVG(age) AS avg_age
FROM users
WHERE status = 'active' AND age >= 18 AND email IS NOT NULL
GROUP BY country
ORDER BY total_users DESC
```

### Sales Report

**ASQL:**
```asql-play
from sales
where (status = "completed" or status = "pending")
    and amount >= 50
    and created_at is not null
group by category (
    sum(amount) as total_revenue,
    # as total_orders,
    avg(amount) as avg_order_value,
    max(amount) as max_order_value
)
order by -total_revenue
limit 10
```

**SQL (PostgreSQL):**
```sql
SELECT
  sales.category AS category,
  SUM(sales.amount) AS total_revenue,
  COUNT(*) AS total_orders,
  AVG(sales.amount) AS avg_order_value,
  MAX(sales.amount) AS max_order_value
FROM sales
WHERE
  (
    sales.status = 'completed' OR sales.status = 'pending'
  )
  AND sales.amount >= 50
  AND NOT sales.created_at IS NULL
GROUP BY
  sales.category
ORDER BY
  total_revenue DESC NULLS LAST
LIMIT 10
```

---

## Cohort Analysis

Cohort analysis tracks user behavior over time by grouping users by when they started. In ASQL, this is straightforward using computed columns and alias reuse.

### User Retention by Cohort

**ASQL:**
```asql-play
from events
join users
group by
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
order by cohort, period
```

ASQL's alias reuse lets you reference `cohort` immediately after defining it - no CTEs needed!

### Revenue Cohort with LTV

**ASQL:**
```asql-play
from orders
join customers
group by
  month(customers.first_order_date) as cohort,
  months_between(orders.order_date, customers.first_order_date) as period
(
  sum(total) as revenue,
  count(distinct orders.customer_id) as customers
)
select *,
  first(customers order by period) over cohort as cohort_size,
  running_sum(revenue) over cohort / cohort_size as ltv
order by cohort, period
```

### Retention with Percentages

**ASQL:**
```asql-play
from events
join users
group by
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
select *,
  first(active order by period) over cohort as cohort_size,
  round(active::numeric / cohort_size * 100, 1) as retention_pct
order by cohort, period
```

### Segmented Cohorts by Channel

**ASQL:**
```asql-play
from events
join users
group by
  users.channel,
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
order by channel, cohort, period
```

This creates cohorts segmented by acquisition channel, allowing you to compare retention across different channels.

---

## Try It Yourself

**The easiest way to try these examples is in the [Interactive Playground](https://play.analyticsql.com)**. Just copy any ASQL query from the examples above and paste it into the playground to see the generated SQL in real-time.

You can also use ASQL as a Python library:

```python
import asql

asql_query = """
from users
where status = "active"
group by country ( # as total_users )
order by -total_users
limit 10
"""

sql = asql.transpile(asql_query, write="postgres")[0]
print(sql)
```
