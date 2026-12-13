"""What ASQL writes for each target a table has an entry for.

Read by `tests/test_target_tables.py`, which requires an expectation here
for every entry of every table: a target added to a table without one
fails, and so does an entry removed. Each string was read against the
vendor's reference when it was recorded (the rules are cited in the tables
themselves, under `asql/stdlib/targets/`); DuckDB, SQLite and PostgreSQL
are also executed, in `tests/execution/`.

To record a new entry, compile the probe for the target and paste what it
gives, after reading it against the database's documentation.
"""

SHAPES: dict[str, dict[str, dict[str, str]]] = {
    "TEXT_MATCHES": {
        "athena": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "STRPOS(SUBSTR(a, LENGTH(a) - LENGTH(b) + 1, "
            "LENGTH(b)), b) = 1",
            "not a contains b": "NOT STRPOS(a, b) > 0",
        },
        "bigquery": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "STARTS_WITH(a, '5%_[!')",
            "a ends with b": "ENDS_WITH(a, b)",
            "not a contains b": "NOT STRPOS(a, b) > 0",
        },
        "clickhouse": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "startsWith(a, '5%_[!')",
            "a ends with b": "endsWith(a, b)",
            "not a contains b": "NOT POSITION(a, b) > 0",
        },
        "databricks": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "LOCATE(b, SUBSTRING(a, LENGTH(a) - LENGTH(b) + "
            "1, LENGTH(b))) = 1",
            "not a contains b": "NOT LOCATE(b, a) > 0",
        },
        "duckdb": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "STRPOS(SUBSTRING(a, LENGTH(a) - LENGTH(b) + 1, "
            "LENGTH(b)), b) = 1",
            "not a contains b": "NOT STRPOS(a, b) > 0",
        },
        "fabric": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_![!!%' ESCAPE '!'",
            "a ends with b": "a LIKE '%' + REPLACE(REPLACE(REPLACE(REPLACE(b, "
            "'!', '!!'), '%', '!%'), '_', '!_'), '[', '![') "
            "ESCAPE '!'",
            "not a contains b": "NOT a LIKE '%' + "
            "REPLACE(REPLACE(REPLACE(REPLACE(b, '!', '!!'), "
            "'%', '!%'), '_', '!_'), '[', '![') + '%' ESCAPE "
            "'!'",
        },
        "mysql": {
            "a contains 'x'": "a LIKE CAST('%x%' AS BINARY)",
            "a starts with '5%_[!'": "a LIKE CAST('5!%!_[!!%' AS BINARY) ESCAPE '!'",
            "a ends with b": "LOCATE(CAST(b AS BINARY), SUBSTRING(a, "
            "CHAR_LENGTH(a) - CHAR_LENGTH(b) + 1, "
            "CHAR_LENGTH(b))) = 1",
            "not a contains b": "NOT LOCATE(CAST(b AS BINARY), a) > 0",
        },
        "oracle": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "a LIKE '%' || REPLACE(REPLACE(REPLACE(b, '!', "
            "'!!'), '%', '!%'), '_', '!_') ESCAPE '!'",
            "not a contains b": "NOT a LIKE '%' || REPLACE(REPLACE(REPLACE(b, "
            "'!', '!!'), '%', '!%'), '_', '!_') || '%' ESCAPE "
            "'!'",
        },
        "postgres": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "POSITION(b IN SUBSTRING(a FROM LENGTH(a) - "
            "LENGTH(b) + 1 FOR LENGTH(b))) = 1",
            "not a contains b": "NOT POSITION(b IN a) > 0",
        },
        "presto": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "STRPOS(SUBSTR(a, LENGTH(a) - LENGTH(b) + 1, "
            "LENGTH(b)), b) = 1",
            "not a contains b": "NOT STRPOS(a, b) > 0",
        },
        "redshift": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "POSITION(b IN SUBSTRING(a FROM LENGTH(a) - "
            "LENGTH(b) + 1 FOR LENGTH(b))) = 1",
            "not a contains b": "NOT POSITION(b IN a) > 0",
        },
        "snowflake": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "CHARINDEX(b, SUBSTRING(a, LENGTH(a) - LENGTH(b) "
            "+ 1, LENGTH(b))) = 1",
            "not a contains b": "NOT CHARINDEX(b, a) > 0",
        },
        "spark": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "LOCATE(b, SUBSTRING(a, LENGTH(a) - LENGTH(b) + 1, "
            "LENGTH(b))) = 1",
            "not a contains b": "NOT LOCATE(b, a) > 0",
        },
        "sqlite": {
            "a contains 'x'": "INSTR(a, 'x') > 0",
            "a starts with '5%_[!'": "INSTR(a, '5%_[!') = 1",
            "a ends with b": "INSTR(SUBSTRING(a, LENGTH(a) - LENGTH(b) + 1, "
            "LENGTH(b)), b) = 1",
            "not a contains b": "NOT INSTR(a, b) > 0",
        },
        "trino": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_[!!%' ESCAPE '!'",
            "a ends with b": "STRPOS(SUBSTR(a, LENGTH(a) - LENGTH(b) + 1, "
            "LENGTH(b)), b) = 1",
            "not a contains b": "NOT STRPOS(a, b) > 0",
        },
        "tsql": {
            "a contains 'x'": "a LIKE '%x%'",
            "a starts with '5%_[!'": "a LIKE '5!%!_![!!%' ESCAPE '!'",
            "a ends with b": "a LIKE '%' + REPLACE(REPLACE(REPLACE(REPLACE(b, '!', "
            "'!!'), '%', '!%'), '_', '!_'), '[', '![') ESCAPE '!'",
            "not a contains b": "NOT a LIKE '%' + "
            "REPLACE(REPLACE(REPLACE(REPLACE(b, '!', '!!'), "
            "'%', '!%'), '_', '!_'), '[', '![') + '%' ESCAPE "
            "'!'",
        },
    },
    "DATE_PARTS": {
        "athena": {
            "week of year d": "EXTRACT(WEEK FROM d)",
            "day of week d": "(DAY_OF_WEEK(d) % 7)",
            "day of year d": "EXTRACT(DOY FROM d)",
            "month(d)": "DATE_TRUNC('MONTH', d)",
            "week(d)": "DATE_TRUNC('WEEK', d)",
        },
        "bigquery": {
            "week of year d": "EXTRACT(ISOWEEK FROM d)",
            "day of week d": "(EXTRACT(DAYOFWEEK FROM d) - 1)",
            "day of year d": "EXTRACT(DAYOFYEAR FROM d)",
            "month(d)": "DATE_TRUNC(d, MONTH)",
            "week(d)": "DATE_TRUNC(d, WEEK(MONDAY))",
        },
        "clickhouse": {
            "week of year d": "toISOWeek(d)",
            "day of week d": "toDayOfWeek(d, 2)",
            "day of year d": "toDayOfYear(d)",
            "month(d)": "dateTrunc('MONTH', d)",
            "week(d)": "dateTrunc('WEEK', d)",
        },
        "databricks": {
            "week of year d": "EXTRACT(WEEK FROM d)",
            "day of week d": "(DAYOFWEEK(d) - 1)",
            "day of year d": "EXTRACT(DOY FROM d)",
            "month(d)": "TRUNC(d, 'MONTH')",
            "week(d)": "TRUNC(d, 'WEEK')",
        },
        "duckdb": {
            "week of year d": "EXTRACT(WEEK FROM d)",
            "day of week d": "DAYOFWEEK(d)",
            "day of year d": "EXTRACT(DAYOFYEAR FROM d)",
            "month(d)": "DATE_TRUNC('MONTH', d)",
            "week(d)": "DATE_TRUNC('WEEK', d)",
        },
        "fabric": {
            "week of year d": "DATEPART(ISO_WEEK, d)",
            "day of week d": "((DATEPART(WEEKDAY, d) + @@DATEFIRST - 1) % 7)",
            "day of year d": "DATEPART(DAYOFYEAR, d)",
            "month(d)": "DATETRUNC(MONTH, d)",
            "week(d)": "DATETRUNC(ISO_WEEK, d)",
        },
        "mysql": {
            "week of year d": "WEEKOFYEAR(d)",
            "day of week d": "(DAYOFWEEK(d) - 1)",
            "day of year d": "DAYOFYEAR(d)",
            "month(d)": "STR_TO_DATE(CONCAT(YEAR(d), ' ', MONTH(d), ' 1'), '%Y %c %e')",
            "week(d)": "STR_TO_DATE(CONCAT(YEAR(d), ' ', WEEK(d, 1), ' 1'), '%Y %u "
            "%w')",
        },
        "oracle": {
            "week of year d": "TO_NUMBER(TO_CHAR(d, 'IW'))",
            "day of week d": "MOD((TRUNC(d) - TRUNC(d, 'IW') + 1), 7)",
            "day of year d": "TO_NUMBER(TO_CHAR(d, 'DDD'))",
            "month(d)": "TRUNC(d, 'MONTH')",
            "week(d)": "TRUNC(d, 'IW')",
        },
        "postgres": {
            "week of year d": "EXTRACT(WEEK FROM d)",
            "day of week d": "EXTRACT(DOW FROM d)",
            "day of year d": "EXTRACT(DOY FROM d)",
            "month(d)": "DATE_TRUNC('MONTH', d)",
            "week(d)": "DATE_TRUNC('WEEK', d)",
        },
        "presto": {
            "week of year d": "EXTRACT(WEEK FROM d)",
            "day of week d": "(DAY_OF_WEEK(d) % 7)",
            "day of year d": "EXTRACT(DOY FROM d)",
            "month(d)": "DATE_TRUNC('MONTH', d)",
            "week(d)": "DATE_TRUNC('WEEK', d)",
        },
        "redshift": {
            "week of year d": "EXTRACT(WEEK FROM d)",
            "day of week d": "EXTRACT(DOW FROM d)",
            "day of year d": "EXTRACT(DOY FROM d)",
            "month(d)": "DATE_TRUNC('MONTH', d)",
            "week(d)": "DATE_TRUNC('WEEK', d)",
        },
        "snowflake": {
            "week of year d": "DATE_PART(WEEKISO, d)",
            "day of week d": "(DAYOFWEEKISO(d) % 7)",
            "day of year d": "DATE_PART(DAYOFYEAR, d)",
            "month(d)": "DATE_TRUNC('MONTH', d)",
            "week(d)": "DATE_TRUNC('WEEK', d)",
        },
        "spark": {
            "week of year d": "EXTRACT(WEEK FROM d)",
            "day of week d": "(DAYOFWEEK(d) - 1)",
            "day of year d": "EXTRACT(DOY FROM d)",
            "month(d)": "TRUNC(d, 'MONTH')",
            "week(d)": "TRUNC(d, 'WEEK')",
        },
        "sqlite": {
            "week of year d": "((CAST(STRFTIME('%j', DATE(d, '-3 days', 'weekday "
            "4')) AS INTEGER) - 1) / 7 + 1)",
            "day of week d": "CAST(STRFTIME('%w', d) AS INTEGER)",
            "day of year d": "CAST(STRFTIME('%j', d) AS INTEGER)",
            "month(d)": "DATE(d, 'start of month')",
            "week(d)": "DATE(d, 'weekday 0', '-6 days')",
        },
        "trino": {
            "week of year d": "EXTRACT(WEEK FROM d)",
            "day of week d": "(DAY_OF_WEEK(d) % 7)",
            "day of year d": "EXTRACT(DOY FROM d)",
            "month(d)": "DATE_TRUNC('MONTH', d)",
            "week(d)": "DATE_TRUNC('WEEK', d)",
        },
        "tsql": {
            "week of year d": "DATEPART(ISO_WEEK, d)",
            "day of week d": "((DATEPART(WEEKDAY, d) + @@DATEFIRST - 1) % 7)",
            "day of year d": "DATEPART(DAYOFYEAR, d)",
            "month(d)": "DATETRUNC(MONTH, d)",
            "week(d)": "DATETRUNC(ISO_WEEK, d)",
        },
    },
    "WHOLE_UNITS": {
        "athena": {
            "datediff(e, s, hour)": "DATE_DIFF('SECOND', CAST(s AS TIMESTAMP), "
            "CAST(e AS TIMESTAMP)) / 3600",
            "datediff(e, s, month)": "(((YEAR(e) * 12 + MONTH(e)) - (YEAR(s) * 12 "
            "+ MONTH(s))) - CASE WHEN CAST(e AS "
            "TIMESTAMP) > CAST(s AS TIMESTAMP) AND "
            "DATE_DIFF('MILLISECOND', DATE_TRUNC('MONTH', "
            "CAST(e AS TIMESTAMP)), CAST(e AS TIMESTAMP)) "
            "< DATE_DIFF('MILLISECOND', "
            "DATE_TRUNC('MONTH', CAST(s AS TIMESTAMP)), "
            "CAST(s AS TIMESTAMP)) THEN 1 WHEN CAST(e AS "
            "TIMESTAMP) < CAST(s AS TIMESTAMP) AND "
            "DATE_DIFF('MILLISECOND', DATE_TRUNC('MONTH', "
            "CAST(e AS TIMESTAMP)), CAST(e AS TIMESTAMP)) "
            "> DATE_DIFF('MILLISECOND', "
            "DATE_TRUNC('MONTH', CAST(s AS TIMESTAMP)), "
            "CAST(s AS TIMESTAMP)) THEN -1 ELSE 0 END)",
        },
        "bigquery": {
            "datediff(e, s, hour)": "DIV(TIMESTAMP_DIFF(CAST(e AS TIMESTAMP), "
            "CAST(s AS TIMESTAMP), SECOND), 3600)",
            "datediff(e, s, month)": "(DATETIME_DIFF(CAST(e AS DATETIME), CAST(s "
            "AS DATETIME), MONTH) - CASE WHEN CAST(e AS "
            "DATETIME) > CAST(s AS DATETIME) AND "
            "DATETIME_DIFF(CAST(e AS DATETIME), "
            "DATETIME_TRUNC(CAST(e AS DATETIME), "
            "MONTH), MICROSECOND) < "
            "DATETIME_DIFF(CAST(s AS DATETIME), "
            "DATETIME_TRUNC(CAST(s AS DATETIME), "
            "MONTH), MICROSECOND) THEN 1 WHEN CAST(e AS "
            "DATETIME) < CAST(s AS DATETIME) AND "
            "DATETIME_DIFF(CAST(e AS DATETIME), "
            "DATETIME_TRUNC(CAST(e AS DATETIME), "
            "MONTH), MICROSECOND) > "
            "DATETIME_DIFF(CAST(s AS DATETIME), "
            "DATETIME_TRUNC(CAST(s AS DATETIME), "
            "MONTH), MICROSECOND) THEN -1 ELSE 0 END)",
        },
        "clickhouse": {
            "datediff(e, s, hour)": "intDiv(DATE_DIFF(SECOND, s, e), 3600)",
            "datediff(e, s, month)": "(DATE_DIFF(MONTH, s, e) - CASE WHEN e > "
            "s AND DATE_DIFF(SECOND, "
            "toStartOfMonth(e), e) < "
            "DATE_DIFF(SECOND, toStartOfMonth(s), s) "
            "THEN 1 WHEN e < s AND DATE_DIFF(SECOND, "
            "toStartOfMonth(e), e) > "
            "DATE_DIFF(SECOND, toStartOfMonth(s), s) "
            "THEN -1 ELSE 0 END)",
        },
        "databricks": {
            "datediff(e, s, hour)": "(UNIX_TIMESTAMP(e) - UNIX_TIMESTAMP(s)) DIV 3600",
            "datediff(e, s, month)": "(((YEAR(e) * 12 + MONTH(e)) - (YEAR(s) * "
            "12 + MONTH(s))) - CASE WHEN CAST(e AS "
            "TIMESTAMP) > CAST(s AS TIMESTAMP) AND "
            "(UNIX_TIMESTAMP(e) - "
            "UNIX_TIMESTAMP(TRUNC(e, 'MM'))) < "
            "(UNIX_TIMESTAMP(s) - "
            "UNIX_TIMESTAMP(TRUNC(s, 'MM'))) THEN 1 "
            "WHEN CAST(e AS TIMESTAMP) < CAST(s AS "
            "TIMESTAMP) AND (UNIX_TIMESTAMP(e) - "
            "UNIX_TIMESTAMP(TRUNC(e, 'MM'))) > "
            "(UNIX_TIMESTAMP(s) - "
            "UNIX_TIMESTAMP(TRUNC(s, 'MM'))) THEN -1 "
            "ELSE 0 END)",
        },
        "duckdb": {
            "datediff(e, s, hour)": "DATE_SUB('HOUR', s, e)",
            "datediff(e, s, month)": "(DATE_DIFF('MONTH', s, e) - CASE WHEN e > s "
            "AND DATE_DIFF('MICROSECOND', "
            "DATE_TRUNC('MONTH', CAST(e AS TIMESTAMP)), "
            "CAST(e AS TIMESTAMP)) < "
            "DATE_DIFF('MICROSECOND', DATE_TRUNC('MONTH', "
            "CAST(s AS TIMESTAMP)), CAST(s AS TIMESTAMP)) "
            "THEN 1 WHEN e < s AND "
            "DATE_DIFF('MICROSECOND', DATE_TRUNC('MONTH', "
            "CAST(e AS TIMESTAMP)), CAST(e AS TIMESTAMP)) "
            "> DATE_DIFF('MICROSECOND', "
            "DATE_TRUNC('MONTH', CAST(s AS TIMESTAMP)), "
            "CAST(s AS TIMESTAMP)) THEN -1 ELSE 0 END)",
        },
        "fabric": {
            "datediff(e, s, hour)": "DATEDIFF_BIG(SECOND, s, e) / 3600",
            "datediff(e, s, month)": "(DATEDIFF(MONTH, s, e) - CASE WHEN e > s AND "
            "DATEDIFF_BIG(MILLISECOND, DATEADD(MONTH, "
            "DATEDIFF(MONTH, 0, e), 0), e) < "
            "DATEDIFF_BIG(MILLISECOND, DATEADD(MONTH, "
            "DATEDIFF(MONTH, 0, s), 0), s) THEN 1 WHEN e "
            "< s AND DATEDIFF_BIG(MILLISECOND, "
            "DATEADD(MONTH, DATEDIFF(MONTH, 0, e), 0), e) "
            "> DATEDIFF_BIG(MILLISECOND, DATEADD(MONTH, "
            "DATEDIFF(MONTH, 0, s), 0), s) THEN -1 ELSE 0 "
            "END)",
        },
        "mysql": {
            "datediff(e, s, hour)": "TIMESTAMPDIFF(HOUR, s, e)",
            "datediff(e, s, month)": "TIMESTAMPDIFF(MONTH, s, e)",
        },
        "oracle": {
            "datediff(e, s, hour)": "TRUNC(ROUND((CAST(e AS DATE) - CAST(s AS "
            "DATE)) * 86400) / 3600)",
            "datediff(e, s, month)": "(((EXTRACT(YEAR FROM CAST(e AS DATE)) * 12 + "
            "EXTRACT(MONTH FROM CAST(e AS DATE))) - "
            "(EXTRACT(YEAR FROM CAST(s AS DATE)) * 12 + "
            "EXTRACT(MONTH FROM CAST(s AS DATE)))) - CASE "
            "WHEN CAST(e AS DATE) > CAST(s AS DATE) AND "
            "(CAST(e AS DATE) - TRUNC(CAST(e AS DATE), "
            "'MM')) < (CAST(s AS DATE) - TRUNC(CAST(s AS "
            "DATE), 'MM')) THEN 1 WHEN CAST(e AS DATE) < "
            "CAST(s AS DATE) AND (CAST(e AS DATE) - "
            "TRUNC(CAST(e AS DATE), 'MM')) > (CAST(s AS "
            "DATE) - TRUNC(CAST(s AS DATE), 'MM')) THEN "
            "-1 ELSE 0 END)",
        },
        "postgres": {
            "datediff(e, s, hour)": "CAST(TRUNC(CAST(EXTRACT(epoch FROM CAST(e "
            "AS TIMESTAMP) - CAST(s AS TIMESTAMP)) AS "
            "DOUBLE PRECISION) / 3600) AS BIGINT)",
            "datediff(e, s, month)": "CAST(EXTRACT(year FROM AGE(CAST(e AS "
            "TIMESTAMP), CAST(s AS TIMESTAMP))) * 12 + "
            "EXTRACT(month FROM AGE(CAST(e AS "
            "TIMESTAMP), CAST(s AS TIMESTAMP))) AS "
            "BIGINT)",
        },
        "presto": {
            "datediff(e, s, hour)": "DATE_DIFF('SECOND', CAST(s AS TIMESTAMP), "
            "CAST(e AS TIMESTAMP)) / 3600",
            "datediff(e, s, month)": "(((YEAR(e) * 12 + MONTH(e)) - (YEAR(s) * 12 "
            "+ MONTH(s))) - CASE WHEN CAST(e AS "
            "TIMESTAMP) > CAST(s AS TIMESTAMP) AND "
            "DATE_DIFF('MILLISECOND', DATE_TRUNC('MONTH', "
            "CAST(e AS TIMESTAMP)), CAST(e AS TIMESTAMP)) "
            "< DATE_DIFF('MILLISECOND', "
            "DATE_TRUNC('MONTH', CAST(s AS TIMESTAMP)), "
            "CAST(s AS TIMESTAMP)) THEN 1 WHEN CAST(e AS "
            "TIMESTAMP) < CAST(s AS TIMESTAMP) AND "
            "DATE_DIFF('MILLISECOND', DATE_TRUNC('MONTH', "
            "CAST(e AS TIMESTAMP)), CAST(e AS TIMESTAMP)) "
            "> DATE_DIFF('MILLISECOND', "
            "DATE_TRUNC('MONTH', CAST(s AS TIMESTAMP)), "
            "CAST(s AS TIMESTAMP)) THEN -1 ELSE 0 END)",
        },
        "redshift": {
            "datediff(e, s, hour)": "CAST(TRUNC(CAST(DATEDIFF(SECOND, s, e) AS "
            "DOUBLE PRECISION) / 3600) AS BIGINT)",
            "datediff(e, s, month)": "(DATEDIFF(MONTH, s, e) - CASE WHEN e > s "
            "AND DATEDIFF(MICROSECOND, "
            "DATE_TRUNC('MONTH', e), e) < "
            "DATEDIFF(MICROSECOND, DATE_TRUNC('MONTH', "
            "s), s) THEN 1 WHEN e < s AND "
            "DATEDIFF(MICROSECOND, DATE_TRUNC('MONTH', "
            "e), e) > DATEDIFF(MICROSECOND, "
            "DATE_TRUNC('MONTH', s), s) THEN -1 ELSE 0 "
            "END)",
        },
        "snowflake": {
            "datediff(e, s, hour)": "TRUNC(DATEDIFF(SECOND, s, e) / 3600)",
            "datediff(e, s, month)": "(DATEDIFF(MONTH, s, e) - CASE WHEN e > s "
            "AND DATEDIFF(MICROSECOND, "
            "DATE_TRUNC('MONTH', e), e) < "
            "DATEDIFF(MICROSECOND, DATE_TRUNC('MONTH', "
            "s), s) THEN 1 WHEN e < s AND "
            "DATEDIFF(MICROSECOND, DATE_TRUNC('MONTH', "
            "e), e) > DATEDIFF(MICROSECOND, "
            "DATE_TRUNC('MONTH', s), s) THEN -1 ELSE 0 "
            "END)",
        },
        "spark": {
            "datediff(e, s, hour)": "(UNIX_TIMESTAMP(e) - UNIX_TIMESTAMP(s)) DIV 3600",
            "datediff(e, s, month)": "(((YEAR(e) * 12 + MONTH(e)) - (YEAR(s) * 12 + "
            "MONTH(s))) - CASE WHEN CAST(e AS TIMESTAMP) > "
            "CAST(s AS TIMESTAMP) AND (UNIX_TIMESTAMP(e) - "
            "UNIX_TIMESTAMP(TRUNC(e, 'MM'))) < "
            "(UNIX_TIMESTAMP(s) - UNIX_TIMESTAMP(TRUNC(s, "
            "'MM'))) THEN 1 WHEN CAST(e AS TIMESTAMP) < "
            "CAST(s AS TIMESTAMP) AND (UNIX_TIMESTAMP(e) - "
            "UNIX_TIMESTAMP(TRUNC(e, 'MM'))) > "
            "(UNIX_TIMESTAMP(s) - UNIX_TIMESTAMP(TRUNC(s, "
            "'MM'))) THEN -1 ELSE 0 END)",
        },
        "sqlite": {
            "datediff(e, s, hour)": "(CAST(STRFTIME('%s', e) AS INTEGER) - "
            "CAST(STRFTIME('%s', s) AS INTEGER)) / 3600",
            "datediff(e, s, month)": "(((CAST(STRFTIME('%Y', e) AS INTEGER) * 12 + "
            "CAST(STRFTIME('%m', e) AS INTEGER)) - "
            "(CAST(STRFTIME('%Y', s) AS INTEGER) * 12 + "
            "CAST(STRFTIME('%m', s) AS INTEGER))) - CASE "
            "WHEN JULIANDAY(e) > JULIANDAY(s) AND "
            "STRFTIME('%d %H:%M:%f', e) < STRFTIME('%d "
            "%H:%M:%f', s) THEN 1 WHEN JULIANDAY(e) < "
            "JULIANDAY(s) AND STRFTIME('%d %H:%M:%f', e) "
            "> STRFTIME('%d %H:%M:%f', s) THEN -1 ELSE 0 "
            "END)",
        },
        "trino": {
            "datediff(e, s, hour)": "DATE_DIFF('SECOND', CAST(s AS TIMESTAMP), "
            "CAST(e AS TIMESTAMP)) / 3600",
            "datediff(e, s, month)": "(((YEAR(e) * 12 + MONTH(e)) - (YEAR(s) * 12 + "
            "MONTH(s))) - CASE WHEN CAST(e AS TIMESTAMP) > "
            "CAST(s AS TIMESTAMP) AND "
            "DATE_DIFF('MILLISECOND', DATE_TRUNC('MONTH', "
            "CAST(e AS TIMESTAMP)), CAST(e AS TIMESTAMP)) "
            "< DATE_DIFF('MILLISECOND', "
            "DATE_TRUNC('MONTH', CAST(s AS TIMESTAMP)), "
            "CAST(s AS TIMESTAMP)) THEN 1 WHEN CAST(e AS "
            "TIMESTAMP) < CAST(s AS TIMESTAMP) AND "
            "DATE_DIFF('MILLISECOND', DATE_TRUNC('MONTH', "
            "CAST(e AS TIMESTAMP)), CAST(e AS TIMESTAMP)) "
            "> DATE_DIFF('MILLISECOND', "
            "DATE_TRUNC('MONTH', CAST(s AS TIMESTAMP)), "
            "CAST(s AS TIMESTAMP)) THEN -1 ELSE 0 END)",
        },
        "tsql": {
            "datediff(e, s, hour)": "DATEDIFF_BIG(SECOND, s, e) / 3600",
            "datediff(e, s, month)": "(DATEDIFF(MONTH, s, e) - CASE WHEN e > s AND "
            "DATEDIFF_BIG(MILLISECOND, DATEADD(MONTH, "
            "DATEDIFF(MONTH, 0, e), 0), e) < "
            "DATEDIFF_BIG(MILLISECOND, DATEADD(MONTH, "
            "DATEDIFF(MONTH, 0, s), 0), s) THEN 1 WHEN e < "
            "s AND DATEDIFF_BIG(MILLISECOND, DATEADD(MONTH, "
            "DATEDIFF(MONTH, 0, e), 0), e) > "
            "DATEDIFF_BIG(MILLISECOND, DATEADD(MONTH, "
            "DATEDIFF(MONTH, 0, s), 0), s) THEN -1 ELSE 0 "
            "END)",
        },
    },
    "INTEGER_CASTS": {
        "athena": {"x::INT": "CAST(x AS INTEGER)"},
        "bigquery": {"x::INT": "CAST(x AS INT64)"},
        "clickhouse": {"x::INT": "CAST(ROUND(x) AS Nullable(Int32))"},
        "databricks": {"x::INT": "CAST(ROUND(x) AS INT)"},
        "duckdb": {"x::INT": "CAST(x AS INT)"},
        "fabric": {"x::INT": "CAST(ROUND(x, 0) AS INT)"},
        "mysql": {"x::INT": "CAST(x AS SIGNED)"},
        "oracle": {"x::INT": "CAST(x AS INT)"},
        "postgres": {"x::INT": "CAST(x AS INT)"},
        "presto": {"x::INT": "CAST(x AS INTEGER)"},
        "redshift": {"x::INT": "CAST(x AS INTEGER)"},
        "snowflake": {"x::INT": "CAST(x AS INT)"},
        "spark": {"x::INT": "CAST(ROUND(x) AS INT)"},
        "sqlite": {
            "x::INT": "CAST(CASE WHEN TYPEOF(x) = 'real' THEN ROUND(x) ELSE x "
            "END AS INTEGER)"
        },
        "trino": {"x::INT": "CAST(x AS INTEGER)"},
        "tsql": {"x::INT": "CAST(ROUND(x, 0) AS INTEGER)"},
    },
    "MATCHES": {
        "athena": {"a matches 'x'": "REGEXP_LIKE(a, 'x')"},
        "bigquery": {"a matches 'x'": "REGEXP_CONTAINS(a, 'x')"},
        "clickhouse": {"a matches 'x'": "match(a, 'x')"},
        "databricks": {"a matches 'x'": "REGEXP_LIKE(a, 'x')"},
        "duckdb": {"a matches 'x'": "REGEXP_MATCHES(a, 'x')"},
        "mysql": {"a matches 'x'": "REGEXP_LIKE(a, 'x')"},
        "oracle": {"a matches 'x'": "REGEXP_LIKE(a, 'x')"},
        "postgres": {"a matches 'x'": "a ~ 'x'"},
        "presto": {"a matches 'x'": "REGEXP_LIKE(a, 'x')"},
        "redshift": {"a matches 'x'": "a ~ 'x'"},
        "snowflake": {"a matches 'x'": "(REGEXP_INSTR(a, 'x') > 0)"},
        "spark": {"a matches 'x'": "a RLIKE 'x'"},
        "sqlite": {"a matches 'x'": "a REGEXP 'x'"},
        "trino": {"a matches 'x'": "REGEXP_LIKE(a, 'x')"},
        "tsql": {"a matches 'x'": "REGEXP_LIKE(a, 'x')"},
    },
    "NULL_IGNORING_EXTREMES": {
        "duckdb": {"max(a, b)": "GREATEST(a, b)", "least(a, b, c)": "LEAST(a, b, c)"},
        "postgres": {"max(a, b)": "GREATEST(a, b)", "least(a, b, c)": "LEAST(a, b, c)"},
        "snowflake": {
            "max(a, b)": "GREATEST_IGNORE_NULLS(a, b)",
            "least(a, b, c)": "LEAST_IGNORE_NULLS(a, b, c)",
        },
        "sqlite": {
            "max(a, b)": "MAX(COALESCE(a, b), COALESCE(b, a))",
            "least(a, b, c)": "MIN(COALESCE(a, b, c), COALESCE(b, c, "
            "a), COALESCE(c, a, b))",
        },
    },
    "NO_LEFT_RIGHT": {
        "oracle": {"s[-2:]": "SUBSTR(s, -2)", "s[:2]": "SUBSTR(s, 1, 2)"},
        "sqlite": {"s[-2:]": "SUBSTRING(s, -2)", "s[:2]": "SUBSTRING(s, 1, 2)"},
    },
}
