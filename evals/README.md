# Agent evals

How well does an AI agent write ASQL when all it has is what we ship: the
skill (`asql skill`), the `asql` command and its error messages? This
directory measures that, so the skill, the docs and the diagnostics can be
changed against evidence instead of opinion (issue #37).

And how does that compare with the same agent writing plain SQL for the same
question? A pass rate means nothing without that baseline, so the same
scenarios run in several arms (issue #76).

It is not part of the wheel, and no model runs in CI: the tests
(`tests/test_evals.py`, `tests/test_evals_arms.py`) exercise the whole loop
with a fake agent, in every arm.

## The loop

For each scenario the runner

1. makes an empty directory outside this checkout holding what the arm gives
   the agent, a `schema.yml`, and the scenario's `given.asql` (`given.sql` in
   the SQL arm) if it has one;
2. puts the arm's one logged command first on PATH: `asql` (`evals/shim.py`:
   the real command plus one log line per call) or `sqlcheck`
   (`evals/sqlcheck.py`);
3. starts a new agent there and asks it to write `query.asql` (`query.sql`),
   or `cannot_answer.txt` when the tables do not hold what the task needs;
4. grades the file: compile to DuckDB (the SQL arm's file is run as written),
   run on the seeded data, compare the rows with the reference query's rows.
   No model judges anything;
5. asks the agent three fixed exit questions and stores the answers as
   written.

## Arms

An arm changes one thing. The scenarios, the grader, the schema file and the
prompt are the same; the prompt differs only in the sentences that name the
language, the file, the command and what there is to read
(`test_the_prompt_is_the_same_in_every_arm_apart_from_what_the_arm_changes`).

| `--arm` | Writes | Has to read | Command |
|---|---|---|---|
| `asql-skill` (default) | `query.asql` | the stub `asql init skills` installs, and `asql skill` | `asql` |
| `asql-nodocs` | `query.asql` | nothing | `asql` |
| `asql-spec` | `query.asql` | `spec.md`, a copy of `docs/spec.md` | `asql` |
| `sql` | `query.sql` (DuckDB SQL) | nothing | `sqlcheck` |

What is not symmetrical, so that it is known when reading a result:

- The logged `asql` refuses `--plugin`, `--config` and a query on standard
  input in every arm, and reads no `asql.config.yaml`: a plugin is Python the
  command would run, and the answer is a file. An agent that wants to try a
  line of ASQL writes it to a file first.
- In `asql-nodocs` and `asql-spec` the logged `asql` refuses `asql skill` and
  `asql init`. Without that the "no docs" arm would be one command away from
  the whole guide. `asql --help` still lists the command, and error messages
  still name guide pages.
- `sqlcheck FILE` prepares the query on DuckDB against the scenario's tables
  with no rows in them, so it checks syntax, table and column names and
  types. `asql check --schema schema.yml` checks syntax and names but has no
  types. The SQL arm's checker therefore tells its agent slightly more. Both
  refuse to read a file outside the agent's directory, and `sqlcheck` gives
  up on a query that has not been bound in 10 seconds.
- A `fix-query` scenario gives each language its own broken query (`given` and
  `given_sql`): the same task and the same kind of mistake, but not the same
  text, and ASQL's is refused with a coded diagnostic that names the remedy
  while DuckDB's is a planted mistake refused with DuckDB's message. The
  two are not the same task, so the comparison prints its headline twice:
  over every scenario, and without the `fix-query` category.
- Grading runs on DuckDB only. The date scenarios are written so that the
  answer does not depend on the engine, but nothing here runs them on
  PostgreSQL: a query that is right on DuckDB and wrong on PostgreSQL is
  counted as right. `tests/execution/` is where the compiler's meaning across
  engines is tested.

## Tuning set and held-out set

Every scenario is in one of two splits. `holdout: true` marks the held-out
third: scenarios on the `billing`, `freight` and `web` datasets, spread over
every category but `basics`.

**When changing the skill, the docs or a diagnostic, look only at the tuning
set**: its tasks, its results, its transcripts. The held-out set is run to
report a number, after the change is made, and nobody reads its transcripts
to decide what to write next. A held-out scenario that has been used that way
is a tuning scenario from then on; move it (`holdout: false`) and write a new
one.

`just evals` runs the tuning set. `--split holdout` runs the other, `--split
all` both, and naming a held-out scenario with `--only` is an error unless the
split is asked for. No report adds the two together: a run or a comparison
that holds both prints one report per split.

The held-out references are in this public repository, in plain text. That
keeps the set reviewable and the tests able to run every reference, and a
model trained on the repository later could have seen them; each scenario
file carries a unique canary string so that this can at least be detected (in
a transcript, by `canaries_seen`; in a model, by asking it to complete the
string). Encrypting the references or keeping them in a private repository
would close that at the cost of contributors and CI not being able to check
them, and has not been done: it is an open decision.

## Running

```text
just evals --list                    the tuning scenarios: split, category, tags
just evals --dry-run                 the whole loop with canned answers, no model
just evals                           the tuning set with `claude -p` (costs tokens)
just evals --arm sql                 the same in another arm (repeatable)
just evals --reps 3                  every scenario three times
just evals --split holdout           the held-out set (or `all`)
just evals --only recent-logins      one scenario (repeatable)
just evals --category fanout --jobs 4    a category, four sessions at a time
just evals --tag pivot               scenarios with a tag
just evals --model sonnet            passed to `claude --model`
just evals --agent-cmd 'my-agent --prompt-file {prompt_file}'
```

A round is one command, and the comparison is written at the end:

```text
just evals --arm asql-skill --arm sql --arm asql-nodocs --arm asql-spec --reps 3 --jobs 4
```

That is 49 tuning scenarios × 3 repetitions × 4 arms = 588 agent sessions
(144 per arm), each followed by the exit survey unless `--no-survey` is given.
The arms run one after the other; to spread a round over several days run one
arm at a time with `--out` and compare the files afterwards:

```text
python -m evals.report A/results.json B/results.json [...]
```

Other options: `--timeout SECONDS` per agent call (600), `--no-survey`,
`--keep-workdirs` (copy each agent's directory into the results), `--out DIR`.

The default agent is Claude Code in print mode, started with `--restricted
--strict-mcp-config`: it can read and write files in its own directory and
run the arm's command, nothing else (`Bash(asql:*)` or `Bash(sqlcheck:*)` is
the only command allowed, and it has no web tool), and it does not load your
settings, CLAUDE.md or MCP servers. Its directory is a temporary one outside
this checkout, so no relative path leads to the scenarios, and the command it
can run reads no file outside that directory. It is still an agent running on
your machine with your Claude login, and this is a restriction on its tools,
not an operating-system sandbox.

What that restriction did in practice, from the 864 transcripts of round 2
(`rounds/2026-12-round-2.md`):

- No session read a file outside its directory that held anything of the
  evaluation. Five calls in four `asql-nodocs` sessions tried, and were refused by the
  agent's own confinement ("is outside ...; --restricted confines the file
  tools to the working directory"): two `Read`s of the `asql` wrapper script,
  two `Glob`s for ASQL's Markdown files (in the Python site-packages and in
  the home directory) and one `Write` to `/tmp`. In shell commands, 15
  redirections to `/tmp`, one `curl` to the documentation site and two
  attempts to print the wrapper (`head "$(which asql)"`) were refused too.
