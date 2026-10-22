"""Bridge-owned internal tool capabilities and settings gates.

Client-provided tools remain request-scoped in ``ctx.tools``. Internal tools
are registered here so prompt exposure, parser recognition, schema validation,
and execution gates use the same capability contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .context_compactor import (
    COMPACT_TOOL_NAME,
    compact_context_tool_definition,
)


@dataclass(frozen=True)
class InternalToolCapability:
    name: str
    setting_key: str | None
    definition_factory: Callable[[], dict[str, Any]]
    disabled_message: str
    default_enabled: bool = True

    def enabled(self, bridge_settings: Mapping[str, Any] | None) -> bool:
        if not self.setting_key:
            return True
        settings = bridge_settings or {}
        return settings.get(self.setting_key, self.default_enabled) is not False


_CAPABILITIES = (
    InternalToolCapability(
        name=COMPACT_TOOL_NAME,
        setting_key="native_context_compaction_enabled",
        definition_factory=compact_context_tool_definition,
        disabled_message=(
            "[System Error]\n"
            "Native context compaction is disabled in the Swarm Dashboard. "
            "Continue without rotating the browser tab."
        ),
    ),
)
_CAPABILITIES_BY_NAME = {capability.name: capability for capability in _CAPABILITIES}


def get_internal_tool_capabilities() -> tuple[InternalToolCapability, ...]:
    """Return the immutable registry view for inspection and tests."""

    return _CAPABILITIES


def is_internal_tool_enabled(
    tool_name: str,
    bridge_settings: Mapping[str, Any] | None,
) -> bool:
    """Return whether a registered internal capability is enabled."""

    capability = _CAPABILITIES_BY_NAME.get(str(tool_name or "").strip())
    return capability.enabled(bridge_settings) if capability else False


def get_internal_tool_disabled_message(tool_name: str) -> str:
    """Return the stable user-facing rejection for a disabled capability."""

    capability = _CAPABILITIES_BY_NAME.get(str(tool_name or "").strip())
    return capability.disabled_message if capability else ""


def get_internal_tool_names(
    bridge_settings: Mapping[str, Any] | None = None,
    *,
    include_disabled: bool = True,
) -> frozenset[str]:
    """Return registered names, optionally filtering disabled capabilities."""

    return frozenset(
        capability.name
        for capability in _CAPABILITIES
        if include_disabled or capability.enabled(bridge_settings)
    )


def get_internal_tool_definitions(
    bridge_settings: Mapping[str, Any] | None = None,
    *,
    include_disabled: bool = True,
) -> list[dict[str, Any]]:
    """Return fresh schemas for the requested capability view.

    Disabled tools remain available to parser/validation callers by default so
    a model hallucinating one receives an explicit disabled-capability error.
    Prompt/exposure callers should request ``include_disabled=False``.
    """

    return [
        capability.definition_factory()
        for capability in _CAPABILITIES
        if include_disabled or capability.enabled(bridge_settings)
    ]


__all__ = [
    "InternalToolCapability",
    "get_internal_tool_capabilities",
    "get_internal_tool_definitions",
    "get_internal_tool_disabled_message",
    "get_internal_tool_names",
    "is_internal_tool_enabled",
]
