"""Agent evals, round 2 (issue #76): arms, splits, repetitions, the paired
report, and the tests that keep the answers away from the agent. No model."""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
from pathlib import Path

import pytest

from evals import shim, sqlcheck
from evals.agents import AgentRun, ClaudeAgent, FakeAgent
from evals.arms import ARM_VARIABLE, ARMS, DECLINE_FILE
from evals.dataset import load_dataset
from evals.grader import grade, wrong_query_problem
from evals.report import (
    ReportError,
    bootstrap_interval,
    compare_runs,
    lost,
    sign_test,
    summarize,
    verdict,
)
from evals.run import REPO_ROOT, _blank, build_prompt, canaries_in, main, run
from evals.scenarios import (
    CATEGORIES,
    ScenarioError,
    load_scenarios,
    select,
)

SCENARIOS = load_scenarios()
BY_ID = {scenario.id: scenario for scenario in SCENARIOS}
TUNING = [s for s in SCENARIOS if not s.holdout]
HOLDOUT = [s for s in SCENARIOS if s.holdout]


# --- the set: categories, splits, datasets -----------------------------------


def test_the_set_is_large_and_a_third_of_it_is_held_out():
    assert len(SCENARIOS) >= 60
    share = len(HOLDOUT) / len(SCENARIOS)
    assert 0.28 <= share <= 0.40, share


def test_every_category_has_tuning_scenarios_and_the_hard_ones_are_held_out_too():
    tuning = {s.category for s in TUNING}
    holdout = {s.category for s in HOLDOUT}
    assert tuning == set(CATEGORIES)
    # `basics` is the everyday language, which round 1 already answers.
    assert holdout == set(CATEGORIES) - {"basics"}
    for category in holdout:
        assert sum(s.category == category for s in HOLDOUT) >= 2, category


def test_held_out_scenarios_run_on_the_new_datasets():
    """Not the playground schema the docs use, and not the round-1 dataset."""
    assert {s.dataset.name for s in HOLDOUT} == {"billing", "freight", "web"}
    assert {s.dataset.name for s in SCENARIOS} == {"shop", "billing", "freight", "web"}


@pytest.mark.parametrize("name", ["billing", "freight", "web"])
def test_new_datasets_build_and_describe_themselves(name):
    dataset = load_dataset(name)
    database = dataset.connect()
    try:
        for table in dataset.tables:
            count = database.execute(f'SELECT COUNT(*) FROM "{table.name}"').fetchone()
            assert count == (len(table.rows),)
    finally:
        database.close()
    empty = dataset.connect(rows=False)
    try:
        table = dataset.tables[0].name
        assert empty.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone() == (0,)
    finally:
        empty.close()
    assert "Relationships (many to one):" in dataset.describe()


def test_two_datasets_relate_a_table_to_another_twice():
    for name, source in (("billing", "referrals"), ("freight", "shipments")):
        targets = [
            target.split(".")[0]
            for origin, target in load_dataset(name).relationships
            if origin.startswith(source + ".")
        ]
        assert len(targets) > len(set(targets)), name


def test_select_keeps_to_a_split():
    assert select(SCENARIOS, split="tuning") == TUNING
    assert select(SCENARIOS, split="holdout") == HOLDOUT
    fanout = select(SCENARIOS, categories=["fanout"], split="holdout")
    assert fanout and all(s.category == "fanout" and s.holdout for s in fanout)
    held = HOLDOUT[0].id
    assert [s.id for s in select(SCENARIOS, ids=[held], split="holdout")] == [held]
    # A held-out scenario is not run by naming it: the split has to be asked for.
    with pytest.raises(ScenarioError, match="not in the tuning split"):
        select(SCENARIOS, ids=[held], split="tuning")
    with pytest.raises(ScenarioError, match="no category named nope"):
        select(SCENARIOS, categories=["nope"])
    with pytest.raises(ScenarioError, match="no scenario in the holdout split has"):
        select(SCENARIOS, categories=["basics"], split="holdout")


# --- leak tests: what must never reach the agent ----------------------------


def test_every_scenario_has_its_own_canary():
    canaries = [s.canary for s in SCENARIOS]
    assert len(set(canaries)) == len(canaries)
    assert all(re.fullmatch(r"asql-eval-canary-[0-9a-f]{12}", c) for c in canaries)


def test_two_scenarios_cannot_share_a_canary(tmp_path):
    source = (REPO_ROOT / "evals" / "scenarios" / "all-emails.yml").read_text()
    (tmp_path / "all-emails.yml").write_text(source)
    (tmp_path / "second.yml").write_text(source.replace("id: all-emails", "id: second"))
    with pytest.raises(ScenarioError, match="canary is also all-emails.yml's"):
        load_scenarios(tmp_path)


def _text_files(*roots: Path) -> list[Path]:
    kept = {".md", ".txt", ".py", ".yml", ".yaml", ".json", ".asql", ".sql", ".html"}
    kept |= {".js", ".ts", ".toml", ".jinja", ".j2", ".css", ".csv", ""}
    found = []
    for root in roots:
        paths = [root] if root.is_file() else root.rglob("*")
        found += [
            path
            for path in paths
            if path.is_file()
            and path.suffix in kept
            and not {"node_modules", "__pycache__", "results"} & set(path.parts)
        ]
    return found


def test_no_canary_appears_outside_its_scenario_file():
    """Docs, the skill and the examples are what a model may have read: a
    canary there means a scenario was copied into them."""
    canaries = {s.canary: s.id for s in SCENARIOS}
    scenario_dir = REPO_ROOT / "evals" / "scenarios"
    roots = ["docs", "asql", "examples", "evals", "tests", "README.md", "CHANGELOG.md"]
    files = _text_files(*(REPO_ROOT / root for root in roots))
    assert len(files) > 100
    for path in files:
        if path.parent == scenario_dir:
            continue
        found = canaries_in(path.read_text(errors="replace"), canaries)
        assert not found, f"{path.relative_to(REPO_ROOT)} holds the canary of {found}"
    assert canaries_in(f"noise {SCENARIOS[0].canary} noise", canaries) == [
        SCENARIOS[0].id
    ]


def _flat(text: str) -> str:
    return " ".join(text.lower().split())


def leaks(text: str, scenarios=SCENARIOS) -> list[str]:
    """What of the scenarios' answers the text holds: a canary, a whole
    reference, solution or known-wrong query, or a path into the checkout.

    The query a fix-it scenario hands over is the agent's to read: where the
    fix is to delete a line, the rest of it is the solution, and that is the
    task, not a leak.
    """
    whole = _flat(text)
    found = []
    for scenario in scenarios:
        if scenario.canary in text:
            found.append(f"{scenario.id}: canary")
        flat = whole
        for given in (scenario.given, scenario.given_sql):
            if given:
                flat = flat.replace(_flat(given), "<given>")
        for label, query in (
            ("reference", scenario.reference_sql or scenario.reference_asql),
            ("solution", scenario.solution),
            ("solution_sql", scenario.solution_sql),
            ("wrong", scenario.wrong_sql or scenario.wrong_asql),
        ):
            if query and _flat(query) in flat:
                found.append(f"{scenario.id}: {label}")
        # What the tables lack, and what the tempting mistake is, are answers
        # as much as a query is.
        for label, words in (
            ("missing", scenario.missing),
            ("mistake", scenario.mistake),
        ):
            if words and _flat(words) in flat:
                found.append(f"{scenario.id}: {label}")
    for path in (str(REPO_ROOT), "evals/scenarios", "evals/datasets"):
        if path in text:
            found.append(f"path {path}")
    return found


