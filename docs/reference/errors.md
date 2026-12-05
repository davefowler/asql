# Errors

An error stops the compile: ASQL returns no SQL, because the SQL would be
wrong or the target cannot run it. Errors that have a code are listed here.
Each has a message that says what is wrong and a fix that says what to write.

```text
error[ERR-FANOUT-UNPROTECTED]: Fanout: SUM(orders.shipping_cost) would count each orders row once per matching order_items row ...
  Fix: Aggregate order_items by order_id in an earlier step and join that result ...
  At: line 3, column 31
  Docs: https://analyticsql.com/reference/errors.html#err-fanout-unprotected
```

In Python the error is an exception; `error.diagnostic` holds the same
content as data (`code`, `message`, `fix`, `span`, `fields`), and
`error.code` is the code. An error cannot be silenced. Where a setting
changes the behaviour, the fix names it.

Most of ASQL's errors do not have a code yet; they are plain messages. This
page grows as they are given one.

This page is generated from the declarations in `asql/stdlib/diagnostics.py`.

## Codes

<!-- asql:diagnostics error -->