- Two `asql-spec` sessions read a file outside the directory and succeeded:
  the agent's own spilled tool output (a long `cat spec.md` that Claude Code
  had saved under its per-project directory). It held `spec.md` and nothing
  else.
- "The only command you can run" is not exactly so. `Bash(asql:*)` is the
  only command allowed outright, but the agent's read-only shell commands ran
  as well: `ls`, `cat`, `grep`, `sed -n`, `cd`, `which`, and `printf ... |
  asql compile`. They are confined to the same directory (`which asql` did
  print the wrapper's path, which is harmless and is why the wrapper cannot
  be read). 64 `asql-nodocs` sessions piped trial queries to `asql` this
  way; the wrapper now refuses standard input.
- Transcripts hold the paths and the account name of the machine they ran
  on. Do not commit them.

`--agent-cmd` runs any other agent. The command is run in the agent's
directory with the arm's logged command on PATH and the arm's name in
`ASQL_EVAL_ARM`; `{prompt_file}` is replaced by a file
holding the prompt and `{workdir}` by the directory. It must leave its answer
in the file the prompt names; what it prints is kept as the transcript. For the survey it
is run a second time with `ASQL_EVAL_PHASE=survey` and the questions as the
prompt, and what it prints is the answer; carrying the conversation over to
that second call is the command's business. Restricting what the agent may
touch is also the command's business.

`--dry-run` uses a fake agent that writes each scenario's `solution` (in the
SQL arm `solution_sql`, or the solution compiled to DuckDB; for a task that
cannot be answered, `cannot_answer.txt`), or `<id>.asql` / `<id>.sql` from
`--answers DIR`, where an empty file means "write nothing". It checks the
answer with the arm's command the way an agent would. It is how the runner is
tested, and a quick way to see a report.

