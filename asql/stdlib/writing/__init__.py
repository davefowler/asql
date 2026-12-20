"""How each step is found in a SELECT that was never ASQL.

SQL read from another dialect, or a tree that was changed after it was
parsed, has no pipeline. `asql.core.steps.Stage` makes one of it: for each
clause it asks the steps registered for that slot, and a step's `recognise`
hook, from here, returns the operands the step would have been read with
(or other steps, or None). Nothing here prints: the steps found are written
as any step is, from their operands.

A module per kind of step.
"""
