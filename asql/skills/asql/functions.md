# ASQL functions

The functions ASQL adds. Every function of the target dialect also works,
written as in SQL (`coalesce`, `upper`, `row_number() over (...)`).

"Also written" lists other names for the function and its paren-free forms,
where `x` is the argument: `month x` and `month_x` both mean `month(x)`.

## Date truncation

Each gives the start of the period as a date or timestamp. For the number
(month 1-12), use `month of year x` and the other `... of ...` operators.

| Function | Also written | What it does | Example |
|---|---|---|---|
| `year` | `year x`, `year_x` | Truncate a date or timestamp to the start of its year. | `from orders group by year(created_at) (sum(amount) as revenue)` |
| `quarter` | `quarter x`, `quarter_x` | Truncate a date or timestamp to the start of its quarter. | `from orders group by quarter(created_at) (sum(amount) as revenue)` |
| `month` | `month x`, `month_x` | Truncate a date or timestamp to the start of its month. | `from orders group by month(created_at) (sum(amount) as revenue)` |
| `week` | `week x`, `week_x` | Truncate a date to the start of its week (the `week_start` setting says Monday or Sunday). | `from orders group by week(created_at) (sum(amount) as revenue)` |
| `week_monday` | `week_monday x`, `week_monday_x` | Truncate a date to the Monday that starts its week. | `from orders group by week_monday(created_at) (sum(amount) as revenue)` |
| `week_sunday` | `week_sunday x`, `week_sunday_x` | Truncate a date to the Sunday that starts its week. | `from orders group by week_sunday(created_at) (sum(amount) as revenue)` |
| `day` | `day x`, `day_x` | Truncate a date or timestamp to the start of its day. | `from orders group by day(created_at) (sum(amount) as revenue)` |
| `hour` | `hour x`, `hour_x` | Truncate a date or timestamp to the start of its hour. | `from orders group by hour(created_at) (sum(amount) as revenue)` |
| `minute` | `minute x`, `minute_x` | Truncate a date or timestamp to the start of its minute. | `from orders group by minute(created_at) (sum(amount) as revenue)` |
| `second` | `second x`, `second_x` | Truncate a date or timestamp to the start of its second. | `from orders group by second(created_at) (sum(amount) as revenue)` |

## Time since and until

| Function | Also written | What it does | Example |
|---|---|---|---|
| `days_since` | `day_since`, `days since x`, `days_since_x` | The number of days from a date to now. | `from users where days_since(last_login) > 30` |
| `days_until` | `day_until`, `days until x`, `days_until_x` | The number of days from now to a date. | `from orders select id, days_until(estimated_delivery) as days_left` |
| `weeks_since` | `week_since`, `weeks since x`, `weeks_since_x` | The number of weeks from a date to now. | `from users where weeks_since(last_login) > 30` |
| `weeks_until` | `week_until`, `weeks until x`, `weeks_until_x` | The number of weeks from now to a date. | `from orders select id, weeks_until(estimated_delivery) as weeks_left` |
| `months_since` | `month_since`, `months since x`, `months_since_x` | The number of months from a date to now. | `from users where months_since(last_login) > 30` |
| `months_until` | `month_until`, `months until x`, `months_until_x` | The number of months from now to a date. | `from orders select id, months_until(estimated_delivery) as months_left` |
| `years_since` | `year_since`, `years since x`, `years_since_x` | The number of years from a date to now. | `from users where years_since(last_login) > 30` |
| `years_until` | `year_until`, `years until x`, `years_until_x` | The number of years from now to a date. | `from orders select id, years_until(estimated_delivery) as years_left` |
| `hours_since` | `hour_since`, `hours since x`, `hours_since_x` | The number of hours from a date to now. | `from users where hours_since(last_login) > 30` |
| `hours_until` | `hour_until`, `hours until x`, `hours_until_x` | The number of hours from now to a date. | `from orders select id, hours_until(estimated_delivery) as hours_left` |
| `minutes_since` | `minute_since`, `minutes since x`, `minutes_since_x` | The number of minutes from a date to now. | `from users where minutes_since(last_login) > 30` |
| `minutes_until` | `minute_until`, `minutes until x`, `minutes_until_x` | The number of minutes from now to a date. | `from orders select id, minutes_until(estimated_delivery) as minutes_left` |
| `seconds_since` | `second_since`, `seconds since x`, `seconds_since_x` | The number of seconds from a date to now. | `from users where seconds_since(last_login) > 30` |
| `seconds_until` | `second_until`, `seconds until x`, `seconds_until_x` | The number of seconds from now to a date. | `from orders select id, seconds_until(estimated_delivery) as seconds_left` |

## Aggregates

Inside `group by keys ( ... )`, or in `select` for a total over all rows.
`#` is `count(*)` and `## x` is `count(distinct x)`.

| Function | Also written | What it does | Example |
|---|---|---|---|
| `sum` | `total`, `sum x`, `sum_x` | Sum of a column; also written `sum amount` or `sum_amount`. | `from orders group by region (sum(amount) as amount)` |
| `avg` | `average`, `avg x`, `avg_x` | Average of a column; also written `avg amount` or `avg_amount`. | `from orders group by region (avg(amount) as amount)` |
| `count` | `count x`, `count_x` | Number of rows with a value (`#` counts every row); also written `count amount` or `count_amount`. | `from orders group by region (count(amount) as amount)` |
| `min` | `minimum`, `min x`, `min_x` | Smallest value of a column; also written `min amount` or `min_amount`. | `from orders group by region (min(amount) as amount)` |
| `max` | `maximum`, `max x`, `max_x` | Largest value of a column; also written `max amount` or `max_amount`. | `from orders group by region (max(amount) as amount)` |
| `uniq` | `uniq x`, `uniq_x` | Number of distinct values: `count(distinct col)`. | `from orders group by region (uniq(customer_id) as customers)` |
| `last` |  | `last(value order by x)`: the value on the last row by that ordering (`first(value order by x)` for the first). | `from orders group by customer_id (last(status order by created_at) as latest_status)` |
| `arg_max` | `argmax` | `arg_max(value, key)`: `value` on the row where `key` is largest. | `from orders group by customer_id (arg_max(status, created_at) as latest_status)` |
| `arg_min` | `argmin` | `arg_min(value, key)`: `value` on the row where `key` is smallest. | `from orders group by customer_id (arg_min(status, created_at) as first_status)` |