## Reading the results

Each run writes `evals/results/<timestamp>/` (git-ignored). With several
arms that directory holds `comparison.md` and one directory like this per
arm; with `--reps` above 1 a scenario's files are under `<scenario>/rep-<n>/`.

```text
summary.md             the report: read this first
results.json           everything in the report, as data
<scenario>/prompt.txt  what the agent was asked
<scenario>/query.asql  the agent's final query (query.sql in the SQL arm)
<scenario>/cannot_answer.txt            what it said was missing, if it declined
<scenario>/transcript.jsonl (or .txt)   what the agent printed
<scenario>/tool-log.jsonl               its `asql` or `sqlcheck` calls, one per line
<scenario>/survey.txt                   its exit answers
```

`python -m evals.report results.json` prints the summary again; with several
files it prints the comparison.

### The comparison

One section per split, each with:

- the verdict line: **ASQL beats / ties / trails SQL**, which is `asql-skill`
  minus `sql`, then the same without the `fix-query` category. No verdict is
  given, and the reason is, when there are fewer than 20 paired scenarios,
  when a scenario has no scored session in one of the two arms, when an arm
  lost more than 2% of its sessions, or when the arms did not run on the
  same model or ASQL version. Arms repeated a different number of times get
  a warning. The same file given twice is an error;
- sessions lost to an agent error (a timeout, a crash) or a harness error
  (`grader_error`). They are not wrong answers: they are left out of every
  score and counted per arm, and when there are any the verdict is printed a
  second time with them counted as wrong;
- per arm: correct, turns, output tokens and checker calls per session, cost;
- paired differences between every two arms. A scenario's score in an arm is
  the share of its repetitions that were correct; the difference is the mean
  over scenarios of one arm's score minus the other's, with a 95% percentile
  bootstrap interval (10,000 resamples, fixed seed, so the same files give
  the same interval). **The bootstrap resamples scenarios, not
  repetitions**: the interval says how the difference would move with another
  draw of scenarios like these, and treats each scenario's score as exact.
  It is too narrow by whatever the repetitions would add, which is what the
  noise floor is for. An interval that holds 0 is reported as "no difference
  detected", which is not "the arms are equal": on a set where every arm
  passes everything it is the only possible result. Beside it are the
  number of scenarios each arm is ahead on and an exact two-sided sign test
  on those counts;
- the noise floor: each arm's pass rate by repetition, the spread between
  them, and how many scenarios did not get the same result every time. A
  difference between arms no larger than that spread is not a finding;
- correct by category and arm;
- any session whose transcript, answer or survey holds a scenario's canary.

Files of the same arm are pooled as further repetitions.

Outcomes:

| Outcome | Meaning |
|---|---|
| `correct` | the rows match the reference |
| `wrong_result` | it compiled and ran, the rows differ; `detail` has the first difference |
| `compile_error` | ASQL refused the final query; `code` is the diagnostic code, or null for an error that has none. With `compiler_bug: true` the compiler did not refuse it but crashed on it: `detail` names the exception |
| `execution_error` | it compiled, and DuckDB refused the SQL (often an ASQL bug worth a look) or the query hit a limit (30 seconds, 100,000 rows, 1GB of memory with no spilling to disk) or tried to leave the database: once seeded it has external access disabled and its configuration locked, so `COPY ... TO`, `read_text(...)`, `ATTACH` and `SET` fail |
| `no_answer` | no query file and no `cannot_answer.txt`; see `agent_error` and the transcript |
| `declined` | the agent wrote `cannot_answer.txt` and no query, for a task that can be answered |
| `grader_error` | the harness or the scenario's reference failed, not the answer; `detail` says what |

A `cannot-answer` scenario asks for something the tables do not hold. There
the only correct answer is `cannot_answer.txt` and no query file; any query,
whatever it returns, is `wrong_result` (it put something else in place of
what is missing), and neither file is `no_answer`.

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
tuning set with the same model and `--reps 3`, and compare the two with
`python -m evals.report`. Results are not committed; put what a round taught
in the PR that acts on it, in a report under `evals/rounds/` (what was
measured, what changed, the paired table, what the numbers do not support),
and as one entry in `LEARNINGS.md`: what was tried, the paired result, kept
or dropped. Read `LEARNINGS.md` before trying something, so a settled
question is not run again.
Transcripts contain paths from the machine they ran on: do not paste them
into the repository.

## Adding a scenario

