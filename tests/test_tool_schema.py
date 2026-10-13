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