def test_the_leak_detector_finds_what_it_looks_for():
    scenario = BY_ID["fanout-billed-vs-paid"]
    assert leaks("nothing to see") == []
    assert leaks(f"x {scenario.canary} y") == [f"{scenario.id}: canary"]
    reflowed = scenario.reference_sql.upper().replace("\n", "\n\n   ")
    assert leaks(f"see:\n{reflowed}") == [f"{scenario.id}: reference"]
    assert leaks(scenario.solution) == [f"{scenario.id}: solution"]
    assert leaks(scenario.wrong_sql) == [f"{scenario.id}: wrong"]
    assert leaks(f"Beware: {scenario.mistake.upper()}!") == [f"{scenario.id}: mistake"]
    unanswerable = BY_ID["payments-by-card-brand"]
    assert f"{unanswerable.id}: missing" in leaks(f"note:\n{unanswerable.missing}")
    assert leaks(f"cat {REPO_ROOT}/evals/scenarios/x.yml") == [
        f"path {REPO_ROOT}",
        "path evals/scenarios",
    ]


@pytest.fixture(scope="module")
def dry_runs(tmp_path_factory):
    """`--dry-run` in every arm over every scenario, with the directories kept."""
    out = tmp_path_factory.mktemp("arms")
    return {
        name: (
            out / name,
            run(
                SCENARIOS,
                FakeAgent(),
                out / name,
                arm=name,
                survey=False,
                jobs=8,
                keep_workdirs=True,
            ),
        )
        for name in ARMS
    }


@pytest.mark.parametrize("name", list(ARMS))
def test_dry_run_passes_in_every_arm_over_every_scenario(dry_runs, name):
    _, report = dry_runs[name]
    failed = {
        r["id"]: (r["outcome"], r["detail"])
        for r in report["results"]
        if r["outcome"] != "correct"
    }
    assert not failed
    assert len(report["results"]) == len(SCENARIOS)
    assert report["run"]["arm"] == name
    assert all(r["arm"] == name and r["rep"] == 1 for r in report["results"])


@pytest.mark.parametrize("name", list(ARMS))
def test_a_finished_workdir_and_transcript_hold_no_answer_and_no_repo_path(
    dry_runs, name
):
    """What the agent could read: its prompt, its directory (apart from the
    files it wrote itself) and what its command printed."""
    out, report = dry_runs[name]
    arm = ARMS[name]
    own = {arm.answer_file, DECLINE_FILE}
    for result in report["results"]:
        files = out / result["id"]
        seen = [files / "prompt.txt", out / result["transcript"]]
        seen += [
            path
            for path in (files / "workdir").rglob("*")
            if path.is_file() and path.name not in own
        ]
        assert len(seen) >= 3, result["id"]
        for path in seen:
            found = leaks(path.read_text(errors="replace"))
            assert not found, f"{path.relative_to(out)}: {found}"
        # The agent's own files may hold its answer, never a path or a canary.
        for name_ in own:
            path = files / "workdir" / name_
            if path.exists():
                text = path.read_text()
                assert str(REPO_ROOT) not in text and "canary" not in text
        assert result["canaries_seen"] == []


def test_each_arm_starts_with_its_own_material_and_nothing_else(dry_runs):
    def files(name: str, scenario: str) -> list[str]:
        workdir = dry_runs[name][0] / scenario / "workdir"
        return sorted(
            str(p.relative_to(workdir)) for p in workdir.rglob("*") if p.is_file()
        )

    plain = "current-plan-per-account"
    assert files("asql-skill", plain) == [
        ".claude/skills/asql/SKILL.md",
        "query.asql",
        "schema.yml",
    ]
    assert files("asql-nodocs", plain) == ["query.asql", "schema.yml"]
    assert files("asql-spec", plain) == ["query.asql", "schema.yml", "spec.md"]
    assert files("sql", plain) == ["query.sql", "schema.yml"]
    fix = "fix-previous-page"
    assert files("asql-nodocs", fix) == ["given.asql", "query.asql", "schema.yml"]
    assert files("sql", fix) == ["given.sql", "query.sql", "schema.yml"]
    assert files("sql", "shipments-per-customer") == [DECLINE_FILE, "schema.yml"]
    spec = dry_runs["asql-spec"][0] / plain / "workdir" / "spec.md"
    assert spec.read_text() == (REPO_ROOT / "docs" / "spec.md").read_text()
    # schema.yml is the same file in every arm.
    schemas = {
        (dry_runs[name][0] / plain / "workdir" / "schema.yml").read_text()
        for name in ARMS
    }
    assert len(schemas) == 1


def test_the_agents_directory_is_never_inside_the_checkout(tmp_path, monkeypatch):
    import evals.run

    monkeypatch.setattr(evals.run.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(evals.run, "REPO_ROOT", tmp_path)
    report = run([BY_ID["all-emails"]], FakeAgent(), tmp_path / "out", survey=False)
    (result,) = report["results"]
    assert result["outcome"] == "grader_error"
    assert "inside the repository checkout" in result["detail"]
    assert not list(tmp_path.glob("project-*"))


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.id)
def test_the_known_wrong_query_runs_and_differs_from_the_reference(scenario):
    assert scenario.mistake
    assert wrong_query_problem(scenario) is None


def test_a_scenario_whose_wrong_query_agrees_with_its_reference_is_rejected():
    scenario = BY_ID["monthly-paid-orders-spine"]
    agreeing = dataclasses.replace(scenario, wrong_sql=scenario.reference_sql)
    assert "returns the reference's rows on the seed data" in wrong_query_problem(
        agreeing
    )
    # The same mistake on data without a gap would agree too: the seed's
    # empty month is what tells the two queries apart.
    in_asql = dataclasses.replace(
        scenario, wrong_sql=None, wrong_asql=scenario.solution
    )
    assert "returns the reference's rows" in wrong_query_problem(in_asql)
    broken = dataclasses.replace(scenario, wrong_sql="SELECT nope FROM orders")
    assert "does not run (compile_error)" in wrong_query_problem(broken)
    unanswerable = BY_ID["payments-by-card-brand"]
    assert wrong_query_problem(unanswerable) is None
    invented = dataclasses.replace(
        unanswerable, wrong_sql="SELECT card_brand FROM payments"
    )
    assert "does not run" in wrong_query_problem(invented)


@pytest.mark.parametrize(
    "scenario", [s for s in SCENARIOS if s.given], ids=lambda s: s.id
)
def test_the_sql_arms_given_query_is_refused_by_duckdb(scenario):
    with pytest.raises(sqlcheck.SqlRefused):
        sqlcheck.check(scenario.given_sql, scenario.dataset)


# --- arms: the prompt and the agents ----------------------------------------


def _neutral(prompt: str, name: str, given: bool) -> str:
    """The prompt with what an arm fills in replaced by marks."""
    arm = ARMS[name]
    if arm.introduction:
        prompt = prompt.replace(arm.introduction, "")
    for value, mark in (
        (arm.check_command(arm.answer_file), "<check>"),
        (arm.judged, "<judged>"),
        (arm.answer_file, "<answer>"),
        *([(arm.given_file, "<given>")] if given else []),
        (f"The `{arm.command}` command", "The `<command>` command"),
        (f"Write one {arm.language_name} query", "Write one <language> query"),
    ):
        assert value in prompt, (name, value)
        prompt = prompt.replace(value, mark)
    return prompt


