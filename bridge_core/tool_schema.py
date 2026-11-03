"""Provider-agnostic validation for the supported OpenAI tool-schema subset."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Optional


_DRAFT_TOKEN = re.compile(r"^@draft-[0-9a-f]{12}$")
_SUPPORTED_TYPES = frozenset(
    {"null", "boolean", "object", "array", "number", "integer", "string"}
)
_SCHEMA_FEEDBACK_FIELD_LIMIT = 12


@dataclass(frozen=True)
class ToolSchemaError:
    """A schema-stage error that is safe to send through grammar feedback."""

    code: str
    path: str
    message: str
    stage: str = "schema"

    def __str__(self) -> str:
        location = f" at {self.path}" if self.path else ""
        return f"{self.code}{location}: {self.message}"

    def as_dict(self) -> dict[str, str]:
        return {
            "stage": self.stage,
            "code": self.code,
            "path": self.path,
            "message": self.message,
        }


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


def _schema_type_label(schema: Any) -> str:
    """Return a compact, value-free type label for feedback."""

    if not isinstance(schema, dict):
        return "value"
    declared = schema.get("type")
    if isinstance(declared, list):
        labels = [str(item) for item in declared if isinstance(item, str)]
        return "|".join(labels) if labels else "value"
    if isinstance(declared, str):
        return declared
    return "value"


def _argument_object(arguments: Any) -> Optional[dict[str, Any]]:
    """Decode only a top-level object; never expose argument values in feedback."""

    if isinstance(arguments, dict):
        return arguments
    if not isinstance(arguments, str):
        return None
    try:
        parsed = json.loads(arguments)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _root_field(path: str) -> str:
    """Return the first property segment from a validator path."""

    return re.split(r"[.\[]", str(path or ""), maxsplit=1)[0]


def _normalized_field_name(value: str) -> str:
    """Normalize a field name only for an unambiguous spelling hint."""

    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def format_tool_schema_repair(
    tools,
    tool_name: str,
    arguments: Any,
    error: ToolSchemaError,
) -> tuple[str, ...]:
    """Return bounded, value-free facts that help repair a schema rejection.

    The caller owns the feedback envelope and grammar instructions.  This
    helper deliberately returns field names and declared types only: tool
    argument values may contain source code, secrets, or arbitrary user text.
    """

    if not isinstance(error, ToolSchemaError) or error.code == "INVALID_TOOL_SCHEMA":
        return ()

    parameters = _tool_parameters(tools, tool_name)
    if not isinstance(parameters, dict):
        return ()
    properties = parameters.get("properties")
    if not isinstance(properties, dict):
        return ()
    required = {
        item
        for item in parameters.get("required", [])
        if isinstance(item, str)
    }

    lines: list[str] = []
    root = _root_field(error.path)
    if error.code == "MISSING_REQUIRED_PROPERTY" and error.path:
        lines.append(f"Required field missing: {error.path}.")
        arguments_object = _argument_object(arguments)
        if root and isinstance(arguments_object, dict) and root in properties:
            normalized_root = _normalized_field_name(root)
            aliases = [
                str(name)
                for name in arguments_object
                if isinstance(name, str)
                and name != root
                and _normalized_field_name(name) == normalized_root
            ]
            if len(aliases) == 1:
                lines.append(
                    f"Observed field {aliases[0]} is invalid; use the exact declared field name {root}."
                )
    elif error.code == "UNKNOWN_PROPERTY" and error.path:
        lines.append(f"Undeclared field: {error.path}.")

    declared: list[str] = []
    for name, property_schema in properties.items():
        if not isinstance(name, str):
            continue
        requirement = "required" if name in required else "optional"
        declared.append(f"{name}:{_schema_type_label(property_schema)} {requirement}")
    if declared:
        visible = declared[:_SCHEMA_FEEDBACK_FIELD_LIMIT]
        suffix = (
            f"; +{len(declared) - len(visible)} more"
            if len(declared) > len(visible)
            else ""
        )
        lines.append(f"Declared fields: {', '.join(visible)}{suffix}.")
    return tuple(lines)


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


def _schema_error(path: str, message: str) -> ToolSchemaError:
    return ToolSchemaError("INVALID_TOOL_SCHEMA", path, message)


def _validate_schema_definition(
    schema: Any,
    path: str = "",
    seen: Optional[set[int]] = None,
) -> Optional[ToolSchemaError]:
    """Validate supported schema vocabulary and regex definitions."""
    if not isinstance(schema, dict):
        return _schema_error(path, "schema node must be an object")

    seen = seen or set()
    identity = id(schema)
    if identity in seen:
        return _schema_error(path, "cyclic schema definitions are not supported")
    seen.add(identity)

    schema_type = schema.get("type")
    declared_types = schema_type if isinstance(schema_type, list) else [schema_type]
    declared_types = [item for item in declared_types if item is not None]
    invalid_types = [item for item in declared_types if item not in _SUPPORTED_TYPES]
    if invalid_types:
        return _schema_error(path, f"unsupported type {invalid_types[0]!r}")

    for keyword in ("anyOf", "oneOf", "allOf"):
        branches = schema.get(keyword)
        if branches is not None:
            if not isinstance(branches, list) or not branches:
                return _schema_error(path, f"{keyword} must be a non-empty array")
            for index, branch in enumerate(branches):
                error = _validate_schema_definition(branch, f"{path}.{keyword}[{index}]", seen)
                if error is not None:
                    return error

    properties = schema.get("properties")
    if properties is not None:
        if not isinstance(properties, dict):
            return _schema_error(path, "properties must be an object")
        for key, child in properties.items():
            if not isinstance(key, str):
                return _schema_error(path, "property names must be strings")
            error = _validate_schema_definition(child, _path_child(path, key), seen)
            if error is not None:
                return error

    required = schema.get("required")
    if required is not None and (
        not isinstance(required, list) or any(not isinstance(item, str) for item in required)
    ):
        return _schema_error(path, "required must be an array of strings")

    additional = schema.get("additionalProperties")
    if additional is not None and not isinstance(additional, (bool, dict)):
        return _schema_error(path, "additionalProperties must be boolean or schema")
    if isinstance(additional, dict):
        error = _validate_schema_definition(additional, f"{path}.additionalProperties", seen)
        if error is not None:
            return error

    items = schema.get("items")
    if items is not None:
        if not isinstance(items, dict):
            return _schema_error(path, "items must be a schema object")
        error = _validate_schema_definition(items, f"{path}.items", seen)
        if error is not None:
            return error

    for keyword in ("minItems", "maxItems", "minLength", "maxLength"):
        if keyword in schema and (
            not isinstance(schema[keyword], int)
            or isinstance(schema[keyword], bool)
            or schema[keyword] < 0
        ):
            return _schema_error(path, f"{keyword} must be a non-negative integer")

    for keyword in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        if keyword in schema and not isinstance(schema[keyword], (int, float)):
            return _schema_error(path, f"{keyword} must be numeric")

    if "pattern" in schema:
        pattern = schema["pattern"]
        if not isinstance(pattern, str):
            return _schema_error(path, "pattern must be a string")
        if len(pattern) > 4096:
            return _schema_error(path, "pattern exceeds the 4096-character limit")
        try:
            re.compile(pattern)
        except re.error as exc:
            return _schema_error(path, f"pattern is invalid: {exc}")

    seen.remove(identity)
    return None


def _validate_value(
    value: Any,
    schema: dict[str, Any],
    path: str,
    *,
    phase: str,
) -> Optional[ToolSchemaError]:
    if not isinstance(schema, dict):
        return None

    draft_placeholder = phase == "shape" and isinstance(value, str) and _DRAFT_TOKEN.fullmatch(value)

    for keyword in ("anyOf", "oneOf"):
        alternatives = schema.get(keyword)
        if not isinstance(alternatives, list) or not alternatives:
            continue
        matches = sum(
            _validate_value(value, option, path, phase=phase) is None
            for option in alternatives
        )
        if keyword == "anyOf" and matches == 0:
            return ToolSchemaError(
                "ANY_OF_NO_MATCH",
                path,
                "expected at least one schema branch to match",
            )
        if keyword == "oneOf" and matches != 1:
            return ToolSchemaError(
                "ONE_OF_MATCH_COUNT",
                path,
                "expected exactly one schema branch to match",
            )

    all_of = schema.get("allOf")
    if isinstance(all_of, list):
        for option in all_of:
            error = _validate_value(value, option, path, phase=phase)
            if error is not None:
                return error

    if not draft_placeholder and "const" in schema and value != schema["const"]:
        return ToolSchemaError("INVALID_VALUE", path, f"must equal {schema['const']!r}")
    if not draft_placeholder and isinstance(schema.get("enum"), list) and value not in schema["enum"]:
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
        expected is None
        and (
            "properties" in schema
            or "required" in schema
            or "additionalProperties" in schema
        )
    )
    if is_object and isinstance(value, dict):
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
        additional = schema.get("additionalProperties", True)
        if isinstance(properties, dict):
            for key, child_schema in properties.items():
                if key in value:
                    error = _validate_value(
                        value[key], child_schema, _path_child(path, key), phase=phase
                    )
                    if error is not None:
                        return error

            unknown_keys = [key for key in value if key not in properties]
            if additional is False and unknown_keys:
                return ToolSchemaError(
                    "UNKNOWN_PROPERTY",
                    _path_child(path, unknown_keys[0]),
                    "property is not declared by the tool schema",
                )
            if isinstance(additional, dict):
                for key in unknown_keys:
                    error = _validate_value(
                        value[key], additional, _path_child(path, key), phase=phase
                    )
                    if error is not None:
                        return error
        elif additional is False and value:
            return ToolSchemaError(
                "UNKNOWN_PROPERTY",
                _path_child(path, next(iter(value))),
                "property is not declared by the tool schema",
            )
        elif isinstance(additional, dict):
            for key, child in value.items():
                error = _validate_value(child, additional, _path_child(path, key), phase=phase)
                if error is not None:
                    return error
    elif is_object and not (value is None and "null" in expected_types):
        return ToolSchemaError("INVALID_TYPE", path, "expected object")

    is_array = "array" in expected_types or any(
        keyword in schema for keyword in ("items", "minItems", "maxItems")
    )
    if is_array and isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            return ToolSchemaError("MIN_ITEMS", path, f"must contain at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return ToolSchemaError("MAX_ITEMS", path, f"must contain at most {schema['maxItems']} items")
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value):
                error = _validate_value(item, items, f"{path}[{index}]", phase=phase)
                if error is not None:
                    return error
    elif "array" in expected_types and not (value is None and "null" in expected_types):
        return ToolSchemaError("INVALID_TYPE", path, "expected array")

    if isinstance(value, str) and not draft_placeholder:
        if "minLength" in schema and len(value) < schema["minLength"]:
            return ToolSchemaError("MIN_LENGTH", path, f"must contain at least {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return ToolSchemaError("MAX_LENGTH", path, f"must contain at most {schema['maxLength']} characters")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            return ToolSchemaError("PATTERN_MISMATCH", path, "does not match the declared pattern")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return ToolSchemaError("MINIMUM", path, f"must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            return ToolSchemaError("MAXIMUM", path, f"must be <= {schema['maximum']}")

        exclusive_minimum = schema.get("exclusiveMinimum")
        if isinstance(exclusive_minimum, bool):
            if exclusive_minimum and "minimum" in schema and value <= schema["minimum"]:
                return ToolSchemaError("EXCLUSIVE_MINIMUM", path, f"must be > {schema['minimum']}")
        elif exclusive_minimum is not None and value <= exclusive_minimum:
            return ToolSchemaError("EXCLUSIVE_MINIMUM", path, f"must be > {exclusive_minimum}")

        exclusive_maximum = schema.get("exclusiveMaximum")
        if isinstance(exclusive_maximum, bool):
            if exclusive_maximum and "maximum" in schema and value >= schema["maximum"]:
                return ToolSchemaError("EXCLUSIVE_MAXIMUM", path, f"must be < {schema['maximum']}")
        elif exclusive_maximum is not None and value >= exclusive_maximum:
            return ToolSchemaError("EXCLUSIVE_MAXIMUM", path, f"must be < {exclusive_maximum}")

    return None


def validate_tool_arguments(
    tools,
    tool_name: str,
    arguments: Any,
    *,
    phase: str = "shape",
) -> Optional[ToolSchemaError]:
    """Validate the supported tool-schema subset for one tool call.

    ``shape`` accepts draft string placeholders and skips value constraints.
    ``resolved`` applies value constraints to preview-resolved arguments.
    Tool semantics such as file existence, replacement uniqueness, or
    ``old_string != new_string`` remain outside this validator.
    """
    if phase not in {"shape", "resolved"}:
        return ToolSchemaError("INVALID_PHASE", "", f"unsupported validation phase {phase!r}")

    parameters = _tool_parameters(tools, tool_name)
    if parameters is None:
        return None

    definition_error = _validate_schema_definition(parameters)
    if definition_error is not None:
        return definition_error

    payload = arguments
    if isinstance(arguments, str):
        try:
            payload = json.loads(arguments)
        except (TypeError, ValueError, json.JSONDecodeError):
            return ToolSchemaError("INVALID_JSON", "", "tool arguments are not valid JSON")

    return _validate_value(payload, parameters, "", phase=phase)


def coerce_native_tool_arguments(tools, tool_name: str, raw_args: Any) -> Any:
    """Coerce native-grammar scalar representations to match 3rd-party declared schema.

    In unquoted native grammar (e.g. key=val), integer-like tokens ('6', '101')
    are heuristically parsed as int. When a tool declares that field strictly as
    a string, coerce it to str so the tool's declared contract is respected.
    """
    is_str = isinstance(raw_args, str)
    if is_str:
        try:
            data = json.loads(raw_args)
        except Exception:
            return raw_args
    elif isinstance(raw_args, dict):
        data = dict(raw_args)
    else:
        return raw_args

    if not isinstance(data, dict):
        return raw_args

    params = _tool_parameters(tools, tool_name)
    if not isinstance(params, dict):
        return raw_args

    props = params.get("properties")
    if not isinstance(props, dict):
        return raw_args

    for key, val in list(data.items()):
        field_schema = props.get(key)
        if not isinstance(field_schema, dict):
            continue
        exp = field_schema.get("type")
        exp_types = exp if isinstance(exp, list) else ([exp] if exp else [])
        for branch_key in ("anyOf", "oneOf"):
            branches = field_schema.get(branch_key)
            if isinstance(branches, list):
                for b in branches:
                    if isinstance(b, dict) and b.get("type"):
                        bt = b.get("type")
                        if isinstance(bt, list):
                            exp_types.extend(bt)
                        else:
                            exp_types.append(bt)

        # If schema strictly expects string (no integer or number allowed):
        if "string" in exp_types and not any(t in exp_types for t in ("integer", "number")):
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                data[key] = str(val)

    return json.dumps(data, ensure_ascii=False) if is_str else data