`first(x order by k)` is the counterpart of `last`.

## Over ordered rows

Window functions that follow the query's `order by`; put that step first.

| Function | Also written | What it does | Example |
|---|---|---|---|
| `running_sum` | `running_total` | Cumulative sum from the first row to the current one, in `order by` order. | `from orders order by created_at select created_at, running_sum(amount) as so_far` |
| `running_avg` | `running_average` | Cumulative average from the first row to the current one, in `order by` order. | `from orders order by created_at select created_at, running_avg(amount) as so_far` |
| `running_count` |  | Cumulative count from the first row to the current one, in `order by` order. | `from orders order by created_at select created_at, running_count(amount) as so_far` |
| `running_min` | `running_minimum` | Cumulative minimum from the first row to the current one, in `order by` order. | `from orders order by created_at select created_at, running_min(amount) as so_far` |
| `running_max` | `running_maximum` | Cumulative maximum from the first row to the current one, in `order by` order. | `from orders order by created_at select created_at, running_max(amount) as so_far` |
| `rolling_sum` | `rolling_total` | Moving sum over the current row and the N - 1 rows before it, in `order by` order: `rolling_sum(col, N)`. | `from orders order by created_at select created_at, rolling_sum(amount, 7) as last_7` |
| `rolling_avg` | `rolling_average` | Moving average over the current row and the N - 1 rows before it, in `order by` order: `rolling_avg(col, N)`. | `from orders order by created_at select created_at, rolling_avg(amount, 7) as last_7` |
| `rolling_count` |  | Moving count over the current row and the N - 1 rows before it, in `order by` order: `rolling_count(col, N)`. | `from orders order by created_at select created_at, rolling_count(amount, 7) as last_7` |
| `rolling_min` | `rolling_minimum` | Moving minimum over the current row and the N - 1 rows before it, in `order by` order: `rolling_min(col, N)`. | `from orders order by created_at select created_at, rolling_min(amount, 7) as last_7` |
| `rolling_max` | `rolling_maximum` | Moving maximum over the current row and the N - 1 rows before it, in `order by` order: `rolling_max(col, N)`. | `from orders order by created_at select created_at, rolling_max(amount, 7) as last_7` |
| `prior` |  | The value on the previous row, or N rows back with `prior(col, N)`, in `order by` order (SQL `LAG`). | `from orders order by created_at select amount, prior(amount) as previous` |
| `next` |  | The value on the next row, or N rows ahead with `next(col, N)`, in `order by` order (SQL `LEAD`). | `from orders order by created_at select amount, next(amount) as following` |
| `fill_forward` |  | Replace a null with the last non-null value before it, in `order by` order. (postgres: `ERR-TARGET-UNSUPPORTED`) | `from products order by updated_at select name, fill_forward(price) as price` |
| `fill_backward` |  | Replace a null with the next non-null value after it, in `order by` order. (postgres: `ERR-TARGET-UNSUPPORTED`) | `from products order by updated_at select name, fill_backward(price) as price` |

## Other

| Function | Also written | What it does | Example |
|---|---|---|---|
| `bucket` |  | Bin a number into labeled ranges: `bucket(x, [edges], [labels])` or `bucket(x, start=, end=, width=)`; out of range is null. | `from leads select name, bucket(score, [0, 60, 80, 100], ['low', 'mid', 'high']) as band` |
| `key` |  | A stable surrogate key from one or more columns (MD5 of the values, nulls as empty text). | `from events select key(user_id, event_type) as event_key` |
| `slugify` |  | A URL slug: lowercase, each run of other characters replaced by `-`. | `from posts select slugify(title) as slug` |
| `now` |  | The current timestamp. | `from orders where estimated_delivery > now()` |
| `spine` |  | Inside `group by`, mark a key for gap filling: every value in its range gets a row, with or without data. | `from orders group by spine(month(created_at)), region (sum(amount) as revenue)` |
| `day_of_week` | `dayofweek` | The day of the week of a date, as a number: 0 is Sunday, 6 Saturday. | `from orders select id, day_of_week(created_at) as weekday` |

| Function | Also written | What it does | Example |
|---|---|---|---|
| `date_sub` | `datesub` | DuckDB's `date_sub('unit', start, end)`: the whole units elapsed, as `datediff(end, start, unit)`. | `from orders select id, date_sub('day', order_date, delivered_date) as days_to_deliver` |
| `datediff` | `date_diff` | The whole units elapsed from `start` to `end`: `datediff(end, start, unit)`. | `from orders select id, datediff(delivered_date, order_date, day) as days_to_deliver` |
| `regexp_replace` |  | Replace every match of a regular expression. A fourth argument of text is flags (`'i'`: ignoring case) on DuckDB and PostgreSQL only; elsewhere spell the cases out in the pattern (`'[A-Za-z]+'`), or put the flag in it (`'(?i)[a-z]+'`) where the engine documents that. | `from users select regexp_replace(phone, '[^0-9]+', '') as digits` |
