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
| 1 | Whether ASQL with the skill does better or worse than plain SQL | Not measured: round 1 had one arm and no baseline | Measured in round 2, below |
| 1 | Whether the 29 round-1 scenarios can tell a better skill from a worse one | 28/29 before any change: too easy to show a difference of a few points | Kept as the `basics` and part of the tuning set; round 2 adds 43 harder scenarios on three new datasets |

| 2 | ASQL with the skill against plain SQL, on correctness (48 tuning scenarios, 3 repetitions, default model and a smaller one) | `asql-skill` − `sql`: +2.1 points (0.0 to +6.2), ahead on 1 scenario, behind on 0; 0.0 on the smaller model. Every arm at 98% to 100%. The one scenario ASQL was ahead on was an ambiguous task | No difference detected, and none could have been: the set is at its ceiling. Not settled |
| 2 | The same, on effort | `asql-skill` over `sql`: 1.7 times the turns, 1.5 times the output tokens, 2.1 times the cost on the default model; 2.1, 1.6 and 2.2 times on the smaller one. ASQL took more turns and cost more in all 48 scenarios, on both models | Settled for this prompt and these tasks: an agent writes ASQL at about twice the cost of SQL. What would close it is open |
| 2 | The skill against no docs at all | Correct: −0.7 points for no docs (−2.1 to 0.0), no difference detected. Effort: no docs takes 9.0 turns and 8.5 calls to `asql` a session against 5.3 and 3.3, and uses the language's own steps in 18 of 54 answers against 47 of 54 | The skill is kept. Without it the agent writes SQL with `from` first and learns the syntax from `ERR-SYNTAX` (106 showings) |
| 2 | The skill against handing over `docs/spec.md` | Correct: 0.0 (level on all 48). The spec costs $19.01 against $9.13, with 1.0 more turns and 1.3 fewer checker calls a session; feature use 44 of 54 against 47 of 54 | The skill is kept as what an agent is given: the same answers at half the cost |
| 2 | Whether the 72-scenario set can separate arms (target: 70% to 85% correct) | 98% to 100% in every arm on both models | No. The set needs harder tasks before it can answer a correctness question; see the round report's proposals |
| 2 | The noise floor on the tuning set at three repetitions | Spread between repetitions 0.0 points in three arms, 2.1 in `asql-nodocs`; 1 of 192 arm-scenarios disagreed with itself | At the ceiling the floor is near zero and says nothing about the floor of a harder set |

See `rounds/2026-12-round-2.md` for the tables.

## Open questions

Nothing below has been measured. Move a line into the table when it has.

- Does ASQL beat, tie or trail SQL on correctness when the tasks are hard
  enough for either to fail?
- On fan-out questions that do not name the trap, is plain SQL silently
  wrong more often than ASQL is? (Every round-2 fan-out task named it.)
- What closes the effort gap: a shorter first page of the skill, fewer
  `asql skill` calls, a check that needs no second call?
- Does anything change on the held-out set? (Not run.)
- What do agents say was unclear? (Round 2 ran no exit survey.)
