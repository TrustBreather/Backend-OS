"""
UI Computer Use Runtime — Pydantic data models.

All new-generation models live here. Legacy models in api/models.py are
kept untouched for backward compatibility.

Naming: UIElementCU ("Computer Use") to avoid collision with the legacy
        UIElement in api/models.py.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Primitive type aliases
# ---------------------------------------------------------------------------

StatusLiteral = Literal[
    "OK",
    "FAILED",
    "PARTIAL",
    "NEEDS_CONFIRMATION",
    "AMBIGUOUS",
    "TIMEOUT",
]

UIErrorCode = Literal[
    "TARGET_NOT_FOUND",
    "AMBIGUOUS_TARGET",
    "LOW_CONFIDENCE",
    "STALE_SNAPSHOT",
    "WINDOW_NOT_ACTIVE",
    "ACTION_BLOCKED_BY_POLICY",
    "CONFIRMATION_REQUIRED",
    "OCR_UNAVAILABLE",
    "UI_TREE_UNAVAILABLE",
    "SCREENSHOT_UNAVAILABLE",
    "ACTION_TIMEOUT",
    "VERIFY_FAILED",
    "RECOVERY_FAILED",
    "INVALID_INPUT",
    "UNSUPPORTED_PLATFORM",
    "INTERNAL_ERROR",
]

ElementSource = Literal[
    "uia",
    "ocr",
    "ocr_group",
    "window",
    "heuristic",
    "dom",
    "cdp",
    "browser_accessibility",
    "manual",
    # Spec v1: Geometry + OCR + Physics U-DOM sources
    "geometry",
    "topology",
    "physics",
    "probe",
    "system",
    "dynamic",
    "attention",
    "surface",
]

UIRole = Literal[
    "window",
    "button",
    "textbox",
    "checkbox",
    "radio",
    "combobox",
    "list",
    "listitem",
    "menu",
    "menuitem",
    "tab",
    "tabitem",
    "link",
    "label",
    "image",
    "icon",
    "table",
    "cell",
    "row",
    "column",
    "slider",
    "scrollbar",
    "document",
    "pane",
    "toolbar",
    "unknown",
    # Spec v1: Universal GUI Runtime v1 roles
    "text",
    "scroll_region",
    "panel",
    "dialog",
    "popup",
    "canvas_region",
    "geometry_region",
    "surface_region",
    "dynamic_region",
    "loading_region",
    "noise_region",
]

ElementAction = Literal[
    "click",
    "double_click",
    "right_click",
    "type",
    "clear",
    "focus",
    "select",
    "toggle",
    "scroll",
    "drag",
    "draw",
    "mouse_down",
    "mouse_up",
    "move_to",
    "wait",
    "key",
    "hotkey",
    "expand",
    "collapse",
]

RiskHint = Literal["low", "medium", "high", "critical"]
MotionProfile = Literal["instant", "smooth", "careful"]

# ---------------------------------------------------------------------------
# Geometric primitives
# ---------------------------------------------------------------------------


class Rect(BaseModel):
    """Bounding rectangle in [x, y, width, height] format (origin = top-left)."""

    x: int
    y: int
    width: int
    height: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.width // 2, self.y + self.height // 2)

    @property
    def as_list(self) -> List[int]:
        return [self.x, self.y, self.width, self.height]

    @classmethod
    def from_list(cls, lst: List[int]) -> "Rect":
        """Accept [x, y, w, h] list."""
        if len(lst) != 4:
            raise ValueError(f"Rect.from_list requires 4 ints, got {lst!r}")
        return cls(x=lst[0], y=lst[1], width=lst[2], height=lst[3])

    def contains_point(self, x: int, y: int) -> bool:
        return self.x <= x <= self.x + self.width and self.y <= y <= self.y + self.height

    def overlaps(self, other: "Rect") -> bool:
        return not (
            self.x + self.width <= other.x
            or other.x + other.width <= self.x
            or self.y + self.height <= other.y
            or other.y + other.height <= self.y
        )


# ---------------------------------------------------------------------------
# Window model
# ---------------------------------------------------------------------------


class ActiveWindowCU(BaseModel):
    title: Optional[str] = None
    process_name: Optional[str] = None
    pid: Optional[int] = None
    hwnd: Optional[str] = None
    rect: Optional[Rect] = None
    is_active: bool = True
    display_id: Optional[str] = None


class WindowIdentityCU(BaseModel):
    title: Optional[str] = None
    process_name: Optional[str] = None
    pid: Optional[int] = None
    hwnd: Optional[str] = None
    rect: Optional[Rect] = None
    fingerprint: str = ""


class WindowLeaseCU(BaseModel):
    window_lease_id: str
    target: WindowIdentityCU
    created_at: float
    expires_at: float
    verified_active: bool = False


# ---------------------------------------------------------------------------
# OCR block (extended)
# ---------------------------------------------------------------------------


class OCRBlockEx(BaseModel):
    text: str
    conf: float = Field(default=0.0, ge=0.0, le=1.0)
    rect: Optional[Rect] = None
    source: Literal["tesseract", "easyocr", "unknown"] = "unknown"
    lang: Optional[str] = None
    line_index: Optional[int] = None
    block_index: Optional[int] = None
    visible: bool = True
    suspicious: bool = False


# ---------------------------------------------------------------------------
# UI element (v2 / Computer Use edition)
# ---------------------------------------------------------------------------


class UIElementCU(BaseModel):
    ref_id: str = ""
    role: UIRole = "unknown"
    name: Optional[str] = None
    text: Optional[str] = None
    value: Optional[str] = None
    description: Optional[str] = None

    rect: Optional[Rect] = None
    center: Optional[List[int]] = None

    enabled: Optional[bool] = None
    visible: Optional[bool] = None
    focused: Optional[bool] = None
    selected: Optional[bool] = None
    checked: Optional[bool] = None

    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    source: List[ElementSource] = Field(default_factory=list)

    control_id: Optional[str] = None
    automation_id: Optional[str] = None
    class_name: Optional[str] = None
    hwnd: Optional[str] = None

    parent_ref_id: Optional[str] = None
    children_count: int = 0
    z_index: Optional[int] = None

    nearby_text: List[str] = Field(default_factory=list)
    actions: List[ElementAction] = Field(default_factory=list)

    risk_hint: RiskHint = "low"
    is_sensitive: bool = False
    is_destructive: bool = False

    raw: Dict[str, Any] = Field(default_factory=dict)

    stable_id: Optional[str] = None
    attention_score: float = Field(default=0.0, ge=0.0, le=1.0)
    is_dynamic: bool = False
    dynamic_kind: Optional[Literal["dynamic", "loading", "noise"]] = None
    detail_level: Optional[Literal["overview", "summary", "normal", "detailed", "full", "debug"]] = None

    # ------------------------------------------------------------------
    # Computed helpers
    # ------------------------------------------------------------------

    def get_center(self) -> Optional[tuple[int, int]]:
        if self.center and len(self.center) == 2:
            return (self.center[0], self.center[1])
        if self.rect:
            return self.rect.center
        return None

    def display_label(self) -> str:
        return self.name or self.text or self.value or self.ref_id


# ---------------------------------------------------------------------------
# Snapshot state
# ---------------------------------------------------------------------------


class TopologyProfile(BaseModel):
    """Topology/physics profile derived from a UI element tree."""

    lz_complexity: float = 0.0
    katz_fractal_dimension: float = 0.0
    spectral_flatness: float = 0.0
    signature: str = Field(default="", description="Fast hash of UI structure for quick comparisons")

    # Spec Stage 6: Spatial topology graph
    spatial_graph: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Spatial topology graph nodes+edges"
    )


class UISnapshotState(BaseModel):
    snapshot_id: str
    job_id: str
    created_at: float
    mode: Literal["desktop", "window", "region", "active_window"] = "desktop"
    origin: List[int] = Field(default_factory=lambda: [0, 0])
    active_window: Optional[ActiveWindowCU] = None
    window_lease_id: Optional[str] = None
    window_target: Optional[WindowIdentityCU] = None
    window_fingerprint: Optional[str] = None

    screenshot_artifact_id: Optional[str] = None
    annotated_artifact_id: Optional[str] = None

    ocr_text: Optional[str] = None
    ocr_blocks: List[OCRBlockEx] = Field(default_factory=list)
    elements: List[UIElementCU] = Field(default_factory=list)

    screen_summary: str = ""
    warnings: List[str] = Field(default_factory=list)
    metrics: Dict[str, Any] = Field(default_factory=dict)
    attention_tree: Optional[Dict[str, Any]] = None
    focus_ref_id: Optional[str] = None
    detail_level: Literal["overview", "summary", "normal", "detailed", "full", "debug"] = "normal"

    topology: Optional[TopologyProfile] = None
    fractional_derivative: Optional[float] = None
    stability_confidence: float = Field(default=0.0, ge=0.0, le=1.0)

    def signature(self) -> str:
        """Deterministic hash of visible element state for change detection."""
        payload = []
        for e in self.elements[:150]:
            payload.append(
                [
                    e.role,
                    e.name or "",
                    e.text or "",
                    e.rect.x if e.rect else None,
                    e.rect.y if e.rect else None,
                    e.enabled,
                    e.focused,
                ]
            )
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Base response
# ---------------------------------------------------------------------------


class UIBaseResponse(BaseModel):
    status: StatusLiteral
    summary: str
    job_id: Optional[str] = None
    error_code: Optional[UIErrorCode] = None
    suggested_next: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Observe
# ---------------------------------------------------------------------------


class UIObserveRequest(BaseModel):
    job_id: str
    mode: Literal["desktop", "active_window", "window", "region"] = "active_window"

    window_title: Optional[str] = None
    process_name: Optional[str] = None
    window_lease_id: Optional[str] = None
    require_target_window: bool = True

    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None

    include_ocr: bool = True
    include_ui_tree: bool = True
    include_screenshot_artifact: bool = True
    include_annotated_artifact: bool = False
    include_browser_dom: bool = False
    focus_ref_id: Optional[str] = None
    detail_level: Literal["overview", "summary", "normal", "detailed", "full", "debug"] = "normal"
    token_budget: Optional[int] = Field(default=None, ge=1000, le=100000)

    # Spec v1: Universal GUI Runtime v1 fields
    include_geometry: bool = True    # Geometry parser (classical CV, no ML)
    include_topology: bool = True    # Topology graph (spatial relations)
    include_physics: bool = True     # Physics stability profile

    perception_mode: Literal[
        "auto",
        "uia_first",
        "geometry_first",
        "strict_geometry",
        "passive_only"
    ] = "auto"

    allow_probe: bool = False        # Safe probe (hover/focus/scroll)
    probe_level: int = Field(default=0, ge=0, le=3)  # 0=passive, 1=hover, 2=focus, 3=scroll
    max_probe_candidates: int = 20

    ocr_min_confidence: float = Field(default=0.45, ge=0.0, le=1.0)

    text_only: bool = True
    max_elements: int = Field(default=120, ge=1, le=1000)
    max_ocr_blocks: int = Field(default=500, ge=1, le=3000)
    ocr_lang: str = "eng+vie"
    ocr_backend: Literal["tesseract", "easyocr", "auto"] = "tesseract"

    interactive_only: bool = True
    min_confidence: float = Field(default=0.15, ge=0.0, le=1.0)

    summarize: bool = True
    include_raw: bool = False



class UIObserveResponse(UIBaseResponse):
    snapshot_id: Optional[str] = None
    active_window: Optional[ActiveWindowCU] = None
    window_lease_id: Optional[str] = None
    window_target: Optional[WindowIdentityCU] = None
    window_fingerprint: Optional[str] = None
    screen_summary: str = ""
    elements: List[UIElementCU] = Field(default_factory=list)

    element_count: int = 0
    ocr_block_count: int = 0

    screenshot_artifact_id: Optional[str] = None
    annotated_artifact_id: Optional[str] = None

    metrics: Dict[str, Any] = Field(default_factory=dict)
    attention_tree: Optional[Dict[str, Any]] = None
    focus_ref_id: Optional[str] = None
    detail_level: Literal["overview", "summary", "normal", "detailed", "full", "debug"] = "normal"

    topology: Optional[TopologyProfile] = None
    fractional_derivative: Optional[float] = None
    stability_confidence: float = 0.0


# ---------------------------------------------------------------------------
# Find element
# ---------------------------------------------------------------------------

class UIFindElementRequest(BaseModel):
    job_id: str
    snapshot_id: str
    text: Optional[str] = None
    role: Optional[str] = None
    name: Optional[str] = None

class UIFindElementResponse(UIBaseResponse):
    snapshot_id: str = ""
    matches_count: int = 0
    target: Optional[UIElementCU] = None
    candidates: List[Dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Click element
# ---------------------------------------------------------------------------


class UIClickElementRequest(BaseModel):
    job_id: str
    snapshot_id: str
    ref_id: str

    button: Literal["left", "right", "middle"] = "left"
    click_type: Literal["single", "double"] = "single"

    dry_run: bool = False
    require_active_window: bool = True
    window_lease_id: Optional[str] = None
    require_target_window: bool = True
    require_visible: bool = True
    require_enabled: bool = True
    min_confidence: float = Field(default=0.4, ge=0.0, le=1.0)

    verify: bool = True
    verify_mode: Literal["auto", "screen_changed", "focus_changed", "none"] = "auto"
    wait_after_ms: int = Field(default=250, ge=0, le=5000)

    confirmation_token: Optional[str] = None
    rx: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    ry: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    motion_profile: MotionProfile = "smooth"
    move_duration_ms: int = Field(default=120, ge=0, le=2000)
    settle_ms: int = Field(default=60, ge=0, le=2000)


class UIClickElementResponse(UIBaseResponse):
    snapshot_id: str = ""
    ref_id: str = ""
    clicked: bool = False
    dry_run: bool = False
    x: Optional[int] = None
    y: Optional[int] = None
    target: Optional[UIElementCU] = None
    verification: Dict[str, Any] = Field(default_factory=dict)
    next_snapshot_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Type text
# ---------------------------------------------------------------------------


class UITypeTextRequest(BaseModel):
    job_id: str

    text: str
    strategy: Literal["clipboard_paste", "keystroke_simulation"] = "clipboard_paste"

    snapshot_id: Optional[str] = None
    ref_id: Optional[str] = None

    clear_before_type: bool = False
    press_enter_after: bool = False

    is_sensitive: bool = False
    redact_in_logs: bool = True

    delay_ms: int = Field(default=20, ge=0, le=1000)
    window_title: Optional[str] = None
    window_lease_id: Optional[str] = None
    require_target_window: bool = True

    verify: bool = True
    expected_text: Optional[str] = None
    wait_after_ms: int = Field(default=250, ge=0, le=5000)


class UITypeTextResponse(UIBaseResponse):
    typed: bool = False
    strategy: str = "clipboard_paste"
    chars_count: int = 0
    target_ref_id: Optional[str] = None
    verification: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Wait condition
# ---------------------------------------------------------------------------

WaitConditionLiteral = Literal[
    "text_appears",
    "text_disappears",
    "element_appears",
    "element_disappears",
    "window_active",
    "window_closed",
    "ui_stable",
    "screen_changed",
    "focus_changed",
    "ui_physical_stable",
]


class UIWaitConditionRequest(BaseModel):
    job_id: str

    condition: WaitConditionLiteral

    text: Optional[str] = None
    ref_id: Optional[str] = None
    snapshot_id: Optional[str] = None
    window_title: Optional[str] = None

    mode: Literal["desktop", "active_window", "window", "region"] = "active_window"
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None

    timeout_ms: int = Field(default=10000, ge=100, le=120000)
    poll_interval_ms: int = Field(default=500, ge=100, le=5000)
    backoff: bool = True

    ocr_lang: str = "eng+vie"
    ocr_backend: Literal["tesseract", "easyocr", "auto"] = "tesseract"
    confidence_threshold: float = Field(default=0.75, ge=0.0, le=1.0)


class UIWaitConditionResponse(UIBaseResponse):
    matched: bool = False
    condition: str = ""
    elapsed_ms: int = 0
    attempts: int = 0
    snapshot_id: Optional[str] = None
    matches: List[UIElementCU] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------

VerifyModeLiteral = Literal[
    "text_present",
    "text_absent",
    "element_present",
    "element_absent",
    "screen_changed",
    "focus_on_element",
    "window_active",
    "input_contains",
    "custom",
]


class UIVerifyRequest(BaseModel):
    job_id: str

    mode: VerifyModeLiteral

    snapshot_id_before: Optional[str] = None
    snapshot_id_after: Optional[str] = None

    text: Optional[str] = None
    ref_id: Optional[str] = None
    window_title: Optional[str] = None

    confidence_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    create_new_snapshot: bool = True


class UIVerifyResponse(UIBaseResponse):
    passed: bool = False
    matched: bool = False
    mode: str = ""
    confidence: float = 0.0
    evidence: Dict[str, Any] = Field(default_factory=dict)
    snapshot_id: Optional[str] = None


class UISeekRequest(BaseModel):
    job_id: str
    target_text: str
    max_actions: int = Field(default=5, ge=1, le=20)
    temperature: float = Field(default=0.5, ge=0.1, le=2.0)
    mode: Literal["entropy", "greedy"] = "entropy"
    require_final_snapshot: bool = True


class UISeekResponse(UIBaseResponse):
    path_taken: List[str] = Field(default_factory=list)
    final_snapshot_id: Optional[str] = None
    target_found: bool = False
    actions_performed: int = 0
    target_ref_id: Optional[str] = None


class UIHealRequest(BaseModel):
    job_id: str
    snapshot_id: str
    max_attempts: int = Field(default=3, ge=1, le=5)
    auto_close: bool = True


class UIHealResponse(UIBaseResponse):
    healed: bool = False
    anomaly_type: Literal["popup", "error_dialog", "ads", "unknown", "none"] = "none"
    action_taken: Optional[str] = None
    new_snapshot_id: Optional[str] = None


# ---------------------------------------------------------------------------
# Scroll
# ---------------------------------------------------------------------------


class UIScrollRequest(BaseModel):
    job_id: str
    snapshot_id: Optional[str] = None
    ref_id: Optional[str] = None
    window_lease_id: Optional[str] = None
    require_target_window: bool = True

    direction: Literal["up", "down", "left", "right"] = "down"
    amount: int = Field(default=5, ge=1, le=50)

    x: Optional[int] = None
    y: Optional[int] = None
    motion_profile: MotionProfile = "smooth"
    move_duration_ms: int = Field(default=100, ge=0, le=2000)
    settle_ms: int = Field(default=40, ge=0, le=2000)

    verify: bool = True


# ---------------------------------------------------------------------------
# Focus window
# ---------------------------------------------------------------------------


class UIFocusWindowRequest(BaseModel):
    job_id: str
    window_title: Optional[str] = None
    process_name: Optional[str] = None
    hwnd: Optional[str] = None


class UIFocusWindowResponse(UIBaseResponse):
    window_lease_id: Optional[str] = None
    window_target: Optional[WindowIdentityCU] = None
    verified_active: bool = False


# ---------------------------------------------------------------------------
# List windows
# ---------------------------------------------------------------------------


class UIListWindowsRequest(BaseModel):
    job_id: str
    include_hidden: bool = False
    include_minimized: bool = True


class UIListWindowsResponse(UIBaseResponse):
    windows: List[ActiveWindowCU] = Field(default_factory=list)
    count: int = 0


# ---------------------------------------------------------------------------
# Surface actions and atomic action chain
# ---------------------------------------------------------------------------


class RelativePoint(BaseModel):
    rx: float = Field(ge=0.0, le=1.0)
    ry: float = Field(ge=0.0, le=1.0)


class SurfaceActionTarget(BaseModel):
    snapshot_id: str
    ref_id: str
    point: Optional[RelativePoint] = None


class UIDragWithinRequest(BaseModel):
    job_id: str
    snapshot_id: str
    ref_id: str
    window_lease_id: Optional[str] = None
    require_target_window: bool = True
    from_rx: float = Field(ge=0.0, le=1.0)
    from_ry: float = Field(ge=0.0, le=1.0)
    to_rx: float = Field(ge=0.0, le=1.0)
    to_ry: float = Field(ge=0.0, le=1.0)
    button: Literal["left", "right", "middle"] = "left"
    duration_ms: int = Field(default=250, ge=0, le=10000)
    motion_profile: MotionProfile = "smooth"
    move_duration_ms: int = Field(default=140, ge=0, le=2000)
    settle_ms: int = Field(default=60, ge=0, le=2000)
    dry_run: bool = False
    verify: bool = True
    wait_after_ms: int = Field(default=250, ge=0, le=5000)
    confirmation_token: Optional[str] = None


class UIDrawLineRequest(BaseModel):
    job_id: str
    snapshot_id: str
    ref_id: str
    window_lease_id: Optional[str] = None
    require_target_window: bool = True
    from_rx: float = Field(ge=0.0, le=1.0)
    from_ry: float = Field(ge=0.0, le=1.0)
    to_rx: float = Field(ge=0.0, le=1.0)
    to_ry: float = Field(ge=0.0, le=1.0)
    duration_ms: int = Field(default=250, ge=0, le=10000)
    motion_profile: MotionProfile = "smooth"
    move_duration_ms: int = Field(default=140, ge=0, le=2000)
    settle_ms: int = Field(default=60, ge=0, le=2000)
    dry_run: bool = False
    verify: bool = True
    wait_after_ms: int = Field(default=250, ge=0, le=5000)
    confirmation_token: Optional[str] = None


ActionChainOp = Literal[
    "move_to",
    "mouse_down",
    "mouse_up",
    "click",
    "double_click",
    "right_click",
    "wait",
    "key",
    "hotkey",
]


class UIActionChainStep(BaseModel):
    op: ActionChainOp
    ref_id: Optional[str] = None
    rx: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    ry: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    button: Literal["left", "right", "middle"] = "left"
    duration_ms: int = Field(default=0, ge=0, le=10000)
    move_duration_ms: Optional[int] = Field(default=None, ge=0, le=2000)
    settle_ms: Optional[int] = Field(default=None, ge=0, le=2000)
    wait_ms: int = Field(default=0, ge=0, le=120000)
    key: Optional[str] = None
    keys: List[str] = Field(default_factory=list)


class UIActionChainRequest(BaseModel):
    job_id: str
    snapshot_id: str
    steps: List[UIActionChainStep] = Field(min_length=1, max_length=100)
    window_lease_id: Optional[str] = None
    require_target_window: bool = True
    dry_run: bool = False
    verify: bool = True
    timeout_ms: int = Field(default=30000, ge=100, le=120000)
    wait_after_ms: int = Field(default=250, ge=0, le=5000)
    motion_profile: MotionProfile = "smooth"
    default_move_duration_ms: int = Field(default=140, ge=0, le=2000)
    settle_ms: int = Field(default=60, ge=0, le=2000)
    confirmation_token: Optional[str] = None


class UISurfaceActionResponse(UIBaseResponse):
    snapshot_id: str = ""
    ref_id: str = ""
    executed: bool = False
    dry_run: bool = False
    from_xy: Optional[List[int]] = None
    to_xy: Optional[List[int]] = None
    target: Optional[UIElementCU] = None
    verification: Dict[str, Any] = Field(default_factory=dict)
    next_snapshot_id: Optional[str] = None


class UIActionChainResponse(UIBaseResponse):
    snapshot_id: str = ""
    executed: bool = False
    dry_run: bool = False
    steps_total: int = 0
    steps_executed: int = 0
    trace: List[Dict[str, Any]] = Field(default_factory=list)
    verification: Dict[str, Any] = Field(default_factory=dict)
    next_snapshot_id: Optional[str] = None