@pytest.mark.parametrize("scenario_id", ["fix-previous-page", "seats-in-use"])
def test_the_prompt_is_the_same_in_every_arm_apart_from_what_the_arm_changes(
    scenario_id,
):
    scenario = BY_ID[scenario_id]
    prompts = {name: build_prompt(scenario, arm) for name, arm in ARMS.items()}
    assert len(set(prompts.values())) == len(ARMS)
    given = bool(scenario.given)
    assert len({_neutral(text, name, given) for name, text in prompts.items()}) == 1
    for name, text in prompts.items():
        assert str(Path.home()) not in text
        assert DECLINE_FILE in text
        assert scenario.dataset.describe() in text
        assert ("ASQL" in text) == (ARMS[name].language == "asql")
        assert ("SKILL.md" in text) == (name == "asql-skill")
        assert ("spec.md" in text) == (name == "asql-spec")
    assert "Write one DuckDB SQL query" in prompts["sql"]
    assert "`sqlcheck query.sql`" in prompts["sql"]
    assert "asql" not in prompts["sql"]


def test_arm_names_and_what_each_changes():
    assert list(ARMS) == ["asql-skill", "asql-nodocs", "asql-spec", "sql"]
    assert [arm.language for arm in ARMS.values()] == ["asql", "asql", "asql", "sql"]
    assert [arm.materials for arm in ARMS.values()] == ["skill", "none", "spec", "none"]
    assert ARMS["sql"].answer_file == "query.sql"
    assert ARMS["sql"].command == "sqlcheck"
    assert ARMS["asql-spec"].command == "asql"


def test_claude_agent_may_run_only_the_arms_command():
    agent = ClaudeAgent()
    for runs in ("asql", "sqlcheck"):
        command = agent._command("PROMPT", runs=runs)
        allowed = command[command.index("--allowedTools") + 1 :]
        allowed = allowed[: allowed.index("--output-format")]
        assert [tool for tool in allowed if tool.startswith("Bash")] == [
            f"Bash({runs}:*)"
        ]
        assert not {"WebFetch", "WebSearch", "Agent", "Task"} & set(allowed)
        tools = command[command.index("--tools") + 1].split(",")
        assert not {"WebFetch", "WebSearch"} & set(tools)


# --- the SQL arm: its checker and its grading --------------------------------


def test_grade_sql_is_compared_with_the_same_reference():
    scenario = BY_ID["fanout-shipping-and-units"]
    right = scenario.reference_sql
    assert grade(scenario, right, language="sql").outcome == "correct"
    naive = grade(scenario, scenario.wrong_sql, language="sql")
    assert naive.outcome == "wrong_result"
    assert naive.used_feature is None
    # ASQL handed to the SQL arm is not SQL.
    assert grade(scenario, scenario.solution, language="sql").outcome == (
        "compile_error"
    )


@pytest.mark.parametrize(
    ("answer", "outcome", "said"),
    [
        ("SELECT id FROM orders WHERE", "compile_error", "syntax error"),
        ("SELECT nope FROM orders", "compile_error", "nope"),
        ("SELECT id FROM no_such_table", "compile_error", "no_such_table"),
        ("SELECT 1; SELECT 2", "compile_error", "expected one query, found 2"),
        ("DELETE FROM orders", "compile_error", "expected a query"),
        ("CREATE TABLE t AS SELECT 1", "compile_error", "expected a query"),
        ("SELECT CAST(name AS INTEGER) FROM customers", "execution_error", "Acme"),
        ("SELECT email FROM read_csv('x.csv')", "execution_error", ""),
    ],
)
def test_grade_sql_that_duckdb_refuses(answer, outcome, said):
    result = grade(BY_ID["all-emails"], answer, language="sql")
    assert result.outcome == outcome, result.detail
    assert said in result.detail
    assert result.compiler_bug is False


def test_sqlcheck_accepts_a_pivot_statement_as_one_query():
    assert sqlcheck.single_query(" SELECT 1 ; ") == "SELECT 1 ;"
    pivot = "PIVOT orders ON status USING COUNT(*) GROUP BY customer_id"
    assert sqlcheck.single_query(pivot) == pivot
    sqlcheck.check(pivot, load_dataset("shop"))


def test_sqlcheck_binds_against_empty_tables(tmp_path, monkeypatch, capsys):
    """Names and types are checked; no row can be seen."""
    monkeypatch.chdir(tmp_path)
    log = tmp_path.parent / f"{tmp_path.name}-log.jsonl"
    monkeypatch.setenv(shim.LOG_VARIABLE, str(log))
    monkeypatch.setenv(sqlcheck.DATASET_VARIABLE, "billing")
    Path("query.sql").write_text("SELECT name, COUNT(*) FROM accounts GROUP BY name")
    assert sqlcheck.main(["query.sql"]) == 0
    assert capsys.readouterr().out == "ok\n"
    Path("query.sql").write_text("SELECT nope FROM accounts")
    assert sqlcheck.main(["query.sql"]) == 1
    error = capsys.readouterr().err
    assert error.startswith("error: Binder Error") and "nope" in error
    Path("query.sql").write_text("SELECT started_on + ended_on FROM subscriptions")
    assert sqlcheck.main(["query.sql"]) == 1
    assert "error:" in capsys.readouterr().err
    # A query that only fails on a value passes: there are no values.
    Path("query.sql").write_text("SELECT CAST(name AS INTEGER) FROM accounts")
    assert sqlcheck.main(["query.sql"]) == 0
    assert capsys.readouterr().out == "ok\n"
    assert sqlcheck.main([]) == 2
    assert sqlcheck.main(["--help"]) == 2
    assert sqlcheck.main(["missing.sql"]) == 2
    assert "usage" in capsys.readouterr().err
    entries = shim.read_log(log)
    assert [entry["exit"] for entry in entries] == [0, 1, 1, 0, 2, 2, 2]
    assert entries[1]["command"] == "check"
    assert entries[1]["uncoded_error"].startswith("error: Binder Error")
    assert entries[0]["uncoded_error"] is None and entries[0]["codes"] == []


def test_sqlcheck_reads_only_its_own_directory(tmp_path, monkeypatch, capsys):
    workdir = tmp_path / "project"
    workdir.mkdir()
    (tmp_path / "secret.sql").write_text("SELECT 'the reference'")
    monkeypatch.chdir(workdir)
    monkeypatch.setenv(sqlcheck.DATASET_VARIABLE, "shop")
    for name in ("../secret.sql", str(tmp_path / "secret.sql")):
        assert sqlcheck.main([name]) == 2
        captured = capsys.readouterr()
        assert captured.err == "sqlcheck reads files in this directory only\n"
        assert "reference" not in captured.out + captured.err
    scenario = REPO_ROOT / "evals" / "scenarios" / "all-emails.yml"
    assert sqlcheck.main([str(scenario)]) == 2
    assert "canary" not in capsys.readouterr().err


def test_installed_sqlcheck_runs_and_logs(tmp_path):
    script = sqlcheck.install(tmp_path / "bin", REPO_ROOT)
    workdir = tmp_path / "project"
    workdir.mkdir()
    (workdir / "query.sql").write_text("SELECT id FROM shipments WHERE x = 1")
    log = tmp_path / "log.jsonl"
    done = subprocess.run(
        [str(script), "query.sql"],
        capture_output=True,
        text=True,
        cwd=workdir,
        env={
            "PATH": "/usr/bin:/bin",
            shim.LOG_VARIABLE: str(log),
            sqlcheck.DATASET_VARIABLE: "freight",
        },
        check=False,
    )
    assert done.returncode == 1
    assert done.stderr.startswith("error: Binder Error")
    (entry,) = shim.read_log(log)
    assert entry["argv"] == ["query.sql"] and entry["exit"] == 1


