"""The visual editor as the input: what its widgets hold is what is sent,
and what comes back is the ASQL and the SQL of it."""

from __future__ import annotations

import typing as t

from playwright.sync_api import Page, expect

EDITOR = "#visual-editor-container"


def _open(page: Page, query: str) -> list[str]:
    """`query` in the visual editor (block view); the page's errors."""
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.select_option("#from-dialect", "asql")
    page.evaluate("query => inputEditor.setValue(query)", query)
    page.wait_for_timeout(800)
    page.select_option("#from-dialect", "visual-asql")
    page.wait_for_timeout(500)
    page.locator("#visual-view-btn").click()
    page.locator("#blocky-style-btn").click()
    page.wait_for_timeout(500)
    return errors


def _sql(page: Page) -> str:
    return str(page.evaluate("() => outputEditor.getValue()"))


def _as_asql(page: Page) -> str:
    """The editor's query as ASQL text: the input, switched back to text."""
    page.select_option("#from-dialect", "asql")
    page.wait_for_timeout(800)
    return str(page.evaluate("() => inputEditor.getValue()"))


def _block(page: Page, kind: str) -> t.Any:
    return page.locator(f"{EDITOR} .{kind}-block")


def _no_error(page: Page, errors: list[str]) -> None:
    page.wait_for_timeout(900)  # the editor's debounce, and the request
    expect(page.locator("#error")).to_be_hidden()
    assert not errors, errors


def test_an_edit_of_a_one_pipeline_query_updates_the_sql_and_the_asql(
    playground_page: Page,
) -> None:
    page = playground_page
    errors = _open(page, "from orders where amount > 10 limit 5")
    assert "LIMIT 5" in _sql(page)
    _block(page, "limit").locator("input[type=number]").first.fill("7")
    _no_error(page, errors)
    assert "LIMIT 7" in _sql(page)
    assert "limit 7" in _as_asql(page)


def test_every_step_of_the_add_menu_can_be_added(playground_page: Page) -> None:
    """A step just added has nothing in it yet: it is the editor's until
    its form is filled, and the query stays the one that compiles."""
    page = playground_page
    errors = _open(page, "from orders where amount > 10")
    menu = page.locator(f"{EDITOR} .add-step-dropdown").first
    kinds = [
        value
        for value in menu.locator("option").evaluate_all(
            "options => options.map(option => option.value)"
        )
        if value
    ]
    assert {"select", "order_by", "join", "rename", "pivot"} <= set(kinds)
    for kind in kinds:
        page.locator(f"{EDITOR} .add-step-dropdown").first.select_option(kind)
        expect(_block(page, kind).last).to_be_visible()
        _no_error(page, errors)
        assert "amount > 10" in _sql(page), kind
        _block(page, kind).last.locator(".block-delete").click()


def test_a_step_is_sent_once_its_form_is_filled(playground_page: Page) -> None:
    page = playground_page
    errors = _open(page, "from orders where amount > 10")
    page.locator(f"{EDITOR} .add-step-dropdown").first.select_option("rename")
    rename = _block(page, "rename")
    rename.locator(".list-add-btn").click()
    rename.locator("input[data-field=column]").fill("status")
    _no_error(page, errors)
    assert "state" not in _sql(page)  # half a pair: not sent yet
    rename.locator("input[data-field=name]").fill("state")
    _no_error(page, errors)
    assert "state" in _sql(page)
    assert "rename status as state" in _as_asql(page)


