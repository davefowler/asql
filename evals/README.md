# Agent evals

How well does an AI agent write ASQL when all it has is what we ship: the
skill (`asql skill`), the `asql` command and its error messages? This
directory measures that, so the skill, the docs and the diagnostics can be
changed against evidence instead of opinion (issue #37).

It is not part of the wheel, and no model runs in CI: the tests
(`tests/test_evals.py`) exercise the whole loop with a fake agent.

## The loop

For each scenario the runner

1. makes an empty directory holding the skill stub that `asql init skills`
   installs, a `schema.yml`, and the scenario's `given.asql` if it has one;
2. puts a logged `asql` first on PATH (`evals/shim.py`: the real command,
   unchanged, plus one log line per call);
3. starts a new agent there and asks it to write `query.asql`;
4. grades the file: compile to DuckDB, run on the seeded data, compare the
   rows with the reference query's rows. No model judges anything;
5. asks the agent three fixed exit questions and stores the answers as
   written.

## Running

```text
just evals --list                    the scenarios and their tags
just evals --dry-run                 the whole loop with canned answers, no model
just evals                           every scenario with `claude -p` (costs tokens)
just evals --only recent-logins      one scenario (repeatable)
just evals --tag fanout --jobs 4     scenarios with a tag, four at a time
just evals --model sonnet            passed to `claude --model`
just evals --agent-cmd 'my-agent --prompt-file {prompt_file}'
```

Other options: `--timeout SECONDS` per agent call (600), `--no-survey`,
`--keep-workdirs` (copy each agent's directory into the results), `--out DIR`.

The default agent is Claude Code in print mode, started with `--restricted
--strict-mcp-config`: it can read and write files in its own directory and
run `asql`, nothing else (`Bash(asql:*)` is the only command allowed), and it
does not load your settings, CLAUDE.md or MCP servers. It is still an agent
running on your machine with your Claude login; a full run of the scenarios
is some dozens of sessions.

`--agent-cmd` runs any other agent. The command is run in the agent's
directory with the logged `asql` on PATH; `{prompt_file}` is replaced by a file
holding the prompt and `{workdir}` by the directory. It must leave its answer
in `query.asql`; what it prints is kept as the transcript. For the survey it
is run a second time with `ASQL_EVAL_PHASE=survey` and the questions as the
prompt, and what it prints is the answer; carrying the conversation over to
that second call is the command's business. Restricting what the agent may
touch is also the command's business.

`--dry-run` uses a fake agent that writes each scenario's `solution` (or
`<id>.asql` from `--answers DIR`, where an empty file means "write nothing"),
checking it with `asql` the way an agent would. It is how the runner is
tested, and a quick way to see a report.

## Reading the results

Each run writes `evals/results/<timestamp>/` (git-ignored):

```text
summary.md             the report: read this first
results.json           everything in the report, as data
<scenario>/query.asql  the agent's final query
<scenario>/transcript.jsonl (or .txt)   what the agent printed
<scenario>/asql-log.jsonl               its `asql` calls, one per line
<scenario>/survey.txt                   its exit answers
```

`python -m evals.report results.json` prints the summary again.

Outcomes:

| Outcome | Meaning |
|---|---|
| `correct` | the rows match the reference |
| `wrong_result` | it compiled and ran, the rows differ; `detail` has the first difference |
| `compile_error` | ASQL refused the final query; `code` is the diagnostic code, or null for an error that has none. With `compiler_bug: true` the compiler did not refuse it but crashed on it: `detail` names the exception |
| `execution_error` | it compiled, and DuckDB refused the SQL (often an ASQL bug worth a look) or the query hit a limit (30 seconds, 100,000 rows, 1GB of memory with no spilling to disk) or tried to leave the database: once seeded it has external access disabled and its configuration locked, so `COPY ... TO`, `read_text(...)`, `ATTACH` and `SET` fail |
| `no_answer` | no `query.asql`; see `agent_error` and the transcript |
| `grader_error` | the harness or the scenario's reference failed, not the answer; `detail` says what |

One answer never stops a run: whatever it does to the compiler or the grader
is that scenario's result, and `results.json` and `summary.md` are written.

Beside the outcome, `used_feature` says whether the final query matches the
scenario's `requires` patterns: `true`, `false`, or null when the scenario
requires nothing. It is not part of the outcome. An agent that answers a
pivot question with `sum(cond ? 1 : 0)` is `correct` with `used_feature:
false`, and the difference between the two rates is how much of the language
agents write around.

The summary has, in order: the pass rate, and the rate of answers that are
correct and use the feature; the outcome counts; effort (`asql` calls, how
many of the scenarios that compiled anything met no error, how many never
compiled anything, wall time, and tokens, turns and cost when the agent
reports them); by tag, the pass rate and the feature-use rate; compiler bugs
(internal errors of ASQL, on the final query or on any `asql` call along the
way); every diagnostic code the agents were shown and in which scenarios,
then the errors that had no code (the backlog for coded diagnostics); for
scenarios built around a diagnostic, whether the agent met it and still got
to the answer; each failure with the agent's final query; the correct answers
that did not use the feature; and the survey answers verbatim.

What to look for:

- Anything under "Compiler bugs": file it, whatever the agent wrote.
- A tag whose answers are correct but do not use the feature: the skill does
  not teach it, or teaches it less convincingly than the SQL the agent knows.
- A code that is shown often **and** whose scenarios fail: the message or its
  `Fix:` line is not getting agents to the answer.
- A code that is shown often and whose scenarios pass: the skill could have
  prevented the round trip.
- Errors without a code: each is a candidate for one.
- `wrong_result` on a scenario whose final query looks right: suspect the
  compiler before the agent, and check the reference.
- The same complaint in several survey answers. One answer is an anecdote.

Change one thing (a sentence in the skill template, one message), rerun the
same scenarios with the same model, and compare the two summaries. Results
are not committed; put what a round taught in the PR that acts on it, and
in a report under `evals/rounds/` (what was measured, what changed, the
before/after table, what the numbers do not support).
Transcripts contain paths from the machine they ran on: do not paste them
into the repository.

## Adding a scenario

One YAML file in `evals/scenarios/`, named `<id>.yml`:

```yaml
id: repeat-customers
tags: [group-by, filter-after-group]   # features exercised; the report groups by tag
task: >
  Customers with at least 2 paid orders, and how many paid orders each has.
  Columns: customer id, paid orders.
reference:
  sql: |                               # DuckDB SQL; or `asql:` for an ASQL reference
    SELECT customer_id, COUNT(*) FROM orders
    WHERE status = 'paid' GROUP BY customer_id HAVING COUNT(*) >= 2
solution: |                            # an ASQL query that is correct
  from orders
    where status = 'paid'
    group by customer_id (# as paid_orders)
    where paid_orders >= 2
```

Optional keys:

- `compare`: `ordered: true` when the row order is part of the answer (say so
  in the task); `columns: name` to match columns by name in any order instead
  of by position; `float_tolerance` (default 1e-6, relative and absolute).
- `given`: a query the agent starts from, written to `given.asql`; the task
  refers to it ("the query in given.asql does not compile ...").
- `expect_diagnostics`: the code `given` raises, as a list of one (compiling
  stops at the first error). The test checks that `given` raises exactly
  that code, and the report says whether the agent met it.
- `requires`: regular expressions that must all match the answer's code for
  it to count as using the feature, for example `['\bpivot\b']`. They are
  matched without regard to case against the query with its comments and
  string literals removed. Keep them loose (a step keyword, a function name):
  they say "the feature appears", not "the query is right". The test checks
  the `solution` matches them.
- `dataset`: another file in `evals/datasets/` (default `shop`).

Rules of thumb:

- Write the task as a person would ask it. Name the output columns and their
  order, and say every literal the agent needs ("events of type login"): it
  sees the table descriptions but no rows. Do not name the ASQL feature.
- Prefer a reference in plain SQL. It does not go through the ASQL passes, so
  a compiler bug shows as a wrong result instead of cancelling out.
- `solution` proves the task can be done in ASQL and is the fake agent's
  answer. `just test tests/test_evals.py` checks that it grades as correct.
- Make the wrong answers distinguishable: pick data where the tempting
  mistake returns different rows (see the notes at the top of
  `datasets/shop.yml`: the gap month, the two child tables of `orders`, the
  customer without orders).
- No personal details anywhere: invented names, `.example` and `.test`
  addresses.

The dataset is `evals/datasets/shop.yml`: tables, column types and notes,
fixed rows, relationships. A date written `{days_ago: N}` is relative to the
day of the run, for "the last 7 days" questions. Changing rows changes
reference answers for every scenario, which is fine (references are queries,
not stored rows) as long as the scenarios still tell right from wrong.

## What this does not do yet

Compared with the plan in issue #37: one arm only (the generated skill; no
"no docs", "spec only" or plain-SQL baseline arms), no held-out split, no
`ast_equal` check (`requires` is the `uses:` check, on the source text
rather than the AST), no resumed-session follow-up scenarios, no
plugin or dialect-difference scenarios, and no experiments ledger. Token
counts are recorded when the agent reports them but there is no per-step
breakdown.