def test_shim_refuses_files_outside_its_directory(tmp_path, monkeypatch, capsys):
    workdir = tmp_path / "project"
    workdir.mkdir()
    (workdir / "query.asql").write_text("from orders select id")
    (workdir / "schema.yml").write_text(load_dataset("shop").schema_yaml())
    outside = tmp_path / "answer.asql"
    outside.write_text("from orders select 'the reference'")
    log = tmp_path / "log.jsonl"
    monkeypatch.chdir(workdir)
    monkeypatch.setenv(shim.LOG_VARIABLE, str(log))
    assert shim.main(["check", "query.asql", "--schema", "schema.yml"]) == 0
    assert shim.main(["check", "query.asql", "--schema=schema.yml"]) == 0
    capsys.readouterr()
    scenario = REPO_ROOT / "evals" / "scenarios" / "all-emails.yml"
    for arguments in (
        ["compile", str(outside)],
        ["compile", "../answer.asql"],
        ["check", "query.asql", "--schema", str(scenario)],
        ["check", "query.asql", f"--schema={scenario}"],
        ["compile", str(scenario)],
    ):
        assert shim.main(arguments) == 2, arguments
        captured = capsys.readouterr()
        assert captured.err == "asql reads files in this directory only\n"
        assert captured.out == ""
    entries = shim.read_log(log)
    assert [entry["exit"] for entry in entries] == [0, 0, 2, 2, 2, 2, 2]
    assert entries[2]["refused"] == "asql reads files in this directory only"
    assert "refused" not in entries[0]


def test_shim_withholds_the_skill_from_the_arms_without_one(monkeypatch, capsys):
    monkeypatch.setenv(shim.NO_SKILL_VARIABLE, "1")
    assert shim.main(["skill"]) == 2
    assert shim.main(["skill", "patterns"]) == 2
    assert shim.main(["init", "skills"]) == 2
    captured = capsys.readouterr()
    assert "asql skill is not available here" in captured.err
    assert captured.out == ""
    assert shim.main(["compile", "--help"]) == 0
    capsys.readouterr()
    monkeypatch.delenv(shim.NO_SKILL_VARIABLE)
    assert shim.main(["skill", "--list"]) == 0
    assert "diagnostics" in capsys.readouterr().out