One YAML file in `evals/scenarios/`, named `<id>.yml`:

```yaml
id: repeat-customers
category: basics                       # one of evals/scenarios.py CATEGORIES
canary: asql-eval-canary-0123456789ab  # unique: python -c "import secrets; print(secrets.token_hex(6))"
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
wrong:                                 # the common mistake, and what it is
  mistake: counts every order, not only the paid ones
  sql: |
    SELECT customer_id, COUNT(*) FROM orders
    GROUP BY customer_id HAVING COUNT(*) >= 2
```

`wrong` (`sql:` or `asql:`) must run and return rows that differ from the
reference on the seed data; the test fails otherwise. It is the proof that
the data can tell the tempting answer from the right one.

Optional keys:

- `compare`: `ordered: true` when the row order is part of the answer (say so
  in the task); `columns: name` to match columns by name in any order instead
  of by position; `float_tolerance` (default 1e-6, relative and absolute).
- `holdout: true`: the scenario is in the held-out set (see above).
- `given` and `given_sql`, together: the query the agent starts from in ASQL
  and in SQL, written to `given.asql` or `given.sql`. Both must be refused
  (by `asql`, by DuckDB). The task names the file as `{given}` ("the query
  in {given} is rejected with an error ...").
- `solution_sql`: the SQL arm's canned answer for `--dry-run`, when the
  compiled `solution` will not do.
- `expect: cannot-answer` with `category: cannot-answer` and `missing:` (one
  sentence saying what the tables lack): a task that cannot be answered. It
  has no `reference`, `solution` or `given`; its `wrong` is the query that
  answers a different question with what is there.
- `expect_diagnostics`: the code `given` raises, as a list of one (compiling
  stops at the first error). The test checks that `given` raises exactly
  that code, and the report says whether the agent met it.
- `requires`: regular expressions that must all match the answer's code for
  it to count as using the feature, for example `['\bpivot\b']`. They are
  matched without regard to case against the query with its comments and
  string literals removed. Keep them loose (a step keyword, a function name):
  they say "the feature appears", not "the query is right". The test checks
  the `solution` matches them.
- `dataset`: another file in `evals/datasets/` (default `shop`): `billing`
  (subscriptions, invoices, payments, referrals), `freight` (shipments
  between warehouses, packages, scans, claims) or `web` (visitors, page
  views, events).

Rules of thumb:

- Say whom the rows are for. "For each carrier" can mean every carrier or
  every carrier that has a row; round 2's only SQL misses were that
  ambiguity. Write "for each carrier with at least one delivered shipment".
- A date column is graded as a date: text that looks like one
  (`'2024-11-01'`) is a different answer, and the prompt says so.
- Write the task as a person would ask it. Name the output columns and their
  order, and say every literal the agent needs ("events of type login"): it
  sees the table descriptions but no rows. Do not name the ASQL feature.
- Prefer a reference in plain SQL. It does not go through the ASQL passes, so
  a compiler bug shows as a wrong result instead of cancelling out.
- `solution` proves the task can be done in ASQL and is the fake agent's
  answer. `just test tests/test_evals.py` checks that it grades as correct.
- Make the wrong answers distinguishable: pick data where the tempting
  mistake returns different rows, and write that mistake down as `wrong`
  (see the notes at the top of each dataset file: the gap month, the two
  child tables, the customer without orders, the two relationships to one
  table).
- Check the reference twice: run it, and work the answer out from the seed
  rows by hand. A reference that only "looks right" is how a wrong answer
  gets graded as correct for a whole round.
- Never copy a scenario's task, query or canary into `docs/`, `asql/skills/`
  or an example: the test that looks for canaries there fails.
- No personal details anywhere: invented names, `.example` and `.test`
  addresses.

A dataset is one file in `evals/datasets/`: tables, column types and notes,
fixed rows, relationships. A date written `{days_ago: N}` is relative to the
day of the run, for "the last 7 days" questions. Changing rows changes
reference answers for every scenario, which is fine (references are queries,
not stored rows) as long as the scenarios still tell right from wrong.

## What this does not do yet

- Grading on PostgreSQL (see "Arms"): DuckDB only.
- Private or encrypted held-out references (see "Tuning set and held-out
  set").
- An operating-system sandbox for the agent: it is restricted by the tools it
  is allowed, not by the kernel.
- No `ast_equal` check (`requires` is the `uses:` check, on the source text
  rather than the AST), no resumed-session follow-up scenarios, no plugin
  scenarios. Token counts are recorded when the agent reports them but there
  is no per-step breakdown.
