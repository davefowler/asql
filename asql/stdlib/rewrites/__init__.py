"""The AST passes ASQL runs, one module per feature.

Parse-stage passes need no target dialect (auto aliases, join inference,
shorthand identifiers, ...); compile-stage passes may read it (spine, fanout
protection, alias reuse, ...). Which passes run, and in what order, is
declared in `asql/stdlib/passes.py`. Passes that exist for one target only
are in `asql/stdlib/targets/`.
"""