def test_each_widget_keeps_and_changes_what_it_shows(playground_page: Page) -> None:
    page = playground_page
    query = (
        "from posts rename title as headline replace body with upper(body) "
        "explode tags as tag order by -created_at limit 10 percent"
    )
    errors = _open(page, query)
    _no_error(page, errors)

    rename = _block(page, "rename")
    expect(rename.locator("input[data-field=column]")).to_have_value("title")
    expect(rename.locator("input[data-field=name]")).to_have_value("headline")
    replace = _block(page, "replace")
    expect(replace.locator("input[data-field=column]")).to_have_value("body")
    expect(replace.locator("input[data-field=expression]")).to_have_value("UPPER(body)")
    explode = _block(page, "explode").locator("input[type=text]")
    expect(explode.nth(0)).to_have_value("tags")
    expect(explode.nth(1)).to_have_value("tag")
    direction = _block(page, "order_by").locator(".order-direction")
    expect(direction).to_have_text("↓")
    percent = _block(page, "limit").locator("input[data-param=percent]")
    expect(percent).to_be_checked()

    rename.locator("input[data-field=name]").fill("heading")
    replace.locator("input[data-field=expression]").fill("lower(body)")
    explode.nth(1).fill("label")
    direction.click()
    percent.uncheck()
    _no_error(page, errors)

    text = " ".join(_as_asql(page).split())
    assert "rename title as heading" in text
    assert "replace body with lower(body)" in text
    assert "explode tags as label" in text
    assert "order by created_at" in text and "-created_at" not in text
    assert text.endswith("limit 10")


def test_a_size_keeps_its_fraction(playground_page: Page) -> None:
    page = playground_page
    errors = _open(page, "from orders sample 10%")
    assert "(10)" in _sql(page)
    _block(page, "sample").locator("input[type=number]").first.fill("2.5")
    _no_error(page, errors)
    assert "(2.5)" in _sql(page)


def test_a_pipeline_just_added_is_not_sent(playground_page: Page) -> None:
    """A pipeline with no table yet is the editor's until it has one."""
    page = playground_page
    errors = _open(page, "from orders where amount > 10")
    before = _sql(page).split()
    page.locator(f"{EDITOR} .add-pipeline-btn").click()
    _no_error(page, errors)
    assert _sql(page).split() == before


_PLANTED = "<img class=planted src=x>"
_PLANTED_TRANSFORMS = [
    {"type": "join", "join_type": _PLANTED, "table": _PLANTED, "on": _PLANTED},
    {"type": "order_by", "expressions": [{"expression": _PLANTED}]},
    {"type": "limit", "count": _PLANTED},
    {"type": _PLANTED, "anything": [_PLANTED], _PLANTED: 1},
    {"type": "sample", "size": {"nested": _PLANTED}},
]


def test_the_editors_views_show_what_a_query_holds_as_text(
    playground_page: Page,
) -> None:
    """The pipes and accordion views of the editor put a query into the
    page as HTML: nothing it holds is markup there."""
    page = playground_page
    _open(page, "from orders where amount > 10")
    planted = page.evaluate(
        """([transforms, planted]) => {
            const holder = document.createElement('div');
            for (const transform of transforms) {
                holder.innerHTML += visualEditor.renderPipeStepContent(transform);
            }
            const kept = visualEditor.pipelines;
            visualEditor.pipelines = [
                {name: planted, from: {table: planted}, transforms,
                 set_operation: {type: planted, all: true}},
                {name: null, from: {table: 't'}, transforms: []},
            ];
            for (const view of ['renderPipesMode', 'renderAccordionMode']) {
                const container = document.createElement('div');
                try { visualEditor[view](container); } catch (error) { /* drawn so far */ }
                holder.appendChild(container);
            }
            visualEditor.pipelines = kept;
            return holder.querySelectorAll('.planted').length;
        }""",
        [_PLANTED_TRANSFORMS, _PLANTED],
    )
    assert planted == 0


def test_columns_come_back_to_the_pipeline_they_are_of(playground_page: Page) -> None:
    """A pipeline with no table yet is not sent: the columns the server
    works out belong to the pipelines that were, whichever place they have."""
    page = playground_page
    errors = _open(page, "from orders where amount > 10")
    page.evaluate(
        """() => {
            delete visualEditor.pipelines[0].from.output_columns;
            visualEditor.pipelines.unshift(
                {name: null, from: {table: ''}, transforms: []});
            visualEditor.notifyChange();
        }"""
    )
    _no_error(page, errors)
    first, second = page.evaluate(
        "() => visualEditor.pipelines.map(p => (p.from.output_columns || []).length)"
    )
    assert first == 0
    assert second > 0
