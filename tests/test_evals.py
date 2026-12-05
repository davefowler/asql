"""The agent eval harness (`evals/`), tested without any model call."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("duckdb")

from evals import shim
from evals.agents import ClaudeAgent, CommandAgent, FakeAgent
from evals.dataset import DatasetError, load_dataset
from evals.grader import Result, compare, compile_asql, grade
from evals.report import summarize
from evals.run import REPO_ROOT, build_prompt, main, run
from evals.scenarios import (
    Compare,
    ScenarioError,
    load_scenarios,
    parse_scenario,
    select,
)

SCENARIOS = load_scenarios()
BY_ID = {scenario.id: scenario for scenario in SCENARIOS}


@pytest.fixture(scope="module")
def connection():
    db = load_dataset("shop").connect()
    yield db
    db.close()


# --- dataset ---------------------------------------------------------------


def test_dataset_builds_with_fixed_and_relative_dates(connection):
    assert connection.execute("SELECT COUNT(*) FROM orders").fetchone() == (12,)
    days = connection.execute(
        "SELECT DATE_DIFF('day', CAST(occurred_at AS DATE), CURRENT_DATE) "
        "FROM events WHERE id = 7"
    ).fetchone()
    assert days == (9,)


def test_dataset_schema_is_what_the_cli_reads(tmp_path):
    from asql.schema import Schema

    dataset = load_dataset("shop")
    path = tmp_path / "schema.yml"
    path.write_text(dataset.schema_yaml())
    schema = Schema.from_yaml(path)
    assert schema.has_table("order_items")
    assert schema.find_relationship("order_items", "orders") is not None


def test_dataset_description_has_types_but_no_rows():
    text = load_dataset("shop").describe()
    assert "shipping_cost DOUBLE" in text
    assert "order_items.order_id -> orders.id" in text
    assert "Acme" not in text


def test_unknown_dataset_names_the_ones_there_are():
    with pytest.raises(DatasetError, match="shop"):
        load_dataset("nope")


# --- scenarios -------------------------------------------------------------


def test_there_are_scenarios_for_the_whole_language():
    assert len(SCENARIOS) >= 20
    tags = {tag for scenario in SCENARIOS for tag in scenario.tags}
    assert {
        "filter",
        "relative-date",
        "group-by",
        "join-inference",
        "fanout",
        "spine",
        "window",
        "per-first",
        "pivot",
        "def",
        "try-cast",
        "set-operations",
        "diagnostic",
    } <= tags


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.id)
def test_scenario_solution_matches_its_reference(scenario, connection):
    """The reference compiles and runs, and the task can be done in ASQL."""
    result = grade(scenario, scenario.solution, connection)
    assert result.outcome == "correct", result.detail


@pytest.mark.parametrize(
    "scenario", [s for s in SCENARIOS if s.given], ids=lambda s: s.id
)
def test_given_query_raises_the_expected_diagnostic(scenario):
    with pytest.raises(Exception) as raised:  # noqa: PT011 - the code is checked
        compile_asql(scenario.given, scenario.dataset)
    diagnostic = getattr(raised.value, "diagnostic", None)
    assert diagnostic is not None, raised.value
    assert diagnostic.code in scenario.expect_diagnostics


def test_scenario_files_hold_no_local_paths_or_addresses():
    for path in (REPO_ROOT / "evals").rglob("*.yml"):
        text = path.read_text()
        assert "/Users/" not in text and "/home/" not in text, path
        for word in text.split():
            if "@" in word and "." in word and not word.startswith("@2"):
                assert word.strip("\"',[]").endswith((".example", ".test")), word


VALID = {
    "id": "a-scenario",
    "tags": ["filter"],
    "task": "List things.",
    "reference": {"sql": "SELECT 1"},
    "solution": "from orders",
}


def test_parse_scenario_defaults():
    scenario = parse_scenario(VALID)
    assert scenario.compare == Compare(ordered=False, columns="position")
    assert scenario.dataset.name == "shop"
    assert scenario.reference_sql == "SELECT 1"
    assert scenario.reference_asql is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "Not An Id"}, "lowercase words"),
        ({"tags": []}, "`tags`"),
        ({"task": " "}, "`task`"),
        ({"reference": {"sql": "SELECT 1", "asql": "from t"}}, "exactly one"),
        ({"reference": {"python": "1"}}, "exactly one"),
        ({"solution": None}, "`solution`"),
        ({"compare": {"ordered": "yes"}}, "compare.ordered"),
        ({"compare": {"columns": "any"}}, "compare.columns"),
        ({"compare": {"float_tolerance": -1}}, "negative"),
        ({"compare": {"sorted": True}}, "`compare` takes"),
        ({"expect_diagnostics": ["ERR-SYNTAX"]}, "`given`"),
        ({"expect_diagnostics": ["syntax"], "given": "from"}, "codes such as"),
        ({"dataset": "nope"}, "no dataset named"),
        ({"answer": "from t"}, "unknown key answer"),
    ],
)
def test_parse_scenario_rejects(change, message):
    with pytest.raises(ScenarioError, match=message):
        parse_scenario({**VALID, **change}, "file.yml")


def test_scenario_id_must_be_the_file_name(tmp_path):
    from evals.scenarios import load_scenario

    path = tmp_path / "other-name.yml"
    path.write_text(json.dumps(VALID))
    with pytest.raises(ScenarioError, match="name the file a-scenario.yml"):
        load_scenario(path)


def test_select_by_id_and_tag():
    assert [s.id for s in select(SCENARIOS, ids=["recent-logins"])] == ["recent-logins"]
    assert {s.id for s in select(SCENARIOS, tags=["pivot"])} == {
        "orders-by-status-pivot"
    }
    assert select(SCENARIOS) == SCENARIOS
    with pytest.raises(ScenarioError, match="no scenario named nope"):
        select(SCENARIOS, ids=["nope"])
    with pytest.raises(ScenarioError, match="no scenario has the tag"):
        select(SCENARIOS, tags=["nope"])


# --- grader: hand-written candidates ---------------------------------------


def test_grade_correct_whatever_the_names_and_row_order(connection):
    candidate = (
        "from orders where status = 'paid' and shipping_cost >= 8 "
        "select id as order_number, shipping_cost as cost order by -id"
    )
    assert grade(BY_ID["filter-paid-shipping"], candidate, connection).passed


def test_grade_sql_written_as_asql_counts_too(connection):
    candidate = (
        "select id, shipping_cost from orders "
        "where status = 'paid' and shipping_cost >= 8"
    )
    assert grade(BY_ID["filter-paid-shipping"], candidate, connection).passed


def test_grade_wrong_rows(connection):
    result = grade(
        BY_ID["filter-paid-shipping"],
        "from orders where shipping_cost >= 8 select id, shipping_cost",
        connection,
    )
    assert result.outcome == "wrong_result"
    assert result.detail == "expected 5 rows, got 6"


def test_grade_wrong_value_names_the_row(connection):
    result = grade(
        BY_ID["filter-paid-shipping"],
        "from orders where status = 'paid' and shipping_cost >= 8 "
        "select id, shipping_cost + 1",
        connection,
    )
    assert result.outcome == "wrong_result"
    assert result.detail.startswith("row 1 (rows sorted): expected (101.0, 10.0)")


def test_grade_extra_column_is_wrong(connection):
    result = grade(
        BY_ID["filter-paid-shipping"],
        "from orders where status = 'paid' and shipping_cost >= 8",
        connection,
    )
    assert result.outcome == "wrong_result"
    assert "expected 2 columns" in result.detail


def test_grade_the_fanout_trap_shows_in_the_rows(connection):
    """A join that repeats each order per line double counts its shipping."""
    scenario = BY_ID["fanout-shipping-and-units"]
    naive = (
        "select o.customer_id, sum(o.shipping_cost), sum(i.quantity) "
        "from orders o join order_items i on i.order_id = o.id "
        "where o.status = 'paid' group by o.customer_id"
    )
    # ASQL protects the aggregate even in a query written as SQL ...
    assert grade(scenario, naive, connection).passed
    # ... and with the protection off the rows are the double-counted ones.
    unprotected = grade(scenario, "SET fanout_protection = false; " + naive, connection)
    assert unprotected.outcome == "wrong_result"
    assert "expected (1.0, 30.0, 13.0), got (1.0, 60.0, 13.0)" in unprotected.detail


def test_grade_order_matters_only_when_the_scenario_says(connection):
    ordered = BY_ID["top-shipping-customers"]
    assert ordered.compare.ordered
    backwards = (
        "from (from orders where status = 'paid' "
        "group by customer_id (sum(shipping_cost) as shipping) "
        "order by -shipping limit 3) order by shipping"
    )
    result = grade(ordered, backwards, connection)
    assert result.outcome == "wrong_result"
    assert result.detail.startswith("row 1: expected (1.0, 30.0), got (2.0, 12.0)")


def test_grade_compile_error_with_code(connection):
    scenario = BY_ID["fix-running-total"]
    result = grade(scenario, scenario.given, connection)
    assert result.outcome == "compile_error"
    assert result.code == "ERR-WINDOW-NEEDS-ORDER"
    assert "Fix:" in result.detail


def test_grade_compile_error_without_code(connection):
    result = grade(BY_ID["filter-paid-shipping"], "from orders where (", connection)
    assert result.outcome == "compile_error"
    assert result.detail


def test_grade_execution_error(connection):
    result = grade(
        BY_ID["filter-paid-shipping"], "from orders select no_such_column", connection
    )
    assert result.outcome == "execution_error"
    assert "no_such_column" in result.detail


def test_grade_no_answer(connection):
    assert grade(BY_ID["filter-paid-shipping"], None, connection).outcome == "no_answer"
    assert (
        grade(BY_ID["filter-paid-shipping"], " \n", connection).outcome == "no_answer"
    )


def test_grade_reports_the_warnings_of_the_final_query(connection):
    candidate = (
        "from orders & order_items "
        "group by orders.customer_id (sum(orders.shipping_cost) as s, # as n)"
    )
    result = grade(BY_ID["fanout-shipping-and-units"], candidate, connection)
    assert "WARN-FANOUT-COUNT-STAR" in result.warnings


def test_grade_opens_its_own_database_when_given_none():
    scenario = BY_ID["all-emails"]
    assert grade(scenario, scenario.solution).passed


def _result(columns, *rows):
    return Result(tuple(columns), tuple(rows))


def test_compare_float_tolerance():
    expected = _result(["x"], (0.1 + 0.2,), (1.0,))
    assert compare(expected, _result(["x"], (1,), (0.3,)), Compare()) == ""
    assert compare(expected, _result(["x"], (1,), (0.31,)), Compare()) != ""
    loose = Compare(float_tolerance=0.05)
    assert compare(expected, _result(["x"], (1,), (0.31,)), loose) == ""


def test_compare_numbers_of_different_types_and_dates():
    import datetime
    import decimal

    expected = _result(["n", "d"], (3, datetime.date(2024, 1, 1)))
    actual = _result(
        ["n", "d"], (decimal.Decimal("3.0"), datetime.datetime(2024, 1, 1, 0, 0))
    )
    assert compare(expected, actual, Compare()) == ""


def test_compare_nulls_and_text_are_exact():
    expected = _result(["a"], (None,), ("x",))
    assert compare(expected, _result(["a"], ("x",), (None,)), Compare()) == ""
    assert compare(expected, _result(["a"], ("X",), (None,)), Compare()) != ""
    assert compare(expected, _result(["a"], ("x",), (0,)), Compare()) != ""
    assert compare(_result(["a"], (1,)), _result(["a"], ("1",)), Compare()) != ""


def test_compare_duplicate_rows_count():
    expected = _result(["a"], (1,), (1,), (2,))
    assert compare(expected, _result(["a"], (1,), (2,), (2,)), Compare()) != ""


def test_compare_columns_by_name():
    expected = _result(["region", "total"], ("north", 1.0))
    swapped = _result(["Total", "REGION"], (1.0, "north"))
    assert compare(expected, swapped, Compare()) != ""
    assert compare(expected, swapped, Compare(columns="name")) == ""
    renamed = _result(["area", "total"], ("north", 1.0))
    assert "expected the columns" in compare(expected, renamed, Compare(columns="name"))
    assert compare(expected, renamed, Compare()) == ""


# --- the logged asql command ------------------------------------------------


def test_shim_describes_a_coded_error():
    entry = shim.describe(
        ["check", "q.asql"],
        1,
        "",
        "error[ERR-WINDOW-NEEDS-ORDER]: x\n  Fix: y\n",
    )
    assert entry["command"] == "check"
    assert entry["codes"] == ["ERR-WINDOW-NEEDS-ORDER"]
    assert entry["uncoded_error"] is None


def test_shim_describes_a_warning_and_an_uncoded_error():
    warned = shim.describe(["compile", "q"], 0, "SELECT 1", "warning[WARN-X-Y]: w\n")
    assert warned["codes"] == ["WARN-X-Y"]
    assert warned["uncoded_error"] is None
    failed = shim.describe(["check", "q.asql"], 1, "", "\nInvalid thing. Line 1\n")
    assert failed["codes"] == []
    assert failed["uncoded_error"] == "Invalid thing. Line 1"


def test_shim_reads_codes_from_json_output():
    out = json.dumps(
        {
            "ok": False,
            "diagnostics": [{"code": "WARN-A-B"}],
            "diagnostic": {"code": "ERR-C-D"},
        }
    )
    entry = shim.describe(["check", "--json"], 1, out, "")
    assert entry["codes"] == ["WARN-A-B", "ERR-C-D"]
    plain = json.dumps({"ok": False, "diagnostics": [], "error": "bad"})
    assert shim.describe(["check", "--json"], 1, plain, "")["uncoded_error"] == "bad"


def test_shim_ignores_the_example_code_on_the_skill_page():
    page = "error[ERR-FANOUT-UNPROTECTED]: an example\n"
    assert shim.describe(["skill"], 0, page, "")["codes"] == []


def test_installed_shim_behaves_as_asql_and_logs(tmp_path):
    """The script on the agent's PATH: same output and status, one line logged."""
    script = shim.install(tmp_path / "bin", REPO_ROOT)
    log = tmp_path / "log.jsonl"
    query = tmp_path / "q.asql"
    query.write_text("from orders select id, running_sum(shipping_cost) as s")
    done = subprocess.run(
        [str(script), "check", str(query)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", shim.LOG_VARIABLE: str(log)},
        check=False,
    )
    assert done.returncode == 1
    assert done.stderr.startswith("error[ERR-WINDOW-NEEDS-ORDER]")
    (entry,) = shim.read_log(log)
    assert entry["argv"] == ["check", str(query)]
    assert entry["exit"] == 1
    assert entry["codes"] == ["ERR-WINDOW-NEEDS-ORDER"]


def test_shim_usage_error_keeps_status_2(tmp_path, monkeypatch, capsys):
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv(shim.LOG_VARIABLE, str(log))
    assert shim.main(["compile", "--no-such-option"]) == 2
    assert "no-such-option" in capsys.readouterr().err
    assert shim.read_log(log)[0]["exit"] == 2


def test_shim_log_that_cannot_be_written_changes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(shim.LOG_VARIABLE, str(tmp_path / "no-such-dir" / "log.jsonl"))
    assert shim.main(["skill", "--list"]) == 0
    captured = capsys.readouterr()
    assert "diagnostics" in captured.out
    assert captured.err == ""


def test_shim_without_a_log_file_just_runs(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv(shim.LOG_VARIABLE, raising=False)
    assert shim.main(["skill", "--list"]) == 0
    assert "diagnostics" in capsys.readouterr().out
    assert shim.read_log(tmp_path / "absent.jsonl") == []


# --- the prompt and the agents ---------------------------------------------


def test_prompt_has_the_task_the_tables_and_nothing_personal():
    scenario = BY_ID["fix-running-total"]
    prompt = build_prompt(scenario)
    assert scenario.task in prompt
    assert "orders.customer_id -> customers.id" in prompt
    assert "given.asql" in prompt
    assert ".claude/skills/asql/SKILL.md" in prompt
    assert scenario.solution not in prompt
    assert str(Path.home()) not in prompt
    assert "given.asql" not in build_prompt(BY_ID["all-emails"])


def test_claude_agent_command_is_restricted():
    agent = ClaudeAgent(model="some-model")
    command = agent._command("PROMPT")
    assert command[:3] == ["claude", "-p", "PROMPT"]
    assert "--restricted" in command and "--strict-mcp-config" in command
    allowed = command[command.index("--allowedTools") + 1 :]
    allowed = allowed[: allowed.index("--output-format")]
    assert "Bash(asql:*)" in allowed
    assert "Bash" not in allowed
    assert not {"WebFetch", "WebSearch", "Agent", "Task"} & set(allowed)
    assert command[-2:] == ["--model", "some-model"]
    survey = agent._command("QUESTIONS", resume="abc")
    assert survey[survey.index("--resume") + 1] == "abc"
    assert survey[survey.index("--tools") + 1] == ""


def test_claude_agent_reads_session_and_usage_from_the_result_event():
    from evals.agents import _last_result, _model, _usage

    output = "\n".join(
        [
            json.dumps({"type": "system", "session_id": "s1", "model": "m-1"}),
            "not json",
            json.dumps(
                {
                    "type": "result",
                    "session_id": "s1",
                    "num_turns": 4,
                    "total_cost_usd": 0.02,
                    "usage": {"input_tokens": 10, "output_tokens": 20},
                }
            ),
        ]
    )
    result = _last_result(output)
    assert result is not None and result["session_id"] == "s1"
    assert _usage(result) == {
        "input_tokens": 10,
        "output_tokens": 20,
        "cost_usd": 0.02,
        "turns": 4,
    }
    assert _model(output) == "m-1"
    assert _last_result("plain text") is None
    assert _model("plain text") is None


# --- the runner, end to end with canned answers ----------------------------

RUN_IDS = ["filter-paid-shipping", "fix-running-total", "all-emails", "recent-logins"]


@pytest.fixture(scope="module")
def canned_run(tmp_path_factory):
    """One run with a fake agent: a right answer, three kinds of wrong one."""
    answers = tmp_path_factory.mktemp("answers")
    # fix-running-total: no file, so the scenario's own solution (correct).
    (answers / "filter-paid-shipping.asql").write_text(
        "from orders where shipping_cost >= 8 select id, shipping_cost\n"
    )
    (answers / "all-emails.asql").write_text("from customers select email,\n")
    (answers / "recent-logins.asql").write_text("")
    out = tmp_path_factory.mktemp("results") / "run-1"
    report = run(
        select(SCENARIOS, ids=RUN_IDS),
        FakeAgent(answers),
        out,
        jobs=4,
        keep_workdirs=True,
    )
    return out, report


def test_run_grades_each_scenario(canned_run):
    _, report = canned_run
    outcomes = {r["id"]: r["outcome"] for r in report["results"]}
    assert outcomes == {
        "filter-paid-shipping": "wrong_result",
        "fix-running-total": "correct",
        "all-emails": "compile_error",
        "recent-logins": "no_answer",
    }
    assert report["run"]["agent"] == "fake"
    assert report["run"]["scenarios"] == 4


def test_run_records_asql_calls_and_diagnostics(canned_run):
    _, report = canned_run
    by_id = {r["id"]: r for r in report["results"]}
    fixed = by_id["fix-running-total"]
    # The fake agent checks the given query, then its answer.
    assert fixed["asql_invocations"] == 2
    assert fixed["asql_commands"][0] == "asql check given.asql --schema schema.yml"
    assert fixed["diagnostics_hit"] == ["ERR-WINDOW-NEEDS-ORDER"]
    assert fixed["expected_diagnostics_met"] == ["ERR-WINDOW-NEEDS-ORDER"]
    assert fixed["wall_seconds"] >= 0
    broken = by_id["all-emails"]
    assert broken["code"] == "ERR-TRAILING-COMMA"
    assert broken["diagnostics_hit"] == ["ERR-TRAILING-COMMA"]
    assert by_id["recent-logins"]["asql_invocations"] == 0
    assert by_id["recent-logins"]["final_query"] is None


def test_run_writes_results_transcripts_and_survey(canned_run):
    out, report = canned_run
    assert json.loads((out / "results.json").read_text()) == report
    for result in report["results"]:
        transcript = out / result["transcript"]
        assert transcript.read_text().endswith("done\n")
        assert not Path(result["transcript"]).is_absolute()
        assert result["survey"] == FakeAgent.SURVEY
        assert (out / result["id"] / "survey.txt").exists()
    assert (out / "fix-running-total" / "query.asql").read_text().startswith("from")
    # Nothing from this machine is written into the record.
    assert str(Path.home()) not in (out / "results.json").read_text()


def test_agent_starts_with_only_the_skill_stub_the_schema_and_the_given(canned_run):
    out, _ = canned_run
    workdir = out / "fix-running-total" / "workdir"
    files = sorted(
        str(p.relative_to(workdir)) for p in workdir.rglob("*") if p.is_file()
    )
    assert files == [
        ".claude/skills/asql/SKILL.md",
        "given.asql",
        "query.asql",  # the agent's own
        "schema.yml",
    ]
    assert "asql skill" in (workdir / ".claude/skills/asql/SKILL.md").read_text()


def test_summary_reports_rates_diagnostics_failures_and_survey(canned_run):
    out, report = canned_run
    summary = (out / "summary.md").read_text()
    assert summary == summarize(report)
    assert "**Correct: 1/4 (25%)**" in summary
    assert "| compile_error | 1 |" in summary
    assert "| set-operations | 0/1 (0%) |" in summary
    assert "| window | 1/1 (100%) |" in summary
    assert "| ERR-WINDOW-NEEDS-ORDER | 1 | fix-running-total |" in summary
    assert "### all-emails: compile_error `ERR-TRAILING-COMMA`" in summary
    assert "from customers select email," in summary
    assert "### recent-logins: no_answer" in summary
    assert (
        "| fix-running-total | ERR-WINDOW-NEEDS-ORDER | ERR-WINDOW-NEEDS-ORDER |"
        in (summary)
    )
    assert "> 1. nothing (canned answer)" in summary
    assert "What did you have to guess?" in summary


def test_run_refuses_to_overwrite_a_run(canned_run):
    out, _ = canned_run
    with pytest.raises(FileExistsError):
        run([], FakeAgent(), out)


def test_command_agent_runs_any_command(tmp_path):
    """The pluggable agent: here a script that copies the answer from the prompt."""
    script = tmp_path / "agent.py"
    script.write_text(
        "import os, sys, pathlib\n"
        "prompt = pathlib.Path(sys.argv[1]).read_text()\n"
        "if os.environ['ASQL_EVAL_PHASE'] == 'survey':\n"
        "    print('1. nothing'); raise SystemExit\n"
        "assert 'Customers whose email' in prompt\n"
        "pathlib.Path('query.asql').write_text(\n"
        "    \"from customers where email ends with '.test' \"\n"
        "    \"or name contains 'Corp' select name, email\")\n"
        "print('wrote it')\n"
    )
    agent = CommandAgent(f"{sys.executable} {script} {{prompt_file}}")
    out = tmp_path / "run"
    report = run(select(SCENARIOS, ids=["text-match"]), agent, out)
    (result,) = report["results"]
    assert result["outcome"] == "correct"
    assert result["survey"] == "1. nothing"
    assert (out / result["transcript"]).read_text() == "wrote it\n"
    assert report["run"]["agent"] == sys.executable


def test_command_agent_failure_is_recorded_not_raised(tmp_path):
    agent = CommandAgent("no-such-agent-command {prompt_file}")
    report = run(select(SCENARIOS, ids=["text-match"]), agent, tmp_path / "run")
    (result,) = report["results"]
    assert result["outcome"] == "no_answer"
    assert "could not start" in result["agent_error"]


def test_main_list_and_bad_arguments(capsys):
    assert main(["--list", "--tag", "pivot"]) == 0
    assert capsys.readouterr().out.split()[0] == "orders-by-status-pivot"
    assert main(["--only", "nope", "--list"]) == 2
    assert "no scenario named nope" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["--answers", "x"])


def test_main_dry_run_with_a_relative_out_directory(tmp_path, capsys, monkeypatch):
    """The agent's `asql` runs elsewhere; its log must still land in the results."""
    monkeypatch.chdir(tmp_path)
    assert main(["--dry-run", "--only", "all-emails", "--out", "out"]) == 0
    printed = capsys.readouterr().out
    assert "correct" in printed and "1/1 correct" in printed
    assert "(1 asql calls" in printed
    assert "summary: out/summary.md" in printed
    assert (tmp_path / "out" / "all-emails" / "asql-log.jsonl").exists()


def test_evals_are_not_in_the_wheel():
    import tomllib

    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    assert config["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["asql"]
