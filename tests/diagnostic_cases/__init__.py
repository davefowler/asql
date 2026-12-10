"""One query that fires each declared error or warning.

Each module here holds `CASES`: code -> the arguments of `asql.compile()`
(`sql`, and whatever else the case needs: `write`, `schema`, settings).
`tests/test_diagnostics.py` checks that the cases cover exactly the codes the
standard library declares, and that each one fires its code.

A module per area, so work on one area's codes does not touch another's file.
"""

from __future__ import annotations

import importlib
import pkgutil


def all_cases() -> dict[str, dict[str, object]]:
    cases: dict[str, dict[str, object]] = {}
    for module in pkgutil.iter_modules(__path__):
        found = importlib.import_module(f"{__name__}.{module.name}").CASES
        repeated = sorted(set(found) & set(cases))
        if repeated:
            raise AssertionError(f"{module.name} repeats cases for {repeated}")
        cases.update(found)
    return cases
