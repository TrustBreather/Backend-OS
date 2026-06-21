"""
UI Computer Use Runtime — Public package init.

Exports the key symbols that API routes and MCP router need to import.
"""
from .errors import UIError
from .models import (
    ActiveWindowCU,
    OCRBlockEx,
    Rect,
    UIBaseResponse,
    UIClickElementRequest,
    UIClickElementResponse,
    UIElementCU,
    UIFocusWindowRequest,
    UIListWindowsRequest,
    UIListWindowsResponse,
    UIObserveRequest,
    UIObserveResponse,
    UIScrollRequest,
    UISnapshotState,
    UITypeTextRequest,
    UITypeTextResponse,
    UIVerifyRequest,
    UIVerifyResponse,
    UIWaitConditionRequest,
    UIWaitConditionResponse,
)
from .perception import build_light_observation, build_observation
from .snapshot_store import SNAPSHOT_STORE, SnapshotStore, new_snapshot_id

__all__ = [
    # Errors
    "UIError",
    # Models
    "Rect",
    "ActiveWindowCU",
    "OCRBlockEx",
    "UIElementCU",
    "UISnapshotState",
    "UIBaseResponse",
    "UIObserveRequest",
    "UIObserveResponse",
    "UIClickElementRequest",
    "UIClickElementResponse",
    "UITypeTextRequest",
    "UITypeTextResponse",
    "UIWaitConditionRequest",
    "UIWaitConditionResponse",
    "UIVerifyRequest",
    "UIVerifyResponse",
    "UIScrollRequest",
    "UIFocusWindowRequest",
    "UIListWindowsRequest",
    "UIListWindowsResponse",
    # Store
    "SNAPSHOT_STORE",
    "SnapshotStore",
    "new_snapshot_id",
    # Perception
    "build_observation",
    "build_light_observation",
]
