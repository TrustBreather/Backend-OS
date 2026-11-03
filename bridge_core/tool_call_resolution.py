"""Compatibility import for the canonical tool-call resolution package.

New code should import from ``bridge_core.tool_calls.resolution``. This module
remains to avoid breaking older BackendOS integrations that imported the
historical root-level path.
"""

from bridge_core.tool_calls.resolution import (  # noqa: F401
    UNKNOWN_TOOL_NAME,
    resolve_tool_names_for_results,
)

__all__ = ["UNKNOWN_TOOL_NAME", "resolve_tool_names_for_results"]
