"""Small, provider-agnostic validation for already-parsed tool arguments."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Optional


@dataclass(frozen=True)
class ToolSchemaError:
    """A schema-stage error that is safe to send through grammar feedback."""

    code: str
    path: str
    message: str

    def __str__(self) -> str:
        location = f" at {self.path}" if self.path else ""
        return f"{self.code}{location}: {self.message}"


def _tool_parameters(tools, tool_name: str) -> Optional[dict[str, Any]]:
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        if str(function.get("name") or "").strip() != str(tool_name):
            continue
        parameters = function.get("parameters")
        return parameters if isinstance(parameters, dict) else None
    return None


def _path_child(path: str, key: str) -> str:
    return f"{path}.{key}" if path else str(key)


def _type_matches(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return True


def _validate_value(value: Any, schema: dict[str, Any], path: str) -> Optional[ToolSchemaError]:
    if not isinstance(schema, dict):
        return None

    alternatives = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(alternatives, list) and alternatives:
        if any(_validate_value(value, option, path) is None for option in alternatives):
            return None
        return ToolSchemaError(
            "INVALID_TYPE",
            path,
            "value does not match any allowed schema",
        )

    if "const" in schema and value != schema["const"]:
        return ToolSchemaError("INVALID_VALUE", path, f"must equal {schema['const']!r}")
    if isinstance(schema.get("enum"), list) and value not in schema["enum"]:
        return ToolSchemaError("INVALID_VALUE", path, "must be one of the declared enum values")

    expected = schema.get("type")
    expected_types = expected if isinstance(expected, list) else [expected]
    expected_types = [item for item in expected_types if isinstance(item, str)]
    if expected_types and not any(_type_matches(value, item) for item in expected_types):
        return ToolSchemaError(
            "INVALID_TYPE",
            path,
            f"expected {' or '.join(expected_types)}",
        )

    is_object = "object" in expected_types or (
        expected is None and ("properties" in schema or "required" in schema)
    )
    if is_object:
        if not isinstance(value, dict):
            return ToolSchemaError("INVALID_TYPE", path, "expected object")

        required = schema.get("required", [])
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    return ToolSchemaError(
                        "MISSING_REQUIRED_PROPERTY",
                        _path_child(path, key),
                        "required property is missing",
                    )

        properties = schema.get("properties")
        if isinstance(properties, dict):
            for key, child_schema in properties.items():
                if key in value:
                    error = _validate_value(value[key], child_schema, _path_child(path, key))
                    if error is not None:
                        return error

            if schema.get("additionalProperties") is False:
                unknown = next((key for key in value if key not in properties), None)
                if unknown is not None:
                    return ToolSchemaError(
                        "UNKNOWN_PROPERTY",
                        _path_child(path, unknown),
                        "property is not declared by the tool schema",
                    )

    if "array" in expected_types and isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value):
                error = _validate_value(item, items, f"{path}[{index}]")
                if error is not None:
                    return error

    return None


def validate_tool_arguments(
    tools,
    tool_name: str,
    arguments: Any,
) -> Optional[ToolSchemaError]:
    """Validate the cheap, deterministic schema layer for one tool call.

    This deliberately excludes tool semantics such as file existence,
    replacement uniqueness, or ``old_string != new_string``. Draft tokens are
    ordinary strings at this stage; their ownership and field scope are checked
    separately by ``DraftStore`` before a token is consumed.
    """
    parameters = _tool_parameters(tools, tool_name)
    if parameters is None:
        return None

    payload = arguments
    if isinstance(arguments, str):
        try:
            payload = json.loads(arguments)
        except (TypeError, ValueError, json.JSONDecodeError):
            return ToolSchemaError("INVALID_JSON", "", "tool arguments are not valid JSON")

    return _validate_value(payload, parameters, "")
