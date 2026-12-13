"""How `origin/plugin-stack` brought a function back from SQL → ASQL → SQL
where that was not the tree sqlglot gives.

Recorded by running `comes_back_otherwise` of `test_sql_passes_through.py`
on that branch: the SQL → ASQL printer's own differences (most are a
function ASQL's grammar reads another way, or an argument named by a word
ASQL reserves), each with the SQL or the error it came back as. The test
holds every pair to its outcome here, so a change in either direction fails."""

ON_THE_BASE_BRANCH: dict[tuple[str, str], str] = {
    ("AIForecast", "bigquery"): "ERR-SYNTAX",
    (
        "ApproximateSimilarity",
        "duckdb",
    ): "SELECT (SELECT CAST(SUM(CASE WHEN num_distinct = 1 THEN "
    "1 ELSE 0 END) AS DOUBLE) / COUNT(*) FROM (SELECT pos, "
    "COUNT(DISTINCT h) AS num_distinct FROM (SELECT h, pos "
    "FROM UNNEST(ARRAY_AGG(a)) AS _(sig) INNER JOIN "
    "UNNEST(CAST(sig -> '$.state' AS UBIGINT[])) WITH "
    "ORDINALITY AS s(h, pos) ON TRUE) GROUP BY pos)) AS x "
    "FROM t",
    (
        "ArgMax",
        "bigquery",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression DESC) AS x FROM t",
    (
        "ArgMax",
        "duckdb",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression DESC) AS x FROM t",
    (
        "ArgMax",
        "mysql",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression DESC) AS x FROM t",
    (
        "ArgMax",
        "postgres",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression DESC NULLS LAST) AS x FROM t",
    (
        "ArgMax",
        "snowflake",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression DESC NULLS LAST) AS x FROM t",
    (
        "ArgMax",
        "sqlite",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression DESC) AS x FROM t",
    (
        "ArgMin",
        "bigquery",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression IS NULL, expression "
    "ASC) AS x FROM t",
    (
        "ArgMin",
        "duckdb",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression ASC) AS x FROM t",
    (
        "ArgMin",
        "mysql",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY CASE WHEN expression IS NULL THEN 1 "
    "ELSE 0 END, expression ASC) AS x FROM t",
    (
        "ArgMin",
        "postgres",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression ASC) AS x FROM t",
    (
        "ArgMin",
        "snowflake",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression ASC) AS x FROM t",
    (
        "ArgMin",
        "sqlite",
    ): "SELECT FIRST_VALUE(a) OVER (ORDER BY expression ASC NULLS LAST) AS x FROM t",
    (
        "ArrayAgg",
        "snowflake",
    ): "SELECT ARRAY_AGG(IFF(NOT a IS NULL, a, NULL)) AS x FROM t",
    (
        "ArrayAppend",
        "snowflake",
    ): "SELECT ARRAY_APPEND(COALESCE(COALESCE(a, []), []), expression) AS x FROM t",
    ("ArrayConcat", "snowflake"): "SELECT ARRAY_CAT(COALESCE(COALESCE(a, []), []), "
    "COALESCE(COALESCE(expressions, []), [])) AS x FROM t",
    (
        "ArrayConcatAgg",
        "snowflake",
    ): "SELECT ARRAY_FLATTEN(ARRAY_AGG(IFF(NOT a IS NULL, a, NULL))) AS x FROM t",
    ("ArrayContainedBy", "bigquery"): "ERR-SYNTAX",
    ("ArrayContainedBy", "duckdb"): "ERR-SYNTAX",
    ("ArrayContainedBy", "postgres"): "ERR-SYNTAX",
    ("ArrayContainedBy", "snowflake"): "ERR-SYNTAX",
    ("ArrayContainedBy", "sqlite"): "ERR-SYNTAX",
    ("ArrayContains", "postgres"): "SELECT CASE WHEN expression IS NULL THEN NULL ELSE "
    "COALESCE((expression = ANY(a)), FALSE) END AS x FROM t",
    (
        "ArrayDistinct",
        "snowflake",
    ): "SELECT ARRAY_DISTINCT(ARRAY_COMPACT(ARRAY_COMPACT(a))) AS x FROM t",
    (
        "ArrayPrepend",
        "snowflake",
    ): "SELECT ARRAY_PREPEND(COALESCE(COALESCE(a, []), []), expression) AS x FROM t",
    ("ArraysZip", "duckdb"): "SELECT CASE WHEN expressions IS NULL THEN NULL WHEN "
    "LENGTH(expressions) = 0 THEN [{'$1': NULL}] ELSE "
    "LIST_TRANSFORM(GENERATE_SERIES(0, LENGTH(expressions)), LAMBDA __i : "
    "{'$1': (COALESCE(expressions, []))[__i + 1]}) END AS x FROM t",
    ("Booland", "snowflake"): "SELECT ((a) AND (expression)) AS x FROM t",
    ("Boolor", "snowflake"): "SELECT ((a) OR (expression)) AS x FROM t",
    (
        "ConcatWs",
        "duckdb",
    ): "SELECT CASE WHEN expressions IS NULL THEN NULL ELSE CASE WHEN "
    "expressions IS NULL THEN NULL ELSE CONCAT_WS(expressions) END END AS "
    "x FROM t",
    (
        "ConcatWs",
        "mysql",
    ): "SELECT CASE WHEN expressions IS NULL THEN NULL ELSE CASE WHEN "
    "expressions IS NULL THEN NULL ELSE CONCAT_WS(expressions) END END AS x "
    "FROM t",
    (
        "ConcatWs",
        "postgres",
    ): "SELECT CASE WHEN expressions IS NULL THEN NULL ELSE CASE WHEN "
    "expressions IS NULL THEN NULL ELSE CONCAT_WS(expressions) END END "
    "AS x FROM t",
    (
        "ConcatWs",
        "sqlite",
    ): "SELECT CASE WHEN expressions IS NULL THEN NULL ELSE CASE WHEN "
    "expressions IS NULL THEN NULL ELSE CONCAT_WS(expressions) END END AS "
    "x FROM t",
    ("ConvertTimezone", "sqlite"): "ERR-TARGET-NO-TIME-ZONES",
    ("CurrentCatalog", "duckdb"): 'SELECT "CURRENT_CATALOG" AS x FROM t',
    ("Date", "mysql"): "SELECT CAST(expressions AS DATE) AS x FROM t",
    ("Date", "snowflake"): "SELECT CAST(expressions AS DATE) AS x FROM t",
    (
        "DateDiff",
        "bigquery",
    ): "SELECT DIV(TIMESTAMP_DIFF(CAST(DATE_TRUNC(a, DAY) AS TIMESTAMP), "
    "CAST(DATE_TRUNC(expression, DAY) AS TIMESTAMP), SECOND), 86400) AS "
    "x FROM t",
    ("DateDiff", "duckdb"): "SELECT DATE_SUB('DAY', DATE_TRUNC('DAY', expression), "
    "DATE_TRUNC('DAY', a)) AS x FROM t",
    (
        "DateDiff",
        "mysql",
    ): "SELECT TIMESTAMPDIFF(DAY, DATE(expression), DATE(a)) AS x FROM t",
    (
        "DateDiff",
        "postgres",
    ): "SELECT CAST((CAST(EXTRACT(EPOCH FROM CAST(a AS TIMESTAMP) - "
    "CAST(expression AS TIMESTAMP)) AS DOUBLE PRECISION) / 86400) AS "
    "BIGINT) AS x FROM t",
    (
        "DateDiff",
        "snowflake",
    ): "SELECT TRUNC(DATEDIFF(SECOND, DATE_TRUNC('DAY', expression), "
    "DATE_TRUNC('DAY', a)) / 86400) AS x FROM t",
    (
        "DateFromUnixDate",
        "bigquery",
    ): "SELECT DATE_ADD(CAST('1970-01-01' AS DATE), INTERVAL a DAY) AS x FROM t",
    ("DatetimeDiff", "bigquery"): "ERR-NO-ASQL-SPELLING",
    ("DatetimeDiff", "duckdb"): "SELECT DATE_SUB('DAY', DATE_TRUNC('DAY', expression), "
    "DATE_TRUNC('DAY', a)) AS x FROM t",
    (
        "DatetimeDiff",
        "mysql",
    ): "SELECT TIMESTAMPDIFF(DAY, DATE(expression), DATE(a)) AS x FROM t",
    ("DatetimeDiff", "postgres"): "ERR-NO-ASQL-SPELLING",
    ("DatetimeDiff", "sqlite"): "ERR-NO-ASQL-SPELLING",
    ("Day", "duckdb"): "SELECT EXTRACT(DAY FROM a) AS x FROM t",
    ("Day", "mysql"): "SELECT EXTRACT(DAY FROM CAST(a AS DATE)) AS x FROM t",
    ("Day", "snowflake"): "SELECT DATE_PART(DAY, a) AS x FROM t",
    ("Day", "sqlite"): "SELECT CAST(STRFTIME('%d', a) AS INTEGER) AS x FROM t",
    ("DayOfMonth", "duckdb"): "SELECT EXTRACT(DAY FROM a) AS x FROM t",
    ("DayOfMonth", "mysql"): "SELECT EXTRACT(DAY FROM CAST(a AS DATE)) AS x FROM t",
    ("DayOfMonth", "postgres"): "SELECT EXTRACT(DAY FROM a) AS x FROM t",
    ("DayOfMonth", "snowflake"): "SELECT DATE_PART(DAY, a) AS x FROM t",
    ("DayOfMonth", "sqlite"): "SELECT CAST(STRFTIME('%d', a) AS INTEGER) AS x FROM t",
    (
        "DayOfWeek",
        "bigquery",
    ): "SELECT ((EXTRACT(DAYOFWEEK FROM a) - 1) + 1) AS x FROM t",
    ("DayOfWeek", "mysql"): "SELECT ((DAYOFWEEK(CAST(a AS DATE)) - 1) + 1) AS x FROM t",
    ("DayOfWeek", "snowflake"): "SELECT ((DAYOFWEEKISO(a) % 7) + 1) AS x FROM t",
    (
        "DayOfWeek",
        "sqlite",
    ): "SELECT (CAST(STRFTIME('%w', a) AS INTEGER) + 1) AS x FROM t",
    (
        "DayOfWeekIso",
        "bigquery",
    ): "SELECT (MOD(((EXTRACT(DAYOFWEEK FROM a) - 1) + 1) + 5, 7) + 1) AS x FROM t",
    ("DayOfYear", "duckdb"): "SELECT EXTRACT(DAYOFYEAR FROM a) AS x FROM t",
    ("DayOfYear", "mysql"): "SELECT EXTRACT(DOY FROM CAST(a AS DATE)) AS x FROM t",
    ("DayOfYear", "postgres"): "SELECT EXTRACT(DOY FROM a) AS x FROM t",
    ("DayOfYear", "snowflake"): "SELECT DATE_PART(DAYOFYEAR, a) AS x FROM t",
    ("DayOfYear", "sqlite"): "SELECT CAST(STRFTIME('%j', a) AS INTEGER) AS x FROM t",
    ("DynamicIdentifier", "snowflake"): "SELECT IDENTIFIER(a) AS x FROM t",
    (
        "ExplodingGenerateSeries",
        "postgres",
    ): "SELECT UNNEST(GENERATE_SERIES(start, end)) AS x FROM t",
    (
        "ExplodingGenerateSeries",
        "snowflake",
    ): "SELECT ARRAY_GENERATE_RANGE(start, end + 1 + 1) AS x FROM t",
    ("FeaturesAtTime", "bigquery"): "ERR-SYNTAX",
    ("First", "bigquery"): "ERR-MISSING-KEYWORD",
    ("First", "duckdb"): "ERR-MISSING-KEYWORD",
    ("First", "mysql"): "ERR-MISSING-KEYWORD",
    ("First", "postgres"): "ERR-MISSING-KEYWORD",
    ("First", "snowflake"): "ERR-MISSING-KEYWORD",
    ("First", "sqlite"): "ERR-MISSING-KEYWORD",
    (
        "GenerateSeries",
        "postgres",
    ): "SELECT UNNEST(GENERATE_SERIES(start, end)) AS x FROM t",
    (
        "GenerateSeries",
        "snowflake",
    ): "SELECT ARRAY_GENERATE_RANGE(start, end + 1 + 1) AS x FROM t",
    (
        "GetExtract",
        "snowflake",
    ): "SELECT GET_PATH(PARSE_JSON(a), expression) AS x FROM t",
    (
        "Greatest",
        "sqlite",
    ): "SELECT MAX(COALESCE(COALESCE(a, expressions), COALESCE(expressions, "
    "a)), COALESCE(COALESCE(expressions, a), COALESCE(a, expressions))) AS "
    "x FROM t",
    ("Hour", "duckdb"): "SELECT EXTRACT(HOUR FROM a) AS x FROM t",
    ("Hour", "mysql"): "SELECT EXTRACT(HOUR FROM a) AS x FROM t",
    ("Hour", "postgres"): "SELECT EXTRACT(HOUR FROM a) AS x FROM t",
    ("Hour", "snowflake"): "SELECT DATE_PART(HOUR, a) AS x FROM t",
    ("Hour", "sqlite"): "SELECT EXTRACT(HOUR FROM a) AS x FROM t",
    ("Initcap", "bigquery"): "SELECT INITCAP(a, ' "
    "\\t\\n\\r\\f\\v!\"#$%&\\'()*+,\\\\-./:;<=>?@\\\\[\\\\]^_`{|}~') AS "
    "x FROM t",
    ("Initcap", "snowflake"): "SELECT INITCAP(a, ' "
    "\\t\\n\\r\\f\\x0b!\"#$%&\\'()*+,\\\\-./:;<=>?@\\\\[\\\\]^_`{|}~') "
    "AS x FROM t",
    ("Int64", "bigquery"): "SELECT CAST(a AS INT64) AS x FROM t",
    (
        "IsAscii",
        "sqlite",
    ): "SELECT (NOT a GLOB CAST((3052136531624942890) AS TEXT)) AS x FROM t",
    ("JSONArrayAgg", "postgres"): "SELECT JSON_ARRAYAGG(a) AS x FROM t",
    ("JSONArrayAgg", "sqlite"): "SELECT JSON_ARRAYAGG(a) AS x FROM t",
    ("JSONBContainsTopKey", "bigquery"): "SELECT IF(a, expression, NULL) AS x FROM t",
    (
        "JSONBContainsTopKey",
        "duckdb",
    ): "SELECT CASE WHEN a THEN expression END AS x FROM t",
    ("JSONBContainsTopKey", "mysql"): "SELECT IF(a, expression, NULL) AS x FROM t",
    (
        "JSONBContainsTopKey",
        "postgres",
    ): "SELECT CASE WHEN a THEN expression END AS x FROM t",
    ("JSONBContainsTopKey", "snowflake"): "SELECT IFF(a, expression, NULL) AS x FROM t",
    ("JSONBContainsTopKey", "sqlite"): "SELECT IIF(a, expression) AS x FROM t",
    ("JSONExtractScalar", "postgres"): "SELECT a ->> expression AS x FROM t",
    ("Lag", "bigquery"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lag", "duckdb"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lag", "mysql"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lag", "postgres"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lag", "snowflake"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lag", "sqlite"): "ERR-WINDOW-NEEDS-ORDER",
    (
        "LastDay",
        "postgres",
    ): "SELECT CAST((DATE_TRUNC('MONTH', a) + INTERVAL '1 MONTH' - INTERVAL "
    "'1 DAY') AS DATE) AS x FROM t",
    ("Lead", "bigquery"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lead", "duckdb"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lead", "mysql"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lead", "postgres"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lead", "snowflake"): "ERR-WINDOW-NEEDS-ORDER",
    ("Lead", "sqlite"): "ERR-WINDOW-NEEDS-ORDER",
    (
        "Least",
        "sqlite",
    ): "SELECT MIN(COALESCE(COALESCE(a, expressions), COALESCE(expressions, a)), "
    "COALESCE(COALESCE(expressions, a), COALESCE(a, expressions))) AS x FROM "
    "t",
    ("Localtime", "duckdb"): 'SELECT "LOCALTIME" AS x FROM t',
    ("Localtime", "mysql"): "SELECT `LOCALTIME` AS x FROM t",
    ("Localtimestamp", "duckdb"): 'SELECT "LOCALTIMESTAMP" AS x FROM t',
    ("Localtimestamp", "mysql"): "SELECT `LOCALTIMESTAMP` AS x FROM t",
    ("LowerHex", "snowflake"): "SELECT CAST(a AS VARCHAR) AS x FROM t",
    ("Max", "duckdb"): "ERR-NO-ASQL-SPELLING",
    ("Max", "snowflake"): "SELECT GREATEST_IGNORE_NULLS(a, expressions) AS x FROM t",
    (
        "Max",
        "sqlite",
    ): "SELECT MAX(COALESCE(a, expressions), COALESCE(expressions, a)) AS x FROM t",
    ("Min", "duckdb"): "ERR-NO-ASQL-SPELLING",
    ("Min", "snowflake"): "SELECT LEAST_IGNORE_NULLS(a, expressions) AS x FROM t",
    (
        "Min",
        "sqlite",
    ): "SELECT MIN(COALESCE(a, expressions), COALESCE(expressions, a)) AS x FROM t",
    (
        "Minhash",
        "duckdb",
    ): "SELECT (SELECT JSON_OBJECT('state', ARRAY_AGG(min_h ORDER BY seed "
    "NULLS FIRST), 'type', 'minhash', 'version', 1) FROM (SELECT seed, "
    "LIST_MIN(LIST_TRANSFORM(vals, LAMBDA __v : HASH(CAST(__v AS TEXT) || "
    "CAST(seed AS TEXT)))) AS min_h FROM (SELECT ARRAY_AGG(expressions) AS "
    "vals) CROSS JOIN GENERATE_SERIES(0, a) AS t(seed))) AS x FROM t",
    (
        "MinhashCombine",
        "duckdb",
    ): "SELECT (SELECT JSON_OBJECT('state', ARRAY_AGG(min_h ORDER BY "
    "idx NULLS FIRST), 'type', 'minhash', 'version', 1) FROM (SELECT "
    "pos AS idx, MIN(val) AS min_h FROM UNNEST(ARRAY_AGG(a)) AS "
    "_(sig) INNER JOIN UNNEST(CAST(sig -> '$.state' AS UBIGINT[])) "
    "WITH ORDINALITY AS t(val, pos) ON TRUE GROUP BY pos)) AS x FROM "
    "t",
    ("Minute", "bigquery"): "SELECT EXTRACT(MINUTE FROM a) AS x FROM t",
    ("Minute", "duckdb"): "SELECT EXTRACT(MINUTE FROM a) AS x FROM t",
    ("Minute", "mysql"): "SELECT EXTRACT(MINUTE FROM a) AS x FROM t",
    ("Minute", "postgres"): "SELECT EXTRACT(MINUTE FROM a) AS x FROM t",
    ("Minute", "snowflake"): "SELECT DATE_PART(MINUTE, a) AS x FROM t",
    ("Minute", "sqlite"): "SELECT EXTRACT(MINUTE FROM a) AS x FROM t",
    ("Month", "duckdb"): "SELECT EXTRACT(MONTH FROM a) AS x FROM t",
    ("Month", "mysql"): "SELECT EXTRACT(MONTH FROM CAST(a AS DATE)) AS x FROM t",
    ("Month", "snowflake"): "SELECT DATE_PART(MONTH, a) AS x FROM t",
    ("Month", "sqlite"): "SELECT CAST(STRFTIME('%m', a) AS INTEGER) AS x FROM t",
    ("Monthname", "mysql"): "SELECT DATE_FORMAT(CAST(a AS DATE), '%M') AS x FROM t",
    ("MonthsBetween", "bigquery"): "ERR-NO-ASQL-SPELLING",
    (
        "MonthsBetween",
        "duckdb",
    ): "SELECT (DATE_DIFF('MONTH', DATE_TRUNC('MONTH', CAST(expression "
    "AS DATE)), DATE_TRUNC('MONTH', CAST(a AS DATE))) - CASE WHEN "
    "DATE_TRUNC('MONTH', CAST(a AS DATE)) > DATE_TRUNC('MONTH', "
    "CAST(expression AS DATE)) AND DATE_DIFF('MICROSECOND', "
    "DATE_TRUNC('MONTH', CAST(DATE_TRUNC('MONTH', CAST(a AS DATE)) AS "
    "TIMESTAMP)), CAST(DATE_TRUNC('MONTH', CAST(a AS DATE)) AS "
    "TIMESTAMP)) < DATE_DIFF('MICROSECOND', DATE_TRUNC('MONTH', "
    "CAST(DATE_TRUNC('MONTH', CAST(expression AS DATE)) AS "
    "TIMESTAMP)), CAST(DATE_TRUNC('MONTH', CAST(expression AS DATE)) "
    "AS TIMESTAMP)) THEN 1 WHEN DATE_TRUNC('MONTH', CAST(a AS DATE)) "
    "< DATE_TRUNC('MONTH', CAST(expression AS DATE)) AND "
    "DATE_DIFF('MICROSECOND', DATE_TRUNC('MONTH', "
    "CAST(DATE_TRUNC('MONTH', CAST(a AS DATE)) AS TIMESTAMP)), "
    "CAST(DATE_TRUNC('MONTH', CAST(a AS DATE)) AS TIMESTAMP)) > "
    "DATE_DIFF('MICROSECOND', DATE_TRUNC('MONTH', "
    "CAST(DATE_TRUNC('MONTH', CAST(expression AS DATE)) AS "
    "TIMESTAMP)), CAST(DATE_TRUNC('MONTH', CAST(expression AS DATE)) "
    "AS TIMESTAMP)) THEN -1 ELSE 0 END) + CASE WHEN EXTRACT(DAY FROM "
    "CAST(a AS DATE)) = EXTRACT(DAY FROM LAST_DAY(CAST(a AS DATE))) "
    "AND EXTRACT(DAY FROM CAST(expression AS DATE)) = EXTRACT(DAY "
    "FROM LAST_DAY(CAST(expression AS DATE))) THEN 0 ELSE "
    "(EXTRACT(DAY FROM CAST(a AS DATE)) - EXTRACT(DAY FROM "
    "CAST(expression AS DATE))) / 31.0 END AS x FROM t",
    ("MonthsBetween", "mysql"): "ERR-NO-ASQL-SPELLING",
    ("MonthsBetween", "postgres"): "ERR-NO-ASQL-SPELLING",
    ("MonthsBetween", "snowflake"): "ERR-NO-ASQL-SPELLING",
    ("MonthsBetween", "sqlite"): "ERR-NO-ASQL-SPELLING",
    (
        "NextDay",
        "duckdb",
    ): "SELECT CAST((a + INTERVAL ((((CASE WHEN STARTS_WITH(UPPER(expression), "
    "'MO') THEN 1 WHEN STARTS_WITH(UPPER(expression), 'TU') THEN 2 WHEN "
    "STARTS_WITH(UPPER(expression), 'WE') THEN 3 WHEN "
    "STARTS_WITH(UPPER(expression), 'TH') THEN 4 WHEN "
    "STARTS_WITH(UPPER(expression), 'FR') THEN 5 WHEN "
    "STARTS_WITH(UPPER(expression), 'SA') THEN 6 WHEN "
    "STARTS_WITH(UPPER(expression), 'SU') THEN 7 END - ISODOW(a)) + 6) % 7) "
    "+ 1) DAY) AS DATE) AS x FROM t",
    ("PreviousDay", "duckdb"): "SELECT CAST((a - INTERVAL ((((ISODOW(a) - CASE WHEN "
    "STARTS_WITH(UPPER(expression), 'MO') THEN 1 WHEN "
    "STARTS_WITH(UPPER(expression), 'TU') THEN 2 WHEN "
    "STARTS_WITH(UPPER(expression), 'WE') THEN 3 WHEN "
    "STARTS_WITH(UPPER(expression), 'TH') THEN 4 WHEN "
    "STARTS_WITH(UPPER(expression), 'FR') THEN 5 WHEN "
    "STARTS_WITH(UPPER(expression), 'SA') THEN 6 WHEN "
    "STARTS_WITH(UPPER(expression), 'SU') THEN 7 END) + 6) % 7) + 1) "
    "DAY) AS DATE) AS x FROM t",
    ("Quarter", "duckdb"): "SELECT EXTRACT(QUARTER FROM a) AS x FROM t",
    ("Quarter", "mysql"): "SELECT EXTRACT(QUARTER FROM a) AS x FROM t",
    ("Quarter", "postgres"): "SELECT EXTRACT(QUARTER FROM a) AS x FROM t",
    ("Quarter", "snowflake"): "SELECT DATE_PART(QUARTER, a) AS x FROM t",
    (
        "Quarter",
        "sqlite",
    ): "SELECT ((CAST(STRFTIME('%m', a) AS INTEGER) + 2) / 3) AS x FROM t",
    (
        "Rand",
        "snowflake",
    ): "SELECT (9223372036854775807 - -9223372036854775808) * RANDOM() + "
    "-9223372036854775808 AS x FROM t",
    ("Rand", "sqlite"): "SELECT (CAST(((9223372036854775807 - -9223372036854775807) * "
    "(CAST(RANDOM() & 9007199254740991 AS REAL) / 9007199254740992) + "
    "-9223372036854775807 & 9007199254740991) AS REAL) / "
    "NULLIF(9007199254740992, 0)) AS x FROM t",
    ("Randstr", "duckdb"): "SELECT (SELECT "
    "LISTAGG(SUBSTRING('0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz', "
    "1 + CAST(FLOOR(random_value * 62) AS INT), 1), '') FROM (SELECT "
    "(ABS(HASH(i + 123456)) % 1000) / 1000.0 AS random_value FROM "
    "GENERATE_SERIES(0, a) AS t(i))) AS x FROM t",
    (
        "RegexpExtract",
        "snowflake",
    ): "SELECT REGEXP_SUBSTR(a, expression, 0) AS x FROM t",
    (
        "RegexpInstr",
        "duckdb",
    ): "SELECT CASE WHEN a IS NULL OR expression IS NULL THEN NULL WHEN "
    "expression = '' THEN 0 WHEN LENGTH(REGEXP_EXTRACT_ALL(a, "
    "expression)) < 1 THEN 0 ELSE 1 + "
    "(COALESCE(LIST_SUM(LIST_TRANSFORM(SUBSTRING(STR_SPLIT_REGEX(a, "
    "expression), 1, 1), LAMBDA x : LENGTH(x))), 0)) + "
    "(COALESCE(LIST_SUM(LIST_TRANSFORM(SUBSTRING(REGEXP_EXTRACT_ALL(a, "
    "expression), 1, 1 - 1 - 1 + 1), LAMBDA x : LENGTH(x))), 0)) + 0 "
    "END AS x FROM t",
    ("RegexpSubstr", "snowflake"): "SELECT REGEXP_SUBSTR(a, expression, 0) AS x FROM t",
    (
        "SafeDivide",
        "bigquery",
    ): "SELECT IF(expression <> 0, a / expression, NULL) AS x FROM t",
    (
        "SafeDivide",
        "mysql",
    ): "SELECT IF(expression <> 0, a / NULLIF(expression, 0), NULL) AS x FROM t",
    (
        "SafeDivide",
        "sqlite",
    ): "SELECT IIF(expression <> 0, CAST(a AS REAL) / NULLIF(expression, "
    "0), NULL) AS x FROM t",
    ("Second", "bigquery"): "SELECT EXTRACT(SECOND FROM a) AS x FROM t",
    ("Second", "duckdb"): "SELECT EXTRACT(SECOND FROM a) AS x FROM t",
    ("Second", "mysql"): "SELECT EXTRACT(SECOND FROM a) AS x FROM t",
    ("Second", "postgres"): "SELECT EXTRACT(SECOND FROM a) AS x FROM t",
    ("Second", "snowflake"): "SELECT DATE_PART(SECOND, a) AS x FROM t",
    ("Second", "sqlite"): "SELECT EXTRACT(SECOND FROM a) AS x FROM t",
    ("SessionUser", "bigquery"): "SELECT SESSION_USER AS x FROM t",
    ("SessionUser", "duckdb"): 'SELECT "SESSION_USER" AS x FROM t',
    ("SessionUser", "mysql"): "SELECT SESSION_USER AS x FROM t",
    ("StrToDate", "snowflake"): "SELECT CAST(a AS DATE) AS x FROM t",
    ("String", "bigquery"): "SELECT CAST(a AS STRING) AS x FROM t",
    (
        "TimeDiff",
        "duckdb",
    ): "SELECT DATE_SUB('DAY', DATE_TRUNC('DAY', CAST(expression AS TIME)), "
    "DATE_TRUNC('DAY', CAST(a AS TIME))) AS x FROM t",
    (
        "TimeToStr",
        "bigquery",
    ): "SELECT FORMAT_DATE(format, CAST(a AS DATE)) AS x FROM t",
    (
        "TimeToStr",
        "mysql",
    ): "SELECT DATE_FORMAT(CAST(a AS DATETIME), format) AS x FROM t",
    ("TimeToStr", "snowflake"): "SELECT CAST(a AS VARCHAR) AS x FROM t",
    ("TimeToStr", "sqlite"): "SELECT STRFTIME(format, DATETIME(a)) AS x FROM t",
    ("TimeToUnix", "postgres"): "SELECT EXTRACT(EPOCH FROM a) AS x FROM t",
    ("TimestampDiff", "bigquery"): "SELECT DIV(TIMESTAMP_DIFF(CAST(a AS TIMESTAMP), "
    "CAST(expression AS TIMESTAMP), SECOND), 86400) AS x FROM t",
    ("TimestampDiff", "postgres"): "ERR-NO-ASQL-SPELLING",
    ("TimestampDiff", "sqlite"): "ERR-NO-ASQL-SPELLING",
    ("TimestampTrunc", "mysql"): "ERR-NO-ASQL-SPELLING",
    ("ToArray", "snowflake"): "SELECT IFF(a IS NULL, NULL, [a]) AS x FROM t",
    ("ToChar", "snowflake"): "SELECT CAST(a AS VARCHAR) AS x FROM t",
    ("ToDays", "mysql"): "ERR-NO-ASQL-SPELLING",
    ("ToDouble", "snowflake"): "SELECT CAST(a AS DOUBLE) AS x FROM t",
    ("ToNumber", "snowflake"): "SELECT CAST(a AS DOUBLE) AS x FROM t",
    (
        "TsOrDsDiff",
        "bigquery",
    ): "SELECT DIV(TIMESTAMP_DIFF(CAST(DATE_TRUNC(CAST(a AS DATETIME), "
    "DAY) AS TIMESTAMP), CAST(DATE_TRUNC(CAST(expression AS DATETIME), "
    "DAY) AS TIMESTAMP), SECOND), 86400) AS x FROM t",
    (
        "TsOrDsDiff",
        "duckdb",
    ): "SELECT DATE_SUB('DAY', DATE_TRUNC('DAY', CAST(expression AS "
    "TIMESTAMP)), DATE_TRUNC('DAY', CAST(a AS TIMESTAMP))) AS x FROM t",
    (
        "TsOrDsDiff",
        "mysql",
    ): "SELECT TIMESTAMPDIFF(DAY, DATE(expression), DATE(a)) AS x FROM t",
    (
        "TsOrDsDiff",
        "postgres",
    ): "SELECT CAST((CAST(EXTRACT(EPOCH FROM CAST(a AS TIMESTAMP) - "
    "CAST(expression AS TIMESTAMP)) AS DOUBLE PRECISION) / 86400) AS "
    "BIGINT) AS x FROM t",
    (
        "TsOrDsDiff",
        "snowflake",
    ): "SELECT TRUNC(DATEDIFF(SECOND, DATE_TRUNC('DAY', expression), "
    "DATE_TRUNC('DAY', a)) / 86400) AS x FROM t",
    ("TsOrDsDiff", "sqlite"): "ERR-NO-ASQL-SPELLING",
    ("TsOrDsToDate", "mysql"): "SELECT CAST(a AS DATE) AS x FROM t",
    ("TsOrDsToDate", "snowflake"): "SELECT CAST(a AS DATE) AS x FROM t",
    (
        "TsOrDsToDateStr",
        "bigquery",
    ): "SELECT SUBSTRING(CAST(a AS STRING), 1, 10) AS x FROM t",
    ("TsOrDsToDatetime", "bigquery"): "SELECT CAST(a AS DATETIME) AS x FROM t",
    ("TsOrDsToTime", "bigquery"): "SELECT CAST(a AS TIME) AS x FROM t",
    ("TsOrDsToTime", "snowflake"): "SELECT CAST(a AS TIME) AS x FROM t",
    ("Unicode", "mysql"): "ERR-SYNTAX",
    ("Uniform", "snowflake"): "SELECT UNIFORM(a, expression, (9223372036854775807 - "
    "-9223372036854775808) * RANDOM() + -9223372036854775808) AS x FROM "
    "t",
    ("UnixDate", "bigquery"): "ERR-NO-ASQL-SPELLING",
    (
        "UnixDate",
        "duckdb",
    ): "SELECT DATE_SUB('DAY', DATE_TRUNC('DAY', CAST('1970-01-01' AS DATE)), "
    "DATE_TRUNC('DAY', a)) AS x FROM t",
    (
        "UnixDate",
        "mysql",
    ): "SELECT TIMESTAMPDIFF(DAY, DATE(CAST('1970-01-01' AS DATE)), DATE(a)) "
    "AS x FROM t",
    (
        "UnixDate",
        "postgres",
    ): "SELECT CAST((CAST(EXTRACT(EPOCH FROM CAST(a AS TIMESTAMP) - "
    "CAST(CAST('1970-01-01' AS DATE) AS TIMESTAMP)) AS DOUBLE PRECISION) "
    "/ 86400) AS BIGINT) AS x FROM t",
    (
        "UnixDate",
        "snowflake",
    ): "SELECT TRUNC(DATEDIFF(SECOND, DATE_TRUNC('DAY', CAST('1970-01-01' "
    "AS DATE)), DATE_TRUNC('DAY', a)) / 86400) AS x FROM t",
    (
        "UnixSeconds",
        "bigquery",
    ): "SELECT TIMESTAMP_DIFF(a, CAST('1970-01-01 00:00:00+00' AS "
    "TIMESTAMP), SECONDS) AS x FROM t",
    (
        "UnixSeconds",
        "mysql",
    ): "SELECT TIMESTAMPDIFF(SECOND, TIMESTAMP('1970-01-01 00:00:00+00'), "
    "a) AS x FROM t",
    ("UnixSeconds", "postgres"): "ERR-NO-ASQL-SPELLING",
    (
        "UnixSeconds",
        "snowflake",
    ): "SELECT DATEDIFF(SECOND, DATE_TRUNC('SECOND', CAST('1970-01-01 "
    "00:00:00+00' AS TIMESTAMPTZ)), DATE_TRUNC('SECOND', a)) AS x "
    "FROM t",
    ("UnixSeconds", "sqlite"): "ERR-NO-ASQL-SPELLING",
    (
        "UtcDate",
        "duckdb",
    ): "SELECT CAST((CURRENT_TIMESTAMP AT TIME ZONE 'UTC') AS DATE) AS x FROM t",
    (
        "UtcDate",
        "snowflake",
    ): "SELECT CAST((CONVERT_TIMEZONE('UTC', CURRENT_TIMESTAMP())) AS DATE) "
    "AS x FROM t",
    ("UtcTime", "mysql"): "SELECT CURRENT_TIME('UTC') AS x FROM t",
    ("UtcTimestamp", "mysql"): "SELECT CURRENT_TIMESTAMP('UTC') AS x FROM t",
    ("Uuid", "bigquery"): "SELECT CAST(GENERATE_UUID() AS STRING) AS x FROM t",
    ("Uuid", "snowflake"): "SELECT CAST(UUID_STRING() AS VARCHAR) AS x FROM t",
    ("VectorSearch", "bigquery"): "ERR-SYNTAX",
    ("Week", "bigquery"): "SELECT WEEK AS x FROM t",
    ("Week", "duckdb"): "SELECT EXTRACT(WEEK FROM a) AS x FROM t",
    ("Week", "mysql"): "SELECT EXTRACT(WEEK FROM CAST(a AS DATE)) AS x FROM t",
    ("Week", "postgres"): "SELECT EXTRACT(WEEK FROM a) AS x FROM t",
    ("Week", "snowflake"): "SELECT DATE_PART(WEEK, a) AS x FROM t",
    ("Week", "sqlite"): "SELECT EXTRACT(WEEK FROM a) AS x FROM t",
    ("WeekOfYear", "duckdb"): "SELECT EXTRACT(WEEK FROM a) AS x FROM t",
    ("WeekOfYear", "mysql"): "SELECT WEEKOFYEAR(CAST(a AS DATE)) AS x FROM t",
    ("WeekOfYear", "postgres"): "SELECT EXTRACT(WEEK FROM a) AS x FROM t",
    ("WeekOfYear", "snowflake"): "SELECT DATE_PART(WEEKISO, a) AS x FROM t",
    (
        "WeekOfYear",
        "sqlite",
    ): "SELECT ((CAST(STRFTIME('%j', DATE(a, '-3 days', 'weekday 4')) AS "
    "INTEGER) - 1) / 7 + 1) AS x FROM t",
    ("WeekStart", "bigquery"): "SELECT WEEK AS x FROM t",
    ("Year", "duckdb"): "SELECT EXTRACT(YEAR FROM a) AS x FROM t",
    ("Year", "mysql"): "SELECT EXTRACT(YEAR FROM CAST(a AS DATE)) AS x FROM t",
    ("Year", "snowflake"): "SELECT DATE_PART(YEAR, a) AS x FROM t",
    ("Year", "sqlite"): "SELECT EXTRACT(YEAR FROM a) AS x FROM t",
    ("Zipf", "duckdb"): "ERR-SYNTAX",
}
