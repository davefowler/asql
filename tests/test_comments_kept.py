"""Every comment of a query is written once, on its step, in the order
written: in `write="asql"` and in the visual JSON, and through the JSON
back to ASQL. Generated: where the comment is × the kind of step × with and
without a `stash as` before it.
"""

from __future__ import annotations

import json
import typing as t

import pytest
import sqlglot

import asql
from asql import ASQL
from asql.json_schema import json_to_asql

# A step of each way a step is declared and laid out.
_STEPS = {
    "where": "where a = 1",
    "select": "select a, b",
    "group_by": "group by a (sum(b) as s)",
    "order_by": "order by a",
    "limit": "limit 3",
    "extend": "extend a + 1 as c",
    "rename": "rename a as z",
    "join": "& u on u.id = t.id",
    "per": "per a first by -b",
    "sample": "sample 5",
}

# Where a comment is, by what it is written on: (line before, same line).
_POSITIONS = ["own line before the step", "end of the step's line"]

# Inside a step: on a `(` or a `,`, which no node stands for.
_INSIDE = {
    "after (": "from t\ngroup by a ( -- note\n  sum(b) as s)\nlimit 1 -- last",
    "after ,": "from t\nselect a, -- note\n  b\nlimit 1 -- last",
    "before )": "from t\ngroup by a (sum(b) as s -- note\n)\nlimit 1 -- last",
}


def _comments_of(text: str) -> list[str]:
    """The comments in ASQL text, in order."""
    return [
        comment.strip()
        for token in ASQL().tokenize(text + "\n;")
        for comment in token.comments or ()
    ]


def _json_comments(pipelines: list[dict[str, t.Any]]) -> list[str]:
    """The comments of the JSON, in the order of what they are on."""
    found: list[str] = []
    for pipeline in pipelines:
        found += pipeline.get("comments", [])
        found += pipeline["from"].get("comments", [])
        for transform in pipeline["transforms"]:
            found += transform.get("comments", [])
        found += pipeline.get("name_comments", [])
    return found


def _query(kind: str, position: str, stash: bool) -> tuple[str, list[str]]:
    """A query with a comment on each line of it, the one on `kind` at
    `position`; and the comments in order."""
    lines = ["-- first of all", "from t -- on the source"]
    if stash:
        lines += ["where a > 0 -- before the stash", "stash as s -- on the stash"]
    step = _STEPS[kind]
    if position == "own line before the step":
        lines += ["-- about the step", step]
    else:
        lines += [f"{step} -- about the step"]
    lines += ["offset 1 -- last"]
    text = "\n".join(lines)
    return text, _comments_of(text)


# The first word of each line that starts a step, or the source.
_STARTS = {step.split()[0] for step in _STEPS.values()} | {"from", "offset", "stash"}


def _meaning(query: str) -> list[t.Any]:
    """What the query compiles to, whatever its comments."""
    trees = [sqlglot.parse_one(sql, read="duckdb") for sql in asql.transpile(query)]
    for tree in trees:
        for node in tree.walk():
            node.comments = None
    return trees


def _line_of(text: str, comment: str) -> str:
    (line,) = [line for line in text.split("\n") if comment in line]
    return line


@pytest.mark.parametrize("stash", [False, True], ids=["", "after a stash"])
@pytest.mark.parametrize("position", _POSITIONS)
@pytest.mark.parametrize("kind", sorted(_STEPS))
def test_each_comment_is_written_once_on_its_step(
    kind: str, position: str, stash: bool
) -> None:
    query, comments = _query(kind, position, stash)
    (text,) = asql.transpile(query, write="asql")
    assert _comments_of(text) == comments, text
    (js,) = asql.transpile(query, write="visual_asql")
    pipelines = json.loads(js)
    assert _json_comments(pipelines) == comments, js
    back = json_to_asql(pipelines)
    assert _comments_of(back) == comments, back

    # On its step: on a line of it, or on the line before it.
    keyword = _STEPS[kind].split()[0]
    for written in (text, back):
        lines = [line.strip().removeprefix("| ") for line in written.split("\n")]
        (at,) = [i for i, line in enumerate(lines) if "about the step" in line]
        if lines[at].startswith("--"):
            assert lines[at + 1].startswith(keyword), written
        else:
            starts = [i for i in range(at + 1) if lines[i].split()[0] in _STARTS]
            assert lines[starts[-1]].startswith(keyword), written
        assert not stash or "stash as s" in _line_of(written, "on the stash")
    transform = pipelines[-1]["transforms"][-2]
    assert transform["type"] == kind and transform["comments"] == ["about the step"]
    assert _meaning(text) == _meaning(query) == _meaning(back)


