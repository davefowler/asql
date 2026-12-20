# asql development commands. Run `just --list` to see them all.

host := env_var_or_default("ASQL_HOST", "127.0.0.1")

default:
    @just --list

# Install all dependencies (every extra) into .venv. --locked: a uv.lock that
# no longer matches pyproject.toml is a bug to surface, not to re-resolve.
install:
    uv sync --all-extras --locked
    npm ci
    git config core.hooksPath .githooks

# Run the test suite (excludes slow and e2e tests); pass paths or pytest flags to narrow it
test *ARGS="tests":
    uv run --all-extras --locked pytest -q --tb=short -m "not slow and not e2e" {{ARGS}}

# The tests `just test` leaves out as slow: the whole step-folding matrix and
# its read-back sweeps
slow *ARGS="tests":
    uv run --all-extras --locked pytest -q --tb=short -m "slow" {{ARGS}}

# Browser tests of the playground (needs `uv run --all-extras --locked playwright install chromium` once)
e2e *ARGS:
    uv run --all-extras --locked pytest -q --tb=short tests/e2e {{ARGS}}

# Test suite with a line-coverage report for asql/
coverage *ARGS:
    uv run --all-extras --locked pytest -q --tb=short -m "not slow and not e2e" --cov=asql --cov-report=term-missing:skip-covered tests {{ARGS}}

# Agent evals (evals/README.md): `just evals --dry-run` runs the loop with no
# model; without it each scenario starts a `claude -p` agent
evals *ARGS:
    uv run --all-extras --locked python -m evals.run {{ARGS}}

# Ruff lint + format check, mypy, and ESLint
lint:
    uv run --all-extras --locked ruff check .
    uv run --all-extras --locked ruff format --check .
    uv run --all-extras --locked mypy asql evals
    npm run lint

# Everything a PR must pass locally: lint, then the test suite
check: lint test

# Pre-review pass: the local gates, then the diff summary against BASE for a reviewer
review base="main": check
    @echo
    @echo "Changes vs {{base}}:"
    @git --no-pager diff --stat {{base}}...HEAD
    @echo
    @echo "Next: /review in Claude Code (your own pass), then open the PR and run: just pr-review <number> --post"

# Independent review of a pull request by a fresh agent: `just pr-review 40 [--post]`
pr-review *args:
    scripts/pr-review.sh {{args}}

# Apply ruff fixes and formatting
fix:
    uv run --all-extras --locked ruff check --fix .
    uv run --all-extras --locked ruff format .

# Regenerate the editor files that follow the registry (asql/editor.py):
# the playground's word lists and the VS Code grammar
vocabulary:
    uv run --all-extras --locked python -c "from asql.editor import write_editor_files; print(*write_editor_files(), sep='\n')"

# Regenerate the visual editor's metadata (asql/ui-metadata.json) from the
# registry and the hand-written overlay (asql/ui-overlay.json)
ui-metadata:
    uv run --all-extras --locked python -c "from asql.ui_schema import write_ui_metadata; print(write_ui_metadata())"

# Regenerate the typed side of the settings objects (asql/_settings_fields.py)
settings-fields:
    uv run --all-extras --locked python -c "from asql.settings_fields import write; print(write())"

# Regenerate every committed file that follows the registry
generate: vocabulary ui-metadata settings-fields skills

# Regenerate the committed skill pages (asql/skills/asql/) from the registry
# and the templates in asql/skills/templates/
skills:
    uv run --all-extras --locked python -c "from asql.skills import write_skill_files; print(*write_skill_files(), sep='\n')"

# Build the docs site into ./site
docs-build:
    uv run --all-extras --locked mkdocs build --strict -d site

# Build the playground container image
docker-build tag="asql-playground:local":
    docker build -t {{tag}} .

# Build the wheel, install it into a clean venv, and compile a query with it
# (as a library and through the `asql` command)
smoke:
    #!/usr/bin/env bash
    set -euo pipefail
    uv sync --all-extras --locked
    rm -rf dist .smoke-venv
    uv build --wheel
    uv venv .smoke-venv
    uv pip install --python .smoke-venv/bin/python dist/*.whl
    # -I keeps the checkout's ./asql off sys.path so the installed wheel is what runs
    .smoke-venv/bin/python -I -c '
    import asql
    sql = asql.transpile("from users where active", write="postgres")[0]
    assert sql.strip(), "asql.transpile returned empty SQL"
    print(sql)
    '
    # What the SQL means on the sqlglot this venv resolved: the newest the
    # pin allows, which the lock (and so the test suite) may be behind
    .smoke-venv/bin/python -I scripts/smoke_meaning.py
    # The installed command, from a directory that is not the checkout
    (cd .smoke-venv && echo "from users where active" | bin/asql compile - --to postgres)
    (cd .smoke-venv && echo "from users where active" | bin/asql check --json)
    # The skill ships in the wheel: the templates, the committed pages, the stub
    .smoke-venv/bin/python -I -c '
    from asql import skills
    assert "site-packages" in str(skills.SKILLS_DIR), skills.SKILLS_DIR
    for name, (filename, _) in skills.PAGES.items():
        assert (skills.GENERATED_DIR / filename).read_text() == skills.render(name), filename
    assert skills.STUB.exists()
    '
    # The visual editor's metadata ships too: the generated file and the
    # overlay it is built from
    .smoke-venv/bin/python -I -c '
    from asql import ui_schema
    from asql.stdlib import REGISTRY
    assert "site-packages" in str(ui_schema.SCHEMA_PATH), ui_schema.SCHEMA_PATH
    assert ui_schema.get_schema()["transforms"]["where"]["keywords"] == ["WHERE"]
    assert "days_since" in ui_schema.build_schema(REGISTRY)["functions"]["date"]
    '
    (cd .smoke-venv && bin/asql skill | grep -q "^# ASQL")
    (cd .smoke-venv && bin/asql init skills --dir skills-check && test -f skills-check/asql/SKILL.md)
    # The licence is named in the metadata and its text is in the wheel
    .smoke-venv/bin/python -I -c '
    from importlib import metadata
    assert metadata.metadata("asql")["License-Expression"] == "Apache-2.0"
    (text,) = [f for f in metadata.files("asql") if f.name == "LICENSE"]
    assert "Apache License" in text.read_text()
    '
    echo "smoke: package builds, installs, transpiles, means what it should, the asql command runs, and the skill and the licence are packaged"

# Start the playground and docs together
serve playground_port="8011" docs_port="8012":
    #!/usr/bin/env bash
    set -euo pipefail
    echo "Playground: http://{{host}}:{{playground_port}}"
    echo "Docs:       http://{{host}}:{{docs_port}}"
    trap 'kill $(jobs -p) 2>/dev/null' EXIT
    just playground {{playground_port}} &
    just docs {{docs_port}} {{playground_port}} &
    wait

# Start the playground with reload
playground port="8011":
    uv run --all-extras --locked uvicorn asql.playground.app:app --host {{host}} --port {{port}} --reload --reload-dir asql

# Serve the docs site with reload, linking to a local playground
docs port="8012" playground_port="8011":
    PLAYGROUND_URL="http://{{host}}:{{playground_port}}" uv run --all-extras --locked mkdocs serve --dev-addr {{host}}:{{port}}