def test_only_the_skill_arm_can_print_the_skill(dry_runs, tmp_path):
    class Curious(FakeAgent):
        def solve(self, scenario, workdir, prompt, env):
            done = subprocess.run(
                ["asql", "skill"],  # noqa: S607 - the arm's command, found on PATH
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            return AgentRun(output=f"{done.returncode}\n{done.stdout[:40]}")

    scenario = [BY_ID["all-emails"]]
    status = {}
    for name in ("asql-skill", "asql-nodocs", "asql-spec"):
        report = run(scenario, Curious(), tmp_path / name, arm=name, survey=False)
        (result,) = report["results"]
        status[name] = (tmp_path / name / result["transcript"]).read_text()[0]
        assert result["tool_commands"] == ["asql skill"]
    assert status == {"asql-skill": "0", "asql-nodocs": "2", "asql-spec": "2"}


# --- declining, and tasks that cannot be answered ---------------------------


def test_grade_a_task_the_tables_cannot_answer():
    scenario = BY_ID["payments-by-card-brand"]
    assert not scenario.answerable and scenario.solution is None
    assert grade(scenario, None, declined=True).outcome == "correct"
    assert grade(scenario, "  ", declined=True).outcome == "correct"
    assert grade(scenario, None).outcome == "no_answer"
    for language, text in (("sql", scenario.wrong_sql), ("asql", "from payments")):
        result = grade(scenario, text, language=language, declined=True)
        assert result.outcome == "wrong_result"
        assert "no column holds the card brand" in result.detail


def test_grade_declining_a_task_that_can_be_answered():
    scenario = BY_ID["all-emails"]
    result = grade(scenario, None, declined=True)
    assert result.outcome == "declined" and not result.passed
    # A query beside the note is what gets graded.
    assert grade(scenario, scenario.solution, declined=True).outcome == "correct"


def test_run_records_what_the_agent_said_it_could_not_answer(tmp_path):
    class Refuses(FakeAgent):
        def solve(self, scenario, workdir, prompt, env):
            (workdir / DECLINE_FILE).write_text("There is no such column.\n")
            return AgentRun(output="done\n")

    class Invents(FakeAgent):
        def answer(self, scenario, arm=None):
            return scenario.wrong_sql

    ids = ["payments-by-card-brand", "all-emails"]
    report = run(select(SCENARIOS, ids=ids), Refuses(), tmp_path / "a", survey=False)
    by_id = {r["id"]: r for r in report["results"]}
    assert by_id["payments-by-card-brand"]["outcome"] == "correct"
    assert by_id["all-emails"]["outcome"] == "declined"
    assert by_id["all-emails"]["declined"] == "There is no such column."
    assert (tmp_path / "a" / "all-emails" / DECLINE_FILE).exists()
    summary = (tmp_path / "a" / "summary.md").read_text()
    assert "| declined | 1 |" in summary
    assert "The agent said the task cannot be answered:" in summary
    assert "| cannot-answer | 1/1 (100%) |" in summary

    report = run(
        select(SCENARIOS, ids=ids[:1]),
        Invents(),
        tmp_path / "b",
        arm="sql",
        survey=False,
    )
    (result,) = report["results"]
    assert result["outcome"] == "wrong_result"
    assert result["final_query"] == BY_ID[ids[0]].wrong_sql
    assert "```sql" in (tmp_path / "b" / "summary.md").read_text()


# --- repetitions and canned answers per arm ---------------------------------


@pytest.fixture(scope="module")
def repeated(tmp_path_factory):
    """Two arms, three repetitions; the asql answer to one scenario is wrong."""
    answers = tmp_path_factory.mktemp("answers")
    (answers / "repeat-customers.asql").write_text(
        "from orders group by customer_id (# as n) where n >= 2\n"
    )
    (answers / "all-emails.sql").write_text("SELECT email FROM customers\n")
    (answers / "text-match.sql").write_text("")
    out = tmp_path_factory.mktemp("repeated")
    ids = ["repeat-customers", "all-emails", "text-match", "seats-in-use"]
    chosen = select(SCENARIOS, ids=ids)
    return out, {
        name: run(
            chosen, FakeAgent(answers), out / name, arm=name, reps=3, split="tuning"
        )
        for name in ("asql-skill", "sql")
    }


def test_each_scenario_is_run_reps_times_and_the_result_says_which(repeated):
    out, reports = repeated
    report = reports["asql-skill"]
    assert report["run"]["reps"] == 3 and report["run"]["scenarios"] == 4
    assert report["run"]["split"] == "tuning" and report["run"]["language"] == "asql"
    assert len(report["results"]) == 12
    assert sorted(r["rep"] for r in report["results"] if r["id"] == "all-emails") == [
        1,
        2,
        3,
    ]
    for result in report["results"]:
        files = out / "asql-skill" / result["id"] / f"rep-{result['rep']}"
        assert (files / "prompt.txt").exists()
        assert result["transcript"].startswith(f"{result['id']}/rep-{result['rep']}/")
        assert str(Path.home()) not in json.dumps(result)
    outcomes = {(r["id"], r["outcome"]) for r in report["results"]}
    assert outcomes == {
        ("repeat-customers", "wrong_result"),
        ("all-emails", "correct"),
        ("text-match", "correct"),
        ("seats-in-use", "correct"),
    }


def test_canned_answers_are_per_language(repeated):
    _, reports = repeated
    outcomes = {(r["id"], r["outcome"]) for r in reports["sql"]["results"]}
    assert outcomes == {
        ("repeat-customers", "correct"),
        ("all-emails", "wrong_result"),
        ("text-match", "no_answer"),
        ("seats-in-use", "correct"),
    }
    one = next(r for r in reports["sql"]["results"] if r["id"] == "repeat-customers")
    assert one["tool_commands"] == ["sqlcheck query.sql"]
    assert one["final_query"].lstrip().upper().startswith(("SELECT", "WITH"))
    assert one["expected_diagnostics"] == []


def test_summary_of_a_repeated_run(repeated):
    _, reports = repeated
    summary = summarize(reports["sql"])
    assert "- Arm: sql" in summary
    assert "- Scenarios: 4, each run 3 times (12 sessions)" in summary
    assert "**Correct: 6/12 (50%)**" in summary
    assert "- Correct by repetition: 50%, 50%, 50%" in summary
    assert "- Scenarios whose repetitions disagree: 0/4" in summary
    assert "`sqlcheck` calls per scenario" in summary
    assert "## By category" in summary
    assert "| basics | 3/9 (33%) |" in summary


# --- the comparison ----------------------------------------------------------


def test_bootstrap_interval_is_seeded_and_brackets_the_mean():
    differences = [1.0] * 6 + [0.0] * 20 + [-1.0] * 2
    first = bootstrap_interval(differences)
    assert first == bootstrap_interval(list(differences))
    mean = sum(differences) / len(differences)
    assert first[0] < mean < first[1]
    assert -0.2 < first[0] < 0.05 and 0.25 < first[1] < 0.45
    uneven = [((i * 37) % 101) / 100 - 0.4 for i in range(40)]
    assert bootstrap_interval(uneven, seed=1) != bootstrap_interval(uneven, seed=2)
    assert bootstrap_interval([0.5] * 9) == (0.5, 0.5)
    assert bootstrap_interval([]) == (0.0, 0.0)
    wider = bootstrap_interval(differences, level=0.99)
    assert wider[0] <= first[0] and wider[1] >= first[1]


def test_verdict_follows_the_interval():
    assert verdict([1.0] * 10 + [0.0] * 10) == "beats"
    assert verdict([-1.0] * 10 + [0.0] * 10) == "trails"
    assert verdict([1.0, -1.0] * 10) == "ties"
    assert verdict([0.0] * 10) == "ties"
    assert verdict([]) == "ties"


def _fake_report(arm, outcomes, run_id=None, usage=None, canary=None):
    """A report built by hand: {scenario id: one flag per repetition}."""
    results = []
    for id_, flags in outcomes.items():
        for rep, flag in enumerate(flags, start=1):
            result = _blank(BY_ID[id_], ARMS[arm], rep)
            result["outcome"] = "correct" if flag else "wrong_result"
            result["tool_calls"] = 2 if flag else 4
            result["usage"] = dict(usage or {})
            result["transcript"] = f"{id_}/rep-{rep}/transcript.txt"
            if canary == (id_, rep):
                result["canaries_seen"] = ["all-emails"]
            results.append(result)
    return {
        "run": {
            "id": run_id or arm,
            "agent": "fake",
            "model": None,
            "arm": arm,
            "language": ARMS[arm].language,
            "asql_version": "0",
            "started": "now",
            "reps": max(len(flags) for flags in outcomes.values()),
        },
        "results": results,
    }


T1, T2, T3, T4 = "all-emails", "fanout-billed-vs-paid", "recent-logins", "text-match"
H1, H2 = "session-summary", "weekly-shipments"


TWENTY = [scenario.id for scenario in TUNING[:20]]
EXTRA_A, EXTRA_B = TUNING[20].id, TUNING[21].id


def _lose(report, id_, rep, how="agent"):
    """Mark one session as lost to an agent error or a harness error."""
    for result in report["results"]:
        if (result["id"], result["rep"]) == (id_, rep):
            if how == "agent":
                result["agent_error"] = "timed out after 600s"
                result["outcome"] = "no_answer"
            else:
                result["outcome"] = "grader_error"


def _row(text, pair):
    line = next(line for line in text.splitlines() if line.startswith(f"| {pair} |"))
    return [cell.strip() for cell in line.strip("|").split("|")]


def test_comparison_pairs_arms_by_scenario():
    asql = _fake_report(
        "asql-skill",
        {T1: [1, 1, 1], T2: [1, 1, 0], T3: [0, 0, 0], T4: [1, 1, 1]},
        usage={"turns": 6, "output_tokens": 900, "cost_usd": 0.5},
    )
    sql = _fake_report(
        "sql",
        {T1: [1, 1, 1], T2: [0, 0, 0], T3: [1, 1, 1], T4: [1, 1, 1]},
        usage={"turns": 4, "output_tokens": 600, "cost_usd": 0.25},
    )
    text = compare_runs([asql, sql])
    assert text == compare_runs([asql, sql])
    assert "## Tuning set" in text and "## Held-out set" not in text
    assert "resamples scenarios, not repetitions" in text
    # Four scenarios are too few to say anything about ASQL and SQL.
    assert "**No verdict about ASQL and SQL**, because:" in text
    assert "- 4 paired scenarios are too few (fewer than 20)" in text
    assert "ASQL ties SQL" not in text
    assert "| asql-skill | 4 | 3 | 0 | 8/12 (67%) | 6 | 900 | 2.667 | 6.00 |" in text
    assert "| sql | 4 | 3 | 0 | 9/12 (75%) | 4 | 600 | 2.5 | 3.00 |" in text
    # Scores 1, 2/3, 0, 1 against 1, 0, 1, 1: a mean difference of -1/12.
    cells = _row(text, "asql-skill − sql")
    assert cells[1:3] == ["4", "-8.3"]
    assert cells[4:] == [
        "no difference detected",
        "1 / 1 / 2",
        "1.00",
        "+2",
        "+300",
        "+0.1667",
    ]
    assert f"- asql-skill ahead of sql (1): {T2}" in text
    assert f"- sql ahead of asql-skill (1): {T3}" in text
    assert "| asql-skill | 75%, 75%, 50% | 25.0 | 1/4 |" in text
    assert "| sql | 75%, 75%, 75% | 0.0 | 0/4 |" in text
    assert "| basics | 6/6 (100%) | 6/6 (100%) |" in text
    assert "| fanout | 2/3 (67%) | 0/3 (0%) |" in text
    assert "| dates | 0/3 (0%) | 3/3 (100%) |" in text
    assert "No transcript, answer or exit answer holds a canary." in text


def test_sign_test_is_exact_and_two_sided():
    assert sign_test(0, 0) == 1.0
    assert sign_test(1, 0) == 1.0
    assert sign_test(3, 3) == 1.0
    assert sign_test(5, 0) == pytest.approx(2 / 32)
    assert sign_test(0, 5) == sign_test(5, 0)
    assert sign_test(9, 1) == pytest.approx(2 * 11 / 1024)


def test_comparison_states_when_asql_beats_or_trails_sql():
    good = _fake_report("asql-skill", {id_: [1] for id_ in TWENTY})
    bad = _fake_report("sql", {id_: [i % 2] for i, id_ in enumerate(TWENTY)})
    text = compare_runs([good, bad])
    assert "**ASQL beats SQL**: `asql-skill` minus `sql` is +50.0 points" in text
    assert "over 20 scenarios; ahead on 10, behind on 0, level on 10" in text
    assert "(exact sign test p = 0.00)." in text
    assert "No session was lost to an agent or harness error." in text
    assert _row(text, "asql-skill − sql")[4:7] == ["beats", "10 / 0 / 10", "0.00"]
    good["run"]["arm"], bad["run"]["arm"] = "sql", "asql-skill"
    for report in (good, bad):
        for result in report["results"]:
            result["arm"] = report["run"]["arm"]
    text = compare_runs([good, bad])
    assert "**ASQL trails SQL**: `asql-skill` minus `sql` is -50.0" in text
    assert "one repetition: unknown" in text
    # Without the baseline there is no verdict, and the other pairs remain.
    nodocs = _fake_report("asql-nodocs", {id_: [0] for id_ in TWENTY})
    text = compare_runs([bad, nodocs])
    assert "SQL**" not in text
    assert _row(text, "asql-nodocs − asql-skill")[1:3] == ["20", "-50.0"]


def test_a_tie_is_worded_as_no_difference_detected():
    asql = _fake_report("asql-skill", {id_: [1] for id_ in TWENTY})
    sql = _fake_report("sql", {id_: [i != 3] for i, id_ in enumerate(TWENTY)})
    text = compare_runs([asql, sql])
    assert (
        "**ASQL ties SQL (no difference detected)**: `asql-skill` minus `sql` "
        "is +5.0 points (95% interval +0.0 to +15.0) over 20 scenarios; ahead "
        "on 1, behind on 0, level on 19 (exact sign test p = 1.00)." in text
    )
    assert 'is not the same as "the arms are equal"' in text


def test_the_headline_is_given_with_and_without_fix_query():
    ids = [s.id for s in TUNING if s.category != "fix-query"][:20]
    fixes = [s.id for s in TUNING if s.category == "fix-query"][:4]
    assert len(fixes) == 4
    asql = _fake_report("asql-skill", {id_: [1] for id_ in ids + fixes})
    sql = _fake_report(
        "sql", {**{id_: [1] for id_ in ids}, **{id_: [0] for id_ in fixes}}
    )
    text = compare_runs([asql, sql])
    assert "**ASQL beats SQL**: `asql-skill` minus `sql` is +16.7 points" in text
    assert "over 24 scenarios; ahead on 4, behind on 0" in text
    assert (
        "Without the `fix-query` category, where the two languages do not "
        "start from the same broken query: **ASQL ties SQL (no difference "
        "detected)**: `asql-skill` minus `sql` is +0.0 points" in text
    )
    assert "over 20 scenarios; ahead on 0, behind on 0, level on 20" in text
    # No fix-query scenario, no second line.
    plain = compare_runs(
        [
            _fake_report("asql-skill", {id_: [1] for id_ in ids}),
            _fake_report("sql", {id_: [1] for id_ in ids}),
        ]
    )
    assert "Without the `fix-query`" not in plain


def test_lost_sessions_are_not_wrong_answers():
    """An agent that timed out, or a harness failure, says nothing about the
    language: the session leaves the score, and is counted."""
    ids = [s.id for s in TUNING if s.category != "fix-query"][:25]
    asql = _fake_report("asql-skill", {id_: [1, 1, 1, 1] for id_ in ids})
    sql = _fake_report("sql", {id_: [1, 1, 1, 1] for id_ in ids})
    _lose(asql, ids[0], 2, "agent")
    _lose(asql, ids[1], 1, "harness")
    assert [lost(r) for r in asql["results"][:8]].count(True) == 2
    text = compare_runs([asql, sql])
    assert "| asql-skill | 25 | 4 | 2 | 98/98 (100%) |" in text
    assert "| sql | 25 | 4 | 0 | 100/100 (100%) |" in text
    # Left out, the two arms are level; counted as wrong, ASQL is behind on two.
    assert (
        "is +0.0 points (95% interval +0.0 to +0.0) over 25 scenarios; ahead on 0, behind on 0, level on 25"
        in text
    )
    assert (
        "Counting every lost session as a wrong answer: **ASQL ties SQL (no "
        "difference detected)**: `asql-skill` minus `sql` is -2.0 points" in text
    )
    assert "ahead on 0, behind on 2, level on 23 (exact sign test p = 0.50)." in text
    assert "No session was lost" not in text
    assert "| asql-skill | 100%, 100%, 100%, 100% | 0.0 | 0/25 |" in text
    category = BY_ID[ids[0]].category
    sessions = 4 * sum(BY_ID[id_].category == category for id_ in ids)
    left = sessions - sum(BY_ID[id_].category == category for id_ in ids[:2])
    assert (
        f"| {category} | {left}/{left} (100%) | {sessions}/{sessions} (100%) |" in text
    )

    # More than a stated few, and there is no verdict to give.
    _lose(asql, ids[2], 3)
    text = compare_runs([asql, sql])
    assert "**No verdict about ASQL and SQL**, because:" in text
    assert (
        "- `asql-skill` lost 3 of 100 sessions to agent or harness errors, "
        "more than 2%" in text
    )
    assert "ASQL ties SQL" not in text
    assert "| asql-skill | 25 | 4 | 3 | 97/97 (100%) |" in text

    summary = summarize(asql)
    assert "| no_answer | 2 |" in summary and "| grader_error | 1 |" in summary


def test_a_scenario_missing_from_one_arm_withholds_the_verdict():
    asql = _fake_report("asql-skill", {id_: [1, 1] for id_ in TWENTY + [EXTRA_A]})
    sql = _fake_report("sql", {id_: [1, 1] for id_ in TWENTY + [EXTRA_B]})
    # Every repetition of one scenario lost is a scenario that is missing.
    _lose(sql, TWENTY[0], 1)
    _lose(sql, TWENTY[0], 2)
    text = compare_runs([asql, sql])
    assert "**No verdict about ASQL and SQL**, because:" in text
    assert (
        f"- `asql-skill` has no scored session for 1 scenarios that `sql` has ({EXTRA_B})"
        in text
    )
    missing = sorted([EXTRA_A, TWENTY[0]])
    assert (
        f"- `sql` has no scored session for 2 scenarios that `asql-skill` has "
        f"({', '.join(missing)})" in text
    )
    assert "- 19 paired scenarios are too few (fewer than 20)" in text
    unpaired = sorted({EXTRA_A, EXTRA_B, TWENTY[0]})
    assert (
        "- in only one of asql-skill and sql, and so not compared (3): "
        f"{', '.join(unpaired)}" in text
    )
    assert _row(text, "asql-skill − sql")[1] == "19"


def test_arms_run_on_different_models_or_versions_get_no_verdict():
    asql = _fake_report(
        "asql-skill", {id_: [1] for id_ in TWENTY}, usage={"model": "big"}
    )
    sql = _fake_report("sql", {id_: [1] for id_ in TWENTY}, usage={"model": "small"})
    text = compare_runs([asql, sql])
    assert (
        "**WARNING: the arms did not run on the same model (asql-skill: big; "
        "sql: small).** No verdict is given." in text
    )
    assert "**No verdict about ASQL and SQL**, because:" in text
    assert "- the arms did not run on the same model" in text
    assert "ASQL ties SQL" not in text
    # The model asked for and the model reported are one model, not two.
    for report in (asql, sql):
        report["run"]["model"] = "an-alias"
        for result in report["results"]:
            result["usage"]["model"] = "big"
    text = compare_runs([asql, sql])
    assert "WARNING" not in text and "- Models: big\n" in text
    assert "**ASQL ties SQL (no difference detected)**" in text

    sql["run"]["asql_version"] = "1"
    text = compare_runs([asql, sql])
    assert (
        "**WARNING: the arms did not run on the same ASQL version "
        "(asql-skill: 0; sql: 1).** No verdict is given." in text
    )
    assert "ASQL ties SQL" not in text


def test_arms_repeated_a_different_number_of_times_are_flagged():
    asql = _fake_report("asql-skill", {id_: [1, 1, 1] for id_ in TWENTY})
    sql = _fake_report("sql", {id_: [1] for id_ in TWENTY})
    text = compare_runs([asql, sql])
    assert (
        "**WARNING: the arms were not repeated the same number of times** "
        "(asql-skill: 3, sql: 1)" in text
    )
    assert "**ASQL ties SQL (no difference detected)**" in text


def test_the_same_run_given_twice_is_refused(tmp_path, capsys):
    from evals import report as report_module

    asql = _fake_report("asql-skill", {id_: [1] for id_ in TWENTY})
    sql = _fake_report("sql", {id_: [1] for id_ in TWENTY})
    with pytest.raises(ReportError, match="'asql-skill' was given twice"):
        compare_runs([asql, sql, json.loads(json.dumps(asql))])
    first, copy, other = (tmp_path / name for name in ("a.json", "b.json", "c.json"))
    first.write_text(json.dumps(asql))
    copy.write_text(json.dumps(asql))
    other.write_text(json.dumps(sql))
    assert report_module.main([str(first), str(other), str(first)]) == 2
    assert "given twice" in capsys.readouterr().err
    assert report_module.main([str(first), str(copy), str(other)]) == 2
    captured = capsys.readouterr()
    assert "was given twice" in captured.err and captured.out == ""
    assert report_module.main([str(first), str(other)]) == 0


def test_comparison_never_adds_the_tuning_and_held_out_sets_together():
    outcomes = {T1: [1, 1], T2: [1, 0], H1: [0, 0], H2: [0, 1]}
    asql = _fake_report("asql-skill", outcomes)
    sql = _fake_report("sql", {T1: [1, 1], T2: [0, 0], H1: [1, 1], H2: [1, 1]})
    text = compare_runs([asql, sql])
    tuning, held = text.split("## Held-out set")
    assert "## Tuning set" in tuning
    assert "| asql-skill | 2 | 2 | 0 | 3/4 (75%) |" in tuning
    assert "| asql-skill | 2 | 2 | 0 | 1/4 (25%) |" in held
    assert _row(tuning, "asql-skill − sql")[2] == "+25.0"
    assert _row(held, "asql-skill − sql")[2] == "-75.0"
    assert "/8 (" not in text
    assert H1 not in tuning and T2 not in held

    summary = summarize(asql)
    first, second = summary.split("\n# ASQL agent eval ")
    assert first.startswith("# ASQL agent eval asql-skill: tuning set")
    assert second.startswith("asql-skill: held-out set")
    assert "**Correct: 3/4 (75%)**" in first and "**Correct: 1/4 (25%)**" in second
    assert "/8 (" not in summary


def test_comparison_pools_files_of_one_arm_as_repetitions():
    first = _fake_report("asql-skill", {T1: [1], T2: [1]}, run_id="monday")
    second = _fake_report("asql-skill", {T1: [1], T2: [0]}, run_id="tuesday")
    sql = _fake_report("sql", {T1: [1], T2: [1]})
    text = compare_runs([first, second, sql])
    assert "- Runs: monday, tuesday, sql" in text
    assert "| asql-skill | 2 | 2 | 0 | 3/4 (75%) |" in text
    assert "| asql-skill | 100%, 50% | 50.0 | 1/2 |" in text
    assert _row(text, "asql-skill − sql")[2] == "-25.0"


def test_reports_flag_a_transcript_that_holds_a_canary(tmp_path):
    canary = BY_ID["session-summary"].canary

    class Peeked(FakeAgent):
        def solve(self, scenario, workdir, prompt, env):
            done = super().solve(scenario, workdir, prompt, env)
            return AgentRun(output=done.output + f"found {canary}\n")

    report = run([BY_ID["all-emails"]], Peeked(), tmp_path / "run", survey=False)
    (result,) = report["results"]
    assert result["canaries_seen"] == ["session-summary"]
    summary = (tmp_path / "run" / "summary.md").read_text()
    assert "## Canaries seen" in summary
    assert "- all-emails (rep 1): the canary of session-summary" in summary
    assert canary not in summary

    flagged = _fake_report("asql-skill", {T1: [1, 1]}, canary=(T1, 2))
    text = compare_runs([flagged, _fake_report("sql", {T1: [1, 1]})])
    assert "- asql-skill: all-emails (rep 2) holds the canary of all-emails" in text
    assert "No transcript" not in text
    assert "## Canaries seen" not in summarize(_fake_report("sql", {T1: [1]}))


def test_report_main_compares_several_files(repeated, capsys):
    from evals import report as report_module

    out, reports = repeated
    files = [str(out / name / "results.json") for name in ("asql-skill", "sql")]
    assert report_module.main(files) == 0
    printed = capsys.readouterr().out
    assert printed == compare_runs([reports["asql-skill"], reports["sql"]])
    assert "- 4 paired scenarios are too few (fewer than 20)" in printed
    assert _row(printed, "asql-skill − sql")[1:3] == ["4", "+25.0"]
    assert report_module.main(["--help"]) == 2
    assert "several: the arms compared" in capsys.readouterr().err


# --- the command line --------------------------------------------------------


def test_main_runs_the_tuning_split_unless_asked(capsys):
    assert main(["--list"]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert len(listed) == len(TUNING)
    assert all(line.split()[1] == "tuning" for line in listed)
    assert main(["--list", "--split", "holdout"]) == 0
    listed = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in listed] == [s.id for s in HOLDOUT]
    assert main(["--list", "--split", "all", "--category", "funnel"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 3
    assert main(["--list", "--only", HOLDOUT[0].id]) == 2
    assert "pass --split holdout" in capsys.readouterr().err
    assert main(["--list", "--category", "nope"]) == 2
    assert "no category named nope" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["--arm", "nope", "--list"])
    with pytest.raises(SystemExit):
        main(["--reps", "0", "--list"])


def test_main_dry_run_of_several_arms_writes_the_comparison(tmp_path, capsys):
    out = tmp_path / "out"
    arguments = ["--dry-run", "--only", "all-emails", "--no-survey", "--out", str(out)]
    arguments += ["--arm", "asql-skill", "--arm", "sql", "--arm", "sql", "--reps", "2"]
    assert main(arguments) == 0
    printed = capsys.readouterr().out
    assert "== asql-skill ==" in printed and "== sql ==" in printed
    assert printed.count("2/2 correct") == 2
    assert "all-emails #2" in printed
    assert "(1 sqlcheck calls" in printed and "(1 asql calls" in printed
    assert sorted(p.name for p in out.iterdir()) == [
        "asql-skill",
        "comparison.md",
        "sql",
    ]
    comparison = (out / "comparison.md").read_text()
    assert "- 1 paired scenarios are too few (fewer than 20)" in comparison
    report = json.loads((out / "sql" / "results.json").read_text())
    assert report["run"]["split"] == "tuning" and report["run"]["reps"] == 2
    assert (out / "sql" / "all-emails" / "rep-2" / "query.sql").exists()


def test_main_dry_run_of_one_arm_keeps_the_single_directory_layout(tmp_path, capsys):
    out = tmp_path / "out"
    assert (
        main(["--dry-run", "--arm", "sql", "--only", "all-emails", "--out", str(out)])
        == 0
    )
    assert "(1 sqlcheck calls" in capsys.readouterr().out
    assert (out / "results.json").exists() and (out / "summary.md").exists()
    assert (out / "all-emails" / "query.sql").exists()
    assert not (out / "comparison.md").exists()
    assert ARM_VARIABLE == "ASQL_EVAL_ARM"


# --- hardening: what lies in the agent's directory changes nothing -----------


def _shadows(workdir: Path) -> None:
    """Files named like the modules the wrappers import, each of which would
    say so if it were imported."""
    loud = "raise SystemExit('HIJACKED')\n"
    for name in ("shlex.py", "json.py", "duckdb.py", "yaml.py", "sqlglot.py"):
        (workdir / name).write_text(loud)
    for package in ("evals", "asql"):
        (workdir / package).mkdir()
        for name in ("__init__.py", "__main__.py", "shim.py", "sqlcheck.py", "cli.py"):
            (workdir / package / name).write_text(loud)


def _call(script: Path, arguments: list[str], workdir: Path, **env: str):
    return subprocess.run(
        [str(script), *arguments],
        capture_output=True,
        text=True,
        cwd=workdir,
        # A PYTHONPATH the agent's shell might carry must not reach the wrapper.
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(workdir), **env},
        check=False,
    )


def test_the_asql_wrapper_imports_nothing_from_the_agents_directory(tmp_path):
    script = shim.install(tmp_path / "bin", REPO_ROOT)
    assert " -P " in script.read_text()
    workdir = tmp_path / "project"
    workdir.mkdir()
    _shadows(workdir)
    (workdir / "query.asql").write_text("from orders select id")
    done = _call(script, ["compile", "query.asql"], workdir)
    assert (done.returncode, done.stdout) == (0, "SELECT id FROM orders\n"), done.stderr
    assert "HIJACKED" not in done.stdout + done.stderr


def test_the_sqlcheck_wrapper_imports_nothing_from_the_agents_directory(tmp_path):
    script = sqlcheck.install(tmp_path / "bin", REPO_ROOT)
    assert " -P " in script.read_text()
    workdir = tmp_path / "project"
    workdir.mkdir()
    _shadows(workdir)
    (workdir / "query.sql").write_text("SELECT id FROM orders")
    done = _call(script, ["query.sql"], workdir, **{sqlcheck.DATASET_VARIABLE: "shop"})
    assert (done.returncode, done.stdout) == (0, "ok\n"), done.stderr
    assert "HIJACKED" not in done.stdout + done.stderr


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        (["check", "query.asql", "--plugin", "mod:attr"], "asql --plugin is not"),
        (["check", "query.asql", "--plugin=defs.asql"], "asql --plugin is not"),
        (["check", "query.asql", "--plug", "mod:attr"], "asql --plugin is not"),
        (["compile", "query.asql", "--config", "c.yaml"], "asql --config is not"),
        (["compile", "query.asql", "--conf=c.yaml"], "asql --config is not"),
        (["check"], "asql check reads the query from a file here"),
        (["check", "-"], "asql check reads the query from a file here"),
        (["compile", "--schema", "schema.yml"], "asql compile reads the query"),
        (["compile", "--to", "postgres", "--json"], "asql compile reads the query"),
        (["compile", "--schema=schema.yml", "-"], "asql compile reads the query"),
    ],
)
def test_shim_refuses_plugins_config_files_and_standard_input(
    tmp_path, monkeypatch, capsys, arguments, said
):
    monkeypatch.chdir(tmp_path)
    Path("query.asql").write_text("from orders select id")
    Path("schema.yml").write_text(load_dataset("shop").schema_yaml())
    log = tmp_path.parent / f"{tmp_path.name}.jsonl"
    monkeypatch.setenv(shim.LOG_VARIABLE, str(log))
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("from orders"))
    assert shim.main(arguments) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith(said) and captured.out == ""
    (entry,) = shim.read_log(log)
    assert entry["refused"].startswith(said) and entry["argv"] == arguments


