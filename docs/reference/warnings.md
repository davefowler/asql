---
description: "Every coded warning the ASQL compiler gives with the SQL it returns, what each means, and how to fix or silence it."
---

# Warnings

A warning does not stop the compile: you get the SQL, and you are told about
something in it that may not be what you meant. `asql.compile()` returns the
warnings with the SQL:

```python
result = asql.compile("from orders where created_at >= 7 days ago", write="bigquery")
result.sql          # ["SELECT * FROM orders WHERE created_at >= CURRENT_TIMESTAMP() - ..."]
result.warnings     # [Diagnostic(code="WARN-RELATIVE-DATE-TYPE-UNKNOWN", ...)]
print(result.warnings[0].render())
```

```text
warning[WARN-RELATIVE-DATE-TYPE-UNKNOWN]: created_at is compared with a relative date compiled as a TIMESTAMP, and the type of created_at is not known; BigQuery rejects the query if created_at is a DATE or DATETIME
  Fix: Pass a schema that gives the type of created_at, cast it (created_at::date), or write `SET relative_date_type = date;` before the query.
  At: line 1, column 19
  Docs: https://analyticsql.com/reference/warnings.html#warn-relative-date-type-unknown
```

`asql.transpile()` returns only the SQL, as before.

## Silencing a warning

Once you have read a warning and the query is what you mean, name its code:

```asql
SET ignore_diagnostics = 'WARN-RELATIVE-DATE-TYPE-UNKNOWN';

from orders where created_at >= 7 days ago
```

or `asql.compile(query, ignore_diagnostics="WARN-A, WARN-B")`. Only warnings
can be ignored; naming an error, or a code nothing declares, is refused. An
ignored warning is also left out of the comments ASQL adds to the SQL.

This page is generated from the declarations in `asql/stdlib/diagnostics/`.
A [plugin](../learn-more/plugins.md#errors-and-warnings) declares its own
codes the same way.

## Codes

<!-- asql:diagnostics warning -->