# Text a block comment cannot hold, and text that only looks like it.
_TEXTS = [
    "a */ b",
    "*/",
    "a /* b",
    "/*",
    "/* nested */",
    "*/ closes then opens /*",
    "/* opens then closes */ and more */",
    "ends with a star *",
    "a -- b",
    "a ` b",
    "one line\nand another",
    "one line\rwhere 1 = 0",
    "one line\r\nwhere 1 = 0",
]


def _lines(comments: list[str]) -> list[str]:
    """Comment texts line by line: text of several lines may be written
    as several comments."""
    return [line.strip() for text in comments for line in text.splitlines()]


def _commented(step: str, comment: str, position: str) -> list[str]:
    several = "\n" in comment or "\r" in comment
    source = f"/* {comment} */" if several else f"-- {comment}"
    if position == "own line before the step":
        return [source, step]
    return [f"{step} {source}"]


@pytest.mark.parametrize("comment", _TEXTS)
@pytest.mark.parametrize("position", _POSITIONS)
def test_a_comment_is_written_as_it_was(comment: str, position: str) -> None:
    lines = _commented("where a = 1", comment, position)
    query = "\n".join(["from t", *lines, "limit 3 -- last"])
    want = _lines([comment, "last"])
    (text,) = asql.transpile(query, write="asql")
    assert _lines(_comments_of(text)) == want, text
    (js,) = asql.transpile(query, write="visual_asql")
    assert _lines(_json_comments(json.loads(js))) == want
    back = json_to_asql(json.loads(js))
    assert _lines(_comments_of(back)) == want, back
    assert _meaning(text) == _meaning(query) == _meaning(back)


@pytest.mark.parametrize("comment", _TEXTS)
@pytest.mark.parametrize("position", _POSITIONS)
def test_a_comment_of_sql_is_written_as_it_was(comment: str, position: str) -> None:
    lines = _commented("WHERE a = 1", comment, position)
    query = "\n".join(["SELECT a FROM t", *lines, "LIMIT 3 -- last"])
    want = _lines([comment, "last"])
    (text,) = asql.transpile(query, read="duckdb", write="asql")
    assert _lines(_comments_of(text)) == want, text
    assert _meaning(text) == _meaning("from t where a = 1 select a limit 3")


@pytest.mark.parametrize("comment", _TEXTS)
def test_a_comment_of_the_json_is_written_as_it_is(comment: str) -> None:
    pipeline = {
        "comments": [comment],
        "from": {"table": "t", "comments": [comment]},
        "transforms": [{"type": "limit", "count": "3", "comments": [comment]}],
        "name": "s",
        "name_comments": [comment],
    }
    text = json_to_asql([pipeline])
    assert _lines(_comments_of(text)) == _lines([comment] * 4), text
    assert _meaning(text) == _meaning("from t limit 3 stash as s")


def test_several_comments_of_one_step_keep_their_order() -> None:
    query = (
        "from t\n-- zero\nwhere a = 1 -- one\n  and b > 2 -- two\n  and c < 3 -- three"
    )
    (text,) = asql.transpile(query, write="asql")
    assert _comments_of(text) == ["zero", "one", "two", "three"]


@pytest.mark.parametrize("position", sorted(_INSIDE))
def test_a_comment_inside_a_step_is_kept_with_the_step(position: str) -> None:
    query = _INSIDE[position]
    (text,) = asql.transpile(query, write="asql")
    assert _comments_of(text) == ["note", "last"], text
    (js,) = asql.transpile(query, write="visual_asql")
    pipelines = json.loads(js)
    assert pipelines[0]["transforms"][0]["comments"] == ["note"]
    assert _comments_of(json_to_asql(pipelines)) == ["note", "last"]
    assert _meaning(text) == _meaning(query)