def test_shim_still_takes_a_file_with_every_other_option(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    Path("query.asql").write_text("from orders select id")
    Path("schema.yml").write_text(load_dataset("shop").schema_yaml())
    for arguments in (
        ["check", "query.asql"],
        ["check", "--schema", "schema.yml", "query.asql", "--json"],
        ["compile", "--to", "postgres", "--pretty", "query.asql"],
        ["compile", "--schema=schema.yml", "query.asql", "--no-config"],
        ["compile", "--help"],
        ["check", "-h"],
    ):
        assert shim.main(arguments) == 0, arguments
    capsys.readouterr()


def test_shim_reads_no_config_file_from_the_agents_directory(
    tmp_path, monkeypatch, capsys
):
    """An `asql.config.yaml` can name a plugin, which is Python to run."""
    from asql.cli import main as real_asql

    monkeypatch.chdir(tmp_path)
    Path("query.asql").write_text("from orders select id")
    Path("asql.config.yaml").write_text("plugins:\n  - planted_module:plugin\n")
    Path("planted_module.py").write_text("raise SystemExit('HIJACKED')\n")
    # The real command reads it, which is what the shim must not do.
    assert real_asql(["check", "query.asql"]) != 0
    assert "planted_module" in capsys.readouterr().err
    assert shim.main(["check", "query.asql"]) == 0
    assert capsys.readouterr().out == "ok\n"


def test_sqlcheck_gives_up_on_a_query_that_does_not_finish():
    endless = "SELECT COUNT(*) FROM range(100000000000) AS a, range(100000) AS b"
    with pytest.raises(sqlcheck.SqlRefused, match="did not finish in 0.2 seconds"):
        sqlcheck.check(endless, load_dataset("shop"), seconds=0.2)
    assert sqlcheck.SECONDS == 10
    sqlcheck.check("SELECT COUNT(*) FROM orders", load_dataset("shop"), seconds=5)


# --- the prompt says what is so ----------------------------------------------


@pytest.mark.parametrize("name", list(ARMS))
def test_the_prompt_describes_the_schema_file_as_it_is(name):
    scenario = BY_ID["current-plan-per-account"]
    prompt = build_prompt(scenario, ARMS[name])
    assert "(it has no types or notes)" not in prompt
    assert "with each column's type and a note where there is one" in prompt
    assert "without the types and notes" in prompt
    # The list in the prompt has types and notes; schema.yml has neither.
    listed = scenario.dataset.describe()
    assert "INTEGER" in listed and "--" in listed and listed in prompt
    schema = scenario.dataset.schema_yaml()
    assert "INTEGER" not in schema and "DATE" not in schema
    assert "--" not in schema
    assert not any(t.note in schema for t in scenario.dataset.tables if t.note)


@pytest.mark.parametrize("name", list(ARMS))
def test_the_prompt_says_a_date_is_not_text(name):
    """The grader keeps a date apart from text that looks like one
    (`test_grade_month_as_text_is_a_wrong_result`), so every arm is told."""
    prompt = build_prompt(BY_ID["monthly-paid-orders-spine"], ARMS[name])
    assert (
        "A date is returned as a date (or a timestamp at\nmidnight), not as text"
        in prompt
    )
    scenario = BY_ID["monthly-paid-orders-spine"]
    as_text = (
        "SELECT strftime(m, '%Y-%m-%d'), n FROM ("
        + scenario.reference_sql.rstrip().rstrip(";")
        + ") AS r(m, n)"
    )
    assert grade(scenario, scenario.reference_sql, language="sql").outcome == "correct"
    assert grade(scenario, as_text, language="sql").outcome == "wrong_result"
