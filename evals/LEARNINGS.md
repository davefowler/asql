# What the evals have settled

One entry per question that a round answered, so it is not run again. Read
this before trying something; add to it in the PR that acts on a round.

An entry says what was tried, on which set and model, the paired result
(`python -m evals.report`: the difference by scenario with its interval, and
the noise floor beside it), and whether the change was kept or dropped. "Not
measurable" is a result: say so instead of leaving the entry out. Only the
tuning set is evidence for an entry; the held-out set is reported, not tuned
on (`README.md`).

| Round | What was tried | Paired result | Kept or dropped |
|---|---|---|---|
| 1 | Nine compiler, parser and docs fixes that the first run's failures and exit answers pointed at (a step word read as a function argument, windows after `group by ... order by`, several ordering columns in the ranking steps, `pivot` as a pipeline step, and the others listed in the round report), and a "How to" section and a patterns page in the skill | 29 scenarios, one run before and one after; five scenarios run three more times a side. Correct 28/29 to 29/29, correct-and-used-the-feature 11/15 to 13/15, `asql` checks per scenario 2.55 to 2.17, diagnostics shown 8 to 4. No interval and no noise floor over the whole set, and the changes were made together, so the size of the effect and which change caused it are unknown | Kept, on the direction of every measure rather than on a tested difference. See `rounds/2026-12-round-1.md` |
| 1 | Whether ASQL with the skill does better or worse than plain SQL | Not measured: round 1 had one arm and no baseline | Open; round 2 measures it |
| 1 | Whether the 29 round-1 scenarios can tell a better skill from a worse one | 28/29 before any change: too easy to show a difference of a few points | Kept as the `basics` and part of the tuning set; round 2 adds 43 harder scenarios on three new datasets |

## Open questions

Nothing below has been measured. Move a line into the table when it has.

- Does `asql-skill` beat `asql-nodocs`, and by more than `asql-spec` does?
- Does any ASQL arm beat, tie or trail `sql`, and in which categories?
- How large is the noise floor on the tuning set at three repetitions?
