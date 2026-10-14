import json

from bridge_core.tool_schema import validate_tool_arguments


def _edit_tool():
    return {
        "type": "function",
        "function": {
            "name": "edit",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                },
                "required": ["file_path", "old_string", "new_string"],
                "additionalProperties": False,
            },
        },
    }


def _tool_with_parameters(parameters):
    return {
        "type": "function",
        "function": {"name": "probe", "parameters": parameters},
    }


def test_schema_gate_rejects_missing_required_field_before_delivery():
    error = validate_tool_arguments(
        [_edit_tool()],
        "edit",
        json.dumps({"file_path": "main.py", "old_string": "old"}),
    )

    assert error is not None
    assert error.code == "MISSING_REQUIRED_PROPERTY"
    assert error.path == "new_string"


def test_schema_gate_accepts_draft_token_as_string_placeholder():
    error = validate_tool_arguments(
        [_edit_tool()],
        "edit",
        json.dumps(
            {
                "file_path": "main.py",
                "old_string": "@draft-0123456789ab",
                "new_string": "@draft-fedcba987654",
            }
        ),
    )

    assert error is None


def test_schema_gate_rejects_unknown_property_when_schema_forbids_it():
    error = validate_tool_arguments(
        [_edit_tool()],
        "edit",
        json.dumps(
            {
                "file_path": "main.py",
                "old_string": "old",
                "new_string": "new",
                "replace_all": True,
            }
        ),
    )

    assert error is not None
    assert error.code == "UNKNOWN_PROPERTY"
    assert error.path == "replace_all"


def test_schema_gate_rejects_wrong_primitive_type():
    tool = _edit_tool()
    tool["function"]["parameters"]["properties"]["file_path"] = {
        "type": "string"
    }

    error = validate_tool_arguments(
        [tool],
        "edit",
        json.dumps(
            {
                "file_path": 123,
                "old_string": "old",
                "new_string": "new",
            }
        ),
    )

    assert error is not None
    assert error.code == "INVALID_TYPE"
    assert error.path == "file_path"


def test_schema_gate_skips_opaque_tool_without_declared_parameters():
    assert validate_tool_arguments(
        [{"type": "function", "function": {"name": "opaque"}}],
        "opaque",
        "{\"anything\":true}",
    ) is None


def test_schema_gate_enforces_resolved_string_and_array_constraints():
    tool = _tool_with_parameters(
        {
            "type": "object",
            "properties": {
                "name": {"type": "string", "minLength": 4, "maxLength": 8, "pattern": r"^a"},
                "items": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 3,
                    "items": {"type": "integer", "minimum": 1, "maximum": 5},
                },
            },
            "required": ["name", "items"],
        }
    )

    assert validate_tool_arguments(
        [tool],
        "probe",
        json.dumps({"name": "alpha", "items": [1, 3]}),
        phase="resolved",
    ) is None
    assert validate_tool_arguments(
        [tool],
        "probe",
        json.dumps({"name": "no", "items": [1, 3]}),
        phase="resolved",
    ).code == "MIN_LENGTH"
    assert validate_tool_arguments(
        [tool],
        "probe",
        json.dumps({"name": "alpha", "items": [0, 3]}),
        phase="resolved",
    ).code == "MINIMUM"


def test_shape_phase_skips_value_constraints_for_draft_placeholders():
    tool = _tool_with_parameters(
        {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "minLength": 20,
                    "pattern": r"^class\\s+",
                }
            },
            "required": ["content"],
        }
    )
    token_args = json.dumps({"content": "@draft-0123456789ab"})

    assert validate_tool_arguments([tool], "probe", token_args, phase="shape") is None
    assert validate_tool_arguments([tool], "probe", "{\"content\":\"short\"}", phase="resolved").code == "MIN_LENGTH"


def test_schema_gate_enforces_any_of_all_of_and_exact_one_of():
    tool = _tool_with_parameters(
        {
            "type": "object",
            "properties": {
                "value": {
                    "anyOf": [{"type": "string"}, {"type": "integer"}]
                },
                "tagged": {
                    "allOf": [{"type": "string"}, {"minLength": 3}]
                },
                "mode": {
                    "oneOf": [
                        {"type": "number"},
                        {"type": "number", "minimum": 0},
                    ]
                },
            },
            "required": ["value", "tagged", "mode"],
        }
    )

    assert validate_tool_arguments(
        [tool],
        "probe",
        json.dumps({"value": 3, "tagged": "abc", "mode": -1}),
        phase="resolved",
    ) is None
    no_one_of_match = validate_tool_arguments(
        [tool],
        "probe",
        json.dumps({"value": 3, "tagged": "abc", "mode": "text"}),
        phase="resolved",
    )
    assert no_one_of_match is not None
    assert no_one_of_match.code == "ONE_OF_MATCH_COUNT"
    one_of_error = validate_tool_arguments(
        [tool],
        "probe",
        json.dumps({"value": 3, "tagged": "abc", "mode": 1}),
        phase="resolved",
    )
    assert one_of_error is not None
    assert one_of_error.code == "ONE_OF_MATCH_COUNT"


def test_schema_gate_validates_additional_property_schema_and_invalid_patterns():
    tool = _tool_with_parameters(
        {
            "type": "object",
            "properties": {"known": {"type": "string"}},
            "additionalProperties": {"type": "integer"},
        }
    )
    assert validate_tool_arguments(
        [tool], "probe", json.dumps({"known": "ok", "extra": 2})
    ) is None
    assert validate_tool_arguments(
        [tool], "probe", json.dumps({"known": "ok", "extra": "bad"})
    ).code == "INVALID_TYPE"

    malformed = _tool_with_parameters(
        {
            "type": "object",
            "properties": {"value": {"type": "string", "pattern": "["}},
        }
    )
    error = validate_tool_arguments([malformed], "probe", '{"value":"x"}')
    assert error is not None
    assert error.code == "INVALID_TOOL_SCHEMA"
    assert error.as_dict()["stage"] == "schema"
