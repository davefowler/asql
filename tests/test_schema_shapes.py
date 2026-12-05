"""`Schema.from_dict` and `Schema.from_yaml` refuse a description that is not
in the form of a schema with a `SchemaError` that names the part."""

from __future__ import annotations

import json

import pytest
import yaml

from asql.schema import Schema, SchemaError

from .schema_shapes import GOOD, MALFORMED


def test_the_well_formed_one_loads() -> None:
    schema = Schema.from_dict(GOOD)
    assert set(schema.tables) == {"orders", "users", "items"}
    assert [c.name for c in schema.tables["orders"].columns.values()] == [
        "id",
        "user_id",
        "status",
    ]
    assert schema.tables["orders"].columns["user_id"].type == "int"
    assert schema.tables["items"].columns["id"].type == "int"
    assert schema.tables["items"].columns["sku"].type == "text"
    assert schema.tables["items"].columns["note"].type is None
    ends = {
        (r.from_table, r.from_column, r.to_table, r.to_column, r.alias)
        for r in schema.relationships
    }
    assert ("orders", "user_id", "users", "id", "buyer") in ends


def test_keys_left_out_are_fine() -> None:
    assert Schema.from_dict({}).tables == {}
    assert Schema.from_dict({"tables": {"t": {}}}).tables["t"].columns == {}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_from_dict_refuses_it_by_name(name: str) -> None:
    data, path = MALFORMED[name]
    # pytest.raises(SchemaError) fails on an AttributeError, TypeError or
    # KeyError from inside the loader: those are what this replaces.
    with pytest.raises(SchemaError) as raised:
        Schema.from_dict(data)
    message = str(raised.value)
    assert message.startswith(f"{path} must be "), message
    assert ", got " in message


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_from_yaml_refuses_it_the_same_way(name: str, tmp_path) -> None:
    data, path = MALFORMED[name]
    file = tmp_path / "asql_schema.yml"
    file.write_text(yaml.safe_dump(data), encoding="utf-8")
    if data is None:  # an empty file: a schema of no tables
        assert Schema.from_yaml(file).tables == {}
        return
    with pytest.raises(SchemaError, match="must be") as raised:
        Schema.from_yaml(file)
    assert str(raised.value).startswith(path)


def test_the_message_says_what_and_where() -> None:
    with pytest.raises(SchemaError) as raised:
        Schema.from_dict({"tables": {"t": {"columns": [{"name": 5}]}}})
    assert str(raised.value) == "tables.t.columns[0].name must be a string, got 5"
    assert isinstance(raised.value, ValueError), (
        "callers that caught ValueError still do"
    )


def test_from_yaml_reads_utf8_whatever_the_locale(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LC_ALL", "C")
    file = tmp_path / "s.yml"
    file.write_bytes("tables:\n  café: [id, prix]\n".encode())
    assert "café" in Schema.from_yaml(file).tables


def test_from_yaml_takes_both_forms_of_relationship(tmp_path) -> None:
    file = tmp_path / "s.yml"
    file.write_text(json.dumps(GOOD), encoding="utf-8")  # JSON is YAML
    schema = Schema.from_yaml(file, infer_relationships=False)
    assert len(schema.relationships) >= 1


@pytest.mark.parametrize(
    "tables",
    [{"users": None}, {"users": {"columns": None}}],
    ids=["null table", "null columns"],
)
def test_a_null_table_is_a_table_with_no_columns(tables: dict[str, object]) -> None:
    schema = Schema.from_dict({"tables": tables})
    assert schema.get_table("users") is not None


def test_a_column_named_distinct_values_in_the_mapping_form() -> None:
    schema = Schema.from_dict(
        {"tables": {"users": {"columns": {"distinct_values": "text", "id": "int"}}}}
    )
    table = schema.get_table("users")
    assert table is not None and "distinct_values" in table.columns
