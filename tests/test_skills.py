"""The generated skill: current, in budget, and true.

`just skills` rewrites the committed pages under `asql/skills/asql/`.
"""

from __future__ import annotations

import re

import pytest

import asql
from asql import skills
from asql.cli import main
from asql.core import Plugin
from asql.stdlib import REGISTRY

_FENCE = re.compile(r"```asql\n(.*?)```", re.DOTALL)


def _plugin() -> Plugin:
    acme = Plugin("acme")
    acme.macro(
        "net(amount, discount)",
        "amount - discount",
        doc="Amount after discount.",
        example="from orders select net(amount, discount) as net",
    )
    acme.define("def paid() = where status = 'paid'")
    acme.diagnostic(
        "WARN-ACME-NO-LIMIT",
        title="Query has no limit",
        message="The query reads all of {table}",
        fix="Add `limit 1000` as the last step.",
        doc="Unbounded queries are slow on the Acme warehouse.",
    )
    return acme


@pytest.mark.parametrize("name", skills.PAGES)
def test_committed_page_is_current(name):
    committed = skills.GENERATED_DIR / skills.PAGES[name][0]
    assert committed.read_text() == skills.render(name), (
        f"{committed.name} is stale: run `just skills` and commit the result"
    )


def test_core_page_is_one_to_two_thousand_tokens():
    tokens = skills.approximate_tokens(skills.render("asql"))
    # A primer this size is what helps an agent; more costs tokens on every
    # query and has not been found to help. Over budget: shorten a `doc=` or
    # the template, or move detail to a second page.
    assert 1000 <= tokens <= 2000, tokens


@pytest.mark.parametrize("name", skills.PAGES)
def test_every_asql_block_compiles(name):
    blocks = _FENCE.findall(skills.render(name))
    if name == "asql":
        assert len(blocks) >= 2
    # The patterns page shows `pivot`, which Postgres has no form of.
    target = "duckdb" if name == "patterns" else "postgres"
    for block in blocks:
        assert asql.compile(block, write=target).sql


def test_core_page_names_every_step_and_operator():
    """The core page has the steps most queries use with what they do, and
    the name of every other; the steps page has them all with an example."""
    page, steps = skills.render("asql"), skills.render("steps")
    for step in REGISTRY.describe()["steps"]:
        assert f"`{step['keyword']}`" in page
        assert f"| `{step['keyword']}` |" in steps
        assert step["doc"] in steps
        assert step["example"] in steps
    for keyword in ("where", "select", "group by", "spine", "join", "pivot"):
        assert f"| `{keyword}` |" in page
    for operator in REGISTRY.operators:
        assert f"{operator.spelling} " in page


def test_core_page_points_to_every_other_page():
    page = skills.render("asql")
    for name in skills.PAGES:
        if name != "asql":
            assert f"`asql skill {name}`" in page


def test_patterns_page_examples_run_on_the_playground_tables():
    """The examples name real playground tables where there is one, and the
    column names `pivot` is said to make are the ones DuckDB makes."""
    import duckdb

    connection = duckdb.connect()
    connection.execute(
        "create table sales as select * from (values ('north', 'web', 1.0), "
        "('north', 'store', 2.0), ('south', 'web', 5.0)) as t(region, channel, amount)"
    )
    page = skills.render("patterns")
    pivot = next(b for b in _FENCE.findall(page) if "pivot" in b)
    result = connection.execute(asql.compile(pivot, write="duckdb").sql[0])
    columns = [column[0] for column in result.description]
    assert columns == ["region", "web_sum_amount", "store_sum_amount"]
    assert all(f"`{column}`" in page for column in columns[1:])
    assert sorted(result.fetchall()) == [("north", 1.0, 2.0), ("south", 5.0, None)]


def test_functions_page_has_every_function_with_its_example():
    page = skills.render("functions")
    for function in REGISTRY.describe()["functions"]:
        assert f"| `{function['name']}` |" in page
        assert function["example"] in page
        for alias in function["aliases"]:
            assert f"`{alias}`" in page
    assert "month x" in page, "the paren-free forms are spelled out"
    assert "days since x" in page


def test_diagnostics_page_has_every_code_with_its_fix():
    page = skills.render("diagnostics")
    for code, declared in REGISTRY.diagnostics.items():
        assert f"### {code}" in page
        assert declared.fix in page


@pytest.mark.parametrize(
    ("page", "call"),
    [
        ("SKILL.md.j2", '{{ steps("where", "no_such_step") }}'),
        ("SKILL.md.j2", '{{ names("month", "no_such_function") }}'),
        ("SKILL.md.j2", '{{ functions("no_such_function") }}'),
        ("SKILL.md.j2", '{{ step_names("where", "no_such_step") }}'),
    ],
)
def test_a_name_the_registry_lacks_fails_the_render(page, call, tmp_path, monkeypatch):
    (tmp_path / page).write_text(f"# ASQL\n\n{call}\n")
    monkeypatch.setattr(skills, "TEMPLATES_DIR", tmp_path)
    with pytest.raises(skills.SkillError, match="no_such"):
        skills.render("asql")


def test_unknown_page():
    with pytest.raises(skills.SkillError, match="no skill page named 'nope'"):
        skills.render("nope")


