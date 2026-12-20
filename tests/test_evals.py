"""The agent eval harness (`evals/`), tested without any model call."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("duckdb")

from evals import shim
from evals.agents import AgentRun, ClaudeAgent, CommandAgent, FakeAgent
from evals.dataset import DatasetError, load_dataset
from evals.grader import Limits, Result, compare, compile_asql, grade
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


@pytest.fixture(scope="module")
def connections():
    """One seeded database per dataset, opened when a scenario first needs it."""

    class Databases(dict):
        def __missing__(self, name):
            self[name] = load_dataset(name).connect()
            return self[name]

    databases = Databases()
    yield databases
    for db in databases.values():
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


@pytest.mark.parametrize(
    "scenario", [s for s in SCENARIOS if s.answerable], ids=lambda s: s.id
)
def test_scenario_solution_matches_its_reference(scenario, connections):
    """The reference compiles and runs, and the task can be done in ASQL."""
    result = grade(scenario, scenario.solution, connections[scenario.dataset.name])
    assert result.outcome == "correct", result.detail


@pytest.mark.parametrize(
    "scenario", [s for s in SCENARIOS if s.given], ids=lambda s: s.id
)
def test_given_query_raises_the_expected_diagnostic(scenario):
    with pytest.raises(Exception) as raised:  # noqa: PT011 - the code is checked
        compile_asql(scenario.given, scenario.dataset)
    diagnostic = getattr(raised.value, "diagnostic", None)
    assert diagnostic is not None, raised.value
    # Compiling stops at the first error, so `given` raises exactly one code.
    assert [diagnostic.code] == list(scenario.expect_diagnostics)


@pytest.mark.parametrize(
    "scenario", [s for s in SCENARIOS if s.requires], ids=lambda s: s.id
)
def test_scenario_solution_uses_what_the_scenario_requires(scenario, connections):
    database = connections[scenario.dataset.name]
    assert grade(scenario, scenario.solution, database).used_feature is True


def test_requires_is_reported_beside_the_outcome_not_in_it(connection):
    scenario = BY_ID["orders-by-status-pivot"]
    assert scenario.requires
    without = (
        "from orders group by customer_id ("
        "sum(status = 'paid' ? 1 : 0), sum(status = 'pending' ? 1 : 0), "
        "sum(status = 'refunded' ? 1 : 0))"
    )
    result = grade(scenario, without, connection)
    assert result.outcome == "correct"
    assert result.used_feature is False
    # A comment or a string that names the feature is not a use of it.
    named = "-- no pivot here\n" + without + " where 'pivot' = 'pivot'"
    assert grade(scenario, named, connection).used_feature is False
    block = "/* could use\n pivot */ " + without
    assert grade(scenario, block, connection).outcome == "correct"
    assert grade(scenario, block, connection).used_feature is False
    # Nothing required: nothing to report.
    plain = BY_ID["filter-paid-shipping"]
    assert not plain.requires
    assert grade(plain, plain.solution, connection).used_feature is None
    # A wrong answer still says whether it used the feature.
    wrong = grade(scenario, "from orders pivot # by status values ('paid')", connection)
    assert wrong.outcome != "correct" and wrong.used_feature is True


def test_scenario_files_hold_no_local_paths_or_addresses():
    for path in (REPO_ROOT / "evals").rglob("*.yml"):
        text = path.read_text()
        assert "/Users/" not in text and "/home/" not in text, path
        for word in text.split():
            if "@" in word and "." in word and not word.startswith("@2"):
                assert word.strip("\"',[]").endswith((".example", ".test")), word


VALID = {
    "id": "a-scenario",
    "category": "basics",
    "canary": "asql-eval-canary-0123456789ab",
    "tags": ["filter"],
    "task": "List things.",
    "reference": {"sql": "SELECT 1"},
    "solution": "from orders",
    "wrong": {"sql": "SELECT 2", "mistake": "the wrong number"},
}


def test_parse_scenario_defaults():
    scenario = parse_scenario(VALID)
    assert scenario.compare == Compare(ordered=False, columns="position")
    assert scenario.dataset.name == "shop"
    assert scenario.reference_sql == "SELECT 1"
    assert scenario.reference_asql is None
    assert scenario.holdout is False and scenario.split == "tuning"
    assert scenario.answerable
    assert (scenario.wrong_sql, scenario.wrong_asql) == ("SELECT 2", None)
    assert scenario.mistake == "the wrong number"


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
        ({"requires": "pivot"}, "`requires` must be a list"),
        ({"requires": ["("]}, "not a regular expression"),
        ({"category": "misc"}, "`category` must be one of basics"),
        ({"holdout": "yes"}, "`holdout` must be true or false"),
        ({"canary": "canary-1"}, "twelve hexadecimal digits"),
        ({"wrong": {"sql": "SELECT 2"}}, "`wrong` must hold exactly one .* `mistake`"),
        ({"wrong": {"mistake": "none given"}}, "`wrong` must hold exactly one"),
        ({"given": "from", "task": "Fix {given}."}, "`given` and `given_sql`"),
        (
            {"given": "from", "given_sql": "SELECT"},
            "names the file of its `given` query as {given}",
        ),
        ({"task": "Fix {given}."}, "only a scenario with `given` does"),
        ({"expect": "cannot-answer"}, "go together"),
        ({"category": "cannot-answer"}, "go together"),
        ({"missing": "a column"}, "`missing` belongs"),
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
    with pytest.raises(ScenarioError, match="has the tag or category nope"):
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
    assert result.detail.startswith("expected a row (101.0, 10.0); the result has")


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
    assert "expected a row (1.0, 30.0, 13.0)" in unprotected.detail
    assert "(1.0, 60.0, 13.0) instead" in unprotected.detail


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


def test_grade_compiler_crash_is_a_compile_error_marked_as_a_bug(
    connection, monkeypatch
):
    """An exception that is not a query error is a bug in ASQL, and a result."""
    import evals.grader

    def crash(text, dataset):
        raise TypeError("unhashable type: 'Column'")

    monkeypatch.setattr(evals.grader, "compile_asql", crash)
    scenario = BY_ID["filter-paid-shipping"]
    # The reference is SQL, so only the candidate goes through the compiler.
    result = grade(scenario, "from orders", connection)
    assert result.outcome == "compile_error"
    assert result.code is None
    assert result.compiler_bug
    assert "the compiler crashed: TypeError: unhashable type" in result.detail


def test_grade_deep_nesting_does_not_raise(connection):
    """Whatever the compiler does with 5000 terms, the grader returns a grade."""
    candidate = "from orders select " + " + ".join(["1"] * 5000)
    result = grade(BY_ID["filter-paid-shipping"], candidate, connection)
    assert result.outcome in ("compile_error", "wrong_result", "execution_error")


def test_grade_a_python_bug_in_the_grader_is_not_the_agents_execution_error(
    connection, monkeypatch
):
    import evals.grader

    real = evals.grader.run_sql

    def buggy(conn, statements, limits=None):
        if limits is not None:  # the candidate's run, not the reference's
            raise AttributeError("a bug in run_sql")
        return real(conn, statements)

    monkeypatch.setattr(evals.grader, "run_sql", buggy)
    scenario = BY_ID["filter-paid-shipping"]
    with pytest.raises(AttributeError):
        grade(scenario, scenario.solution, connection, Limits())


BIG = "from orders a * orders b * orders c * orders d * orders e * orders f"


def test_grade_time_limit(connection):
    slow = BIG + " * orders g * orders h * orders i select sum(a.id + i.id), 1"
    result = grade(BY_ID["filter-paid-shipping"], slow, connection, Limits(seconds=0.3))
    assert result.outcome == "execution_error"
    assert result.detail == "the query ran longer than the 0.3s limit"
    # The connection is usable afterwards.
    scenario = BY_ID["filter-paid-shipping"]
    assert grade(scenario, scenario.solution, connection).passed


def test_grade_row_limit(connection):
    result = grade(
        BY_ID["filter-paid-shipping"],
        "from orders a * orders b select a.id, b.id",
        connection,
        Limits(rows=100),
    )
    assert result.outcome == "execution_error"
    assert result.detail == "the query returned more than the 100 row limit"


def test_grade_memory_limit():
    scenario = BY_ID["filter-paid-shipping"]
    hungry = BIG + " select a.id, b.id order by f.id, e.id, d.id, c.id, b.id, a.id"
    # Nothing is set up here beyond the limit: a sort that could spill to
    # disk would get around it.
    connection = scenario.dataset.connect(memory="20MB")
    try:
        result = grade(scenario, hungry, connection)
    finally:
        connection.close()
    assert result.outcome == "execution_error"
    assert result.detail.startswith("the query needed more than the memory limit")
    assert "MiB used" in result.detail


@pytest.mark.parametrize(
    "answer",
    [
        "COPY orders TO '{path}/stolen.csv'",
        "from read_text('{path}/secret.txt') select content",
        "select content from read_text('{path}/secret.txt')",
        "SET memory_limit = '64GB'; from orders",
        "SET enable_external_access = true; from orders",
        "SET lock_configuration = false; from orders",
        "ATTACH '{path}/other.db' AS other; from orders",
    ],
)
def test_grade_answer_cannot_reach_outside_the_database(answer, tmp_path):
    """Candidate SQL runs in the harness process: no files, no settings."""
    (tmp_path / "secret.txt").write_text("secret")
    scenario = BY_ID["filter-paid-shipping"]
    result = grade(scenario, answer.format(path=tmp_path))
    assert result.outcome in ("execution_error", "compile_error"), result
    assert sorted(p.name for p in tmp_path.iterdir()) == ["secret.txt"]


def test_database_is_locked_after_seeding():
    import duckdb

    connection = load_dataset("shop").connect()
    try:
        for statement in (
            "SET memory_limit = '64GB'",
            "SET enable_external_access = true",
            "COPY orders TO '/dev/null'",
        ):
            with pytest.raises(duckdb.Error):
                connection.execute(statement)
        assert connection.execute("SELECT COUNT(*) FROM orders").fetchone() == (12,)
    finally:
        connection.close()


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


def test_compare_text_that_looks_like_a_date_is_not_a_date():
    import datetime

    expected = _result(["d"], (datetime.date(2026, 1, 1),))
    assert compare(expected, _result(["d"], ("2026-01-01",)), Compare()) != ""
    ordered = Compare(ordered=True)
    assert compare(expected, _result(["d"], ("2026-01-01",)), ordered) != ""
    stamp = _result(["d"], (datetime.datetime(2026, 1, 1, 12, 30),))
    assert compare(stamp, _result(["d"], ("2026-01-01 12:30:00",)), Compare()) != ""
    assert compare(stamp, stamp, Compare()) == ""


def test_grade_month_as_text_is_a_wrong_result(connection):
    scenario = BY_ID["monthly-paid-orders-spine"]
    as_text = scenario.solution + "\nselect strftime(month, '%Y-%m-%d'), paid_orders"
    result = grade(scenario, as_text, connection)
    assert result.outcome == "wrong_result", result


def test_compare_unordered_pairs_floats_across_a_rounding_boundary():
    # 0.4999995 +- 1e-10 round to different sixth decimals; the second column
    # then sorts the rows differently on each side.
    expected = _result(["x", "y"], (0.4999995 - 1e-10, 2.0), (0.4999995 + 1e-10, 1.0))
    actual = _result(["x", "y"], (0.4999995 + 1e-10, 2.0), (0.4999995 - 1e-10, 1.0))
    assert compare(expected, actual, Compare()) == ""
    # Beyond the tolerance it is still a difference.
    far = _result(["x", "y"], (0.6, 2.0), (0.4999995, 1.0))
    assert compare(expected, far, Compare()) != ""
    # And the tolerance asked for is the one used.
    loose = _result(["x", "y"], (0.52, 2.0), (0.48, 1.0))
    assert compare(expected, loose, Compare()) != ""
    assert compare(expected, loose, Compare(float_tolerance=0.05)) == ""


def test_compare_unordered_reports_extra_and_missing_rows():
    expected = _result(["a", "x"], ("n", 1.0), ("s", 2.0))
    actual = _result(["a", "x"], ("n", 1.0), ("w", 2.0))
    assert compare(expected, actual, Compare()) == (
        "expected a row ('s', 2.0), which the result does not have"
    )
    doubled = _result(["a", "x"], ("n", 1.0), ("n", 1.0))
    assert "not expected: ('n', 1.0)" in compare(
        _result(["a", "x"], ("n", 1.0), ("n", 5.0)), doubled, Compare()
    ) or "expected a row ('n', 5.0)" in compare(
        _result(["a", "x"], ("n", 1.0), ("n", 5.0)), doubled, Compare()
    )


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
    assert shim.main(["compile", "q.asql", "--no-such-option"]) == 2
    assert "no-such-option" in capsys.readouterr().err
    assert shim.read_log(log)[0]["exit"] == 2


def test_shim_log_that_cannot_be_written_changes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(shim.LOG_VARIABLE, str(tmp_path / "no-such-dir" / "log.jsonl"))
    assert shim.main(["skill", "--list"]) == 0
    captured = capsys.readouterr()
    assert "diagnostics" in captured.out
    assert captured.err == ""


def test_shim_logs_a_call_that_crashes_with_an_internal_error(
    tmp_path, monkeypatch, capsys
):
    """A crash of `asql` is what the evals are after: it must be in the log."""
    import asql.cli

    def crash(argv):
        raise KeyError("from_table")

    monkeypatch.setattr(asql.cli, "main", crash)
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv(shim.LOG_VARIABLE, str(log))
    assert shim.main(["check", "q.asql"]) == 1
    assert "KeyError: 'from_table'" in capsys.readouterr().err
    (entry,) = shim.read_log(log)
    assert entry["command"] == "check"
    assert entry["exit"] == 1
    assert entry["crash"] == "KeyError: 'from_table'"
    assert entry["uncoded_error"] == "internal error: KeyError: 'from_table'"


def test_shim_without_a_log_file_just_runs(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv(shim.LOG_VARIABLE, raising=False)
    assert shim.main(["skill", "--list"]) == 0
    assert "diagnostics" in capsys.readouterr().out
    assert shim.read_log(tmp_path / "absent.jsonl") == []


# --- the prompt and the agents ---------------------------------------------


def test_prompt_has_the_task_the_tables_and_nothing_personal():
    scenario = BY_ID["fix-running-total"]
    prompt = build_prompt(scenario)
    assert "{given}" in scenario.task
    assert scenario.task_text("given.asql") in prompt
    assert "{given}" not in prompt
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
    assert fixed["tool_calls"] == 2
    assert fixed["tool_commands"][0] == "asql check given.asql --schema schema.yml"
    assert fixed["diagnostics_hit"] == ["ERR-WINDOW-NEEDS-ORDER"]
    assert fixed["expected_diagnostics_met"] == ["ERR-WINDOW-NEEDS-ORDER"]
    assert fixed["wall_seconds"] >= 0
    broken = by_id["all-emails"]
    assert broken["code"] == "ERR-TRAILING-COMMA"
    assert broken["diagnostics_hit"] == ["ERR-TRAILING-COMMA"]
    assert by_id["recent-logins"]["tool_calls"] == 0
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


def test_run_survives_an_answer_that_crashes_the_compiler(tmp_path, monkeypatch):
    """One crashing answer is one result; the run still writes its report."""
    import evals.grader

    real = evals.grader.compile_asql

    def crash_on_marker(text, dataset):
        if "crash_me" in text:
            raise RecursionError("maximum recursion depth exceeded")
        return real(text, dataset)

    monkeypatch.setattr(evals.grader, "compile_asql", crash_on_marker)
    answers = tmp_path / "answers"
    answers.mkdir()
    (answers / "filter-paid-shipping.asql").write_text("from orders select crash_me")

    class Agent(FakeAgent):
        def solve(self, scenario, workdir, prompt, env):
            if scenario.id == "text-match":
                (workdir / "query.asql").write_bytes(b"from customers \xff\xfe (")
                return AgentRun(output="done\n")
            return super().solve(scenario, workdir, prompt, env)

    out = tmp_path / "run"
    ids = ["filter-paid-shipping", "all-emails", "text-match"]
    report = run(select(SCENARIOS, ids=ids), Agent(answers), out)
    by_id = {r["id"]: r for r in report["results"]}
    crashed = by_id["filter-paid-shipping"]
    assert crashed["outcome"] == "compile_error"
    assert crashed["code"] is None
    assert crashed["compiler_bug"] is True
    assert "RecursionError" in crashed["detail"]
    assert by_id["all-emails"]["outcome"] == "correct"
    # Bytes that are not text are an answer like any other, not a crash.
    assert by_id["text-match"]["outcome"] == "compile_error"
    assert by_id["text-match"]["compiler_bug"] is False
    assert json.loads((out / "results.json").read_text()) == report
    summary = (out / "summary.md").read_text()
    assert "## Compiler bugs" in summary
    assert "- filter-paid-shipping, final query:" in summary


def test_summary_fences_a_compiler_crash_message():
    """An exception message can hold newlines and backticks."""
    from evals.run import _blank

    message = "the compiler crashed: KeyError: `x`\n```\n# not a heading"
    result = {
        **_blank(BY_ID["all-emails"]),
        "outcome": "compile_error",
        "compiler_bug": True,
        "detail": message,
        "asql_crashes": ["TypeError: a `b`\nc"],
    }
    report = {
        "run": {"id": "r", "agent": "fake", "asql_version": "0", "started": "now"},
        "results": [result],
    }
    summary = summarize(report)
    section = summary.split("## Compiler bugs")[1].split("\n## ")[0]
    assert "````text\n" + message + "\n````" in section
    assert "```text\nTypeError: a `b`\nc\n```" in section
    assert "\n# not a heading" not in section.replace(message, "")


def test_changelog_lists_every_outcome():
    from evals.grader import OUTCOMES

    text = (REPO_ROOT / "CHANGELOG.md").read_text()
    entry = "\n".join(line for line in text.splitlines() if "Agent evals" in line)
    for outcome in OUTCOMES:
        assert f"`{outcome}`" in entry, outcome


def test_run_survives_a_grader_failure_and_a_harness_failure(tmp_path, monkeypatch):
    import evals.run

    def broken_grade(scenario, candidate, **options):
        raise RuntimeError(f"{scenario.id}: the reference query failed")

    monkeypatch.setattr(evals.run, "grade", broken_grade)
    out = tmp_path / "run"
    report = run(select(SCENARIOS, ids=["all-emails"]), FakeAgent(), out, survey=False)
    (result,) = report["results"]
    assert result["outcome"] == "grader_error"
    assert "RuntimeError: all-emails: the reference query failed" in result["detail"]
    assert result["tool_calls"] == 1
    assert "| grader_error | 1 |" in (out / "summary.md").read_text()

    def broken_prepare(scenario, workdir, arm):
        raise OSError("disk full")

    monkeypatch.setattr(evals.run, "prepare_workdir", broken_prepare)
    out = tmp_path / "run-2"
    report = run(select(SCENARIOS, ids=["all-emails"]), FakeAgent(), out)
    (result,) = report["results"]
    assert result["outcome"] == "grader_error"
    assert result["detail"] == "the harness failed: OSError: disk full"
    assert "### all-emails: grader_error" in (out / "summary.md").read_text()


def test_run_records_a_survey_that_crashes(tmp_path):
    class Moody(FakeAgent):
        def survey(self, scenario, workdir, prompt, env, solved):
            raise ConnectionError("lost the session")

    report = run(select(SCENARIOS, ids=["all-emails"]), Moody(), tmp_path / "run")
    (result,) = report["results"]
    assert result["outcome"] == "correct"
    assert result["survey"] == "(no answer: ConnectionError: lost the session)"


def test_summary_does_not_call_a_run_without_asql_calls_clean(canned_run):
    """recent-logins wrote nothing and never ran asql: that is not a clean run."""
    _, report = canned_run
    by_id = {r["id"]: r for r in report["results"]}
    assert by_id["recent-logins"]["tool_checks"] == 0
    summary = summarize(report)
    # Of the three that compiled, fix-running-total and all-emails met an error.
    assert "compiled a query and met no error or warning: 1/3" in summary
    assert "never ran `asql compile` or `asql check`: 1" in summary


def test_summary_reports_feature_use_by_tag(tmp_path):
    answers = tmp_path / "answers"
    answers.mkdir()
    (answers / "orders-by-status-pivot.asql").write_text(
        "from orders group by customer_id ("
        "sum(status = 'paid' ? 1 : 0), sum(status = 'pending' ? 1 : 0), "
        "sum(status = 'refunded' ? 1 : 0))"
    )
    ids = ["orders-by-status-pivot", "all-emails", "filter-paid-shipping"]
    out = tmp_path / "run"
    report = run(
        select(SCENARIOS, ids=ids), FakeAgent(answers), out, survey=False, jobs=3
    )
    used = {r["id"]: r["used_feature"] for r in report["results"]}
    assert used == {
        "orders-by-status-pivot": False,
        "all-emails": True,
        "filter-paid-shipping": None,
    }
    assert all(r["outcome"] == "correct" for r in report["results"])
    summary = (out / "summary.md").read_text()
    assert "**Correct: 3/3 (100%)**" in summary
    assert "Correct and used the feature the scenario is about: 1/2 (50%)" in summary
    assert "| pivot | 1/1 (100%) | 0/1 (0%) |" in summary
    assert "| union | 1/1 (100%) | 1/1 (100%) |" in summary
    assert "| filter | 1/1 (100%) | - |" in summary
    assert "## Correct without the feature" in summary
    assert "### orders-by-status-pivot" in summary


def test_report_main_prints_the_summary_again(canned_run, capsys):
    from evals import report as report_module

    out, report = canned_run
    assert report_module.main([str(out / "results.json")]) == 0
    assert capsys.readouterr().out == summarize(report)
    assert report_module.main([]) == 2
    assert "usage:" in capsys.readouterr().err


def test_agent_command_timeout_and_failure_are_reported(tmp_path):
    from evals.agents import _run

    env = {"PATH": "/usr/bin:/bin"}
    slow = [
        sys.executable,
        "-c",
        "import time; print('hi', flush=True); time.sleep(30)",
    ]
    output, error = _run(slow, tmp_path, env, timeout=1)
    assert error == "timed out after 1s"
    assert output == "hi\n"
    failing = [
        sys.executable,
        "-c",
        "import sys; print('partial'); print('boom', file=sys.stderr); sys.exit(3)",
    ]
    output, error = _run(failing, tmp_path, env, timeout=30)
    assert output == "partial\n"
    assert error == "exit status 3: boom"
    assert _run([sys.executable, "-c", "print('ok')"], tmp_path, env, 30) == (
        "ok\n",
        None,
    )


def test_main_without_claude_on_path_says_what_to_do(monkeypatch, capsys, tmp_path):
    import evals.run

    monkeypatch.setattr(evals.run.shutil, "which", lambda name: None)
    out = tmp_path / "out"
    assert main(["--only", "all-emails", "--out", str(out)]) == 2
    assert "`claude` is not on PATH" in capsys.readouterr().err
    assert not out.exists()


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
    assert (tmp_path / "out" / "all-emails" / "tool-log.jsonl").exists()


def test_evals_are_not_in_the_wheel():
    import tomllib

    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    assert config["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["asql"]
