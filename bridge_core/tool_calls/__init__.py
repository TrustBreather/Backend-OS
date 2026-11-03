"""Canonical tool-call parsing helpers owned by BackendOS core.

This package sits between provider output representations and wire adapters.
It must not own provider routing, browser lifecycle, stream persistence, or
OpenAI/MCP transport formatting.
"""

from .codec import (
    extract_optional_openai_tool_calls,
    native_tool_field_names,
    normalize_native_tool_name_for_schema,
    parse_tool_block_payload,
)
from .resolution import UNKNOWN_TOOL_NAME, resolve_tool_names_for_results

__all__ = [
    "extract_optional_openai_tool_calls",
    "native_tool_field_names",
    "normalize_native_tool_name_for_schema",
    "parse_tool_block_payload",
    "UNKNOWN_TOOL_NAME",
    "resolve_tool_names_for_results",
]