class TestPlugins:
    def test_core_page_shows_what_a_plugin_adds(self):
        page = skills.render("asql", REGISTRY.extended([_plugin()]))
        added = page.split("## From the plugins loaded here")[1].split("\n## ")[0]
        assert "`acme`" in added
        assert "| `net` |" in added
        assert "Amount after discount." in added
        assert "`from orders select net(amount, discount) as net`" in added
        assert "def paid() = where status = 'paid'" in added
        assert "WARN-ACME-NO-LIMIT" in added

    def test_standard_page_has_no_plugin_section(self):
        assert "From the plugins" not in skills.render("asql")

    def test_other_pages_include_the_plugin(self):
        registry = REGISTRY.extended([_plugin()])
        assert "| `net` |" in skills.render("functions", registry)
        assert "### WARN-ACME-NO-LIMIT" in skills.render("diagnostics", registry)


def test_body_drops_the_front_matter():
    assert skills.render("asql").startswith("---\nname: asql\n")
    assert skills.body("asql").startswith("# ASQL\n")


class TestStub:
    def test_is_a_short_pointer(self):
        stub = skills.STUB.read_text()
        assert stub.startswith("---\nname: asql\ndescription:")
        assert len(stub.splitlines()) <= 30
        assert "run `asql skill`" in stub
        assert "asql check" in stub

    def test_install(self, tmp_path):
        path = skills.install_stub(tmp_path)
        assert path == tmp_path / "asql" / "SKILL.md"
        assert path.read_text() == skills.STUB.read_text()
        assert skills.install_stub(tmp_path) == path, "installing again is fine"

    def test_install_keeps_a_file_someone_changed(self, tmp_path):
        path = skills.install_stub(tmp_path)
        path.write_text("mine")
        with pytest.raises(skills.StubEdited):
            skills.install_stub(tmp_path)
        assert path.read_text() == "mine"
        skills.install_stub(tmp_path, force=True)
        assert path.read_text() == skills.STUB.read_text()


class TestCommand:
    def test_skill_prints_the_core_page(self, capsys):
        assert main(["skill"]) == 0
        assert capsys.readouterr().out == skills.render("asql")

    @pytest.mark.parametrize("name", skills.PAGES)
    def test_skill_by_name(self, name, capsys):
        assert main(["skill", name]) == 0
        assert capsys.readouterr().out == skills.render(name)

    def test_skill_list(self, capsys):
        assert main(["skill", "--list"]) == 0
        out = capsys.readouterr().out
        assert [line.split()[0] for line in out.splitlines()] == list(skills.PAGES)

    def test_unknown_skill(self, capsys):
        assert main(["skill", "nope"]) == 2
        assert "functions" in capsys.readouterr().err

    def test_unknown_plugin(self, capsys):
        assert main(["skill", "--plugin", "no_such_plugin"]) == 2
        assert "no_such_plugin" in capsys.readouterr().err

    def test_skill_with_a_plugin(self, tmp_path, capsys):
        definitions = tmp_path / "macros.asql"
        definitions.write_text("def safe_divide(a, b) = a / nullif(b, 0)\n")
        assert main(["skill", "--plugin", str(definitions)]) == 0
        out = capsys.readouterr().out
        assert "## From the plugins loaded here" in out
        assert "def safe_divide(a, b) = a / nullif(b, 0)" in out

    def test_init_skills(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        assert main(["init", "skills"]) == 0
        installed = tmp_path / ".claude" / "skills" / "asql" / "SKILL.md"
        assert installed.read_text() == skills.STUB.read_text()
        assert ".claude/skills/asql/SKILL.md" in capsys.readouterr().out

    def test_init_skills_dir(self, tmp_path, capsys):
        target = tmp_path / "agent" / "skills"
        assert main(["init", "skills", "--dir", str(target)]) == 0
        assert (target / "asql" / "SKILL.md").exists()

    def test_init_skills_does_not_overwrite(self, tmp_path, capsys):
        assert main(["init", "skills", "--dir", str(tmp_path)]) == 0
        (tmp_path / "asql" / "SKILL.md").write_text("mine")
        assert main(["init", "skills", "--dir", str(tmp_path)]) == 2
        err = capsys.readouterr().err
        assert "--force" in err
        assert "was edited" in err
        assert main(["init", "skills", "--dir", str(tmp_path), "--force"]) == 0

    @pytest.mark.parametrize("force", [[], ["--force"]])
    def test_init_skills_dir_is_a_file(self, force, tmp_path, capsys):
        target = tmp_path / "notes.txt"
        target.write_text("a file")
        assert main(["init", "skills", "--dir", str(target), *force]) == 2
        err = capsys.readouterr().err
        assert err.startswith("asql: error: cannot write ")
        assert "edited" not in err
        assert target.read_text() == "a file"

    @pytest.mark.parametrize("force", [[], ["--force"]])
    def test_init_skills_where_asql_is_a_file(self, force, tmp_path, capsys):
        (tmp_path / "asql").write_text("a file, not the skill's directory")
        assert main(["init", "skills", "--dir", str(tmp_path), *force]) == 2
        err = capsys.readouterr().err
        assert err.startswith("asql: error: cannot write ")
        assert "edited" not in err, "nothing was edited: the path is not a directory"
        assert (tmp_path / "asql").read_text().startswith("a file")
