"""BackendOS adapter boundary for the independent MCP-Scanner service."""

from .catalog import (
    SCANNER_LOGICAL_TOOL_NAMES,
    SCANNER_PROVIDER_TOOL_NAMES,
    append_scanner_provider_tools,
    get_scanner_logical_tool_definitions,
    get_scanner_provider_tool_definitions,
    scanner_integration_enabled,
    scanner_logical_tool_from_provider_name,
    scanner_tool_descriptors,
    scanner_tool_from_id,
)
from .client import MCPScannerClient, MCPScannerError
from .dispatch import dispatch_scanner_tool
from .projection import (
    ProviderToolProjection,
    build_provider_tool_projection,
    format_mcp_server_catalog,
)
from .status import get_scanner_status

__all__ = [
    "MCPScannerClient",
    "MCPScannerError",
    "ProviderToolProjection",
    "SCANNER_LOGICAL_TOOL_NAMES",
    "SCANNER_PROVIDER_TOOL_NAMES",
    "append_scanner_provider_tools",
    "build_provider_tool_projection",
    "dispatch_scanner_tool",
    "format_mcp_server_catalog",
    "get_scanner_logical_tool_definitions",
    "get_scanner_provider_tool_definitions",
    "get_scanner_status",
    "scanner_integration_enabled",
    "scanner_logical_tool_from_provider_name",
    "scanner_tool_descriptors",
    "scanner_tool_from_id",
]
