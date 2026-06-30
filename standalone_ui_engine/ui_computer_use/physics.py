"""
UI Computer Use Runtime — Physics/topology engine.

Pure-Python helpers for:
- Lempel-Ziv style complexity over binary UI traces
- Katz fractal dimension over 1D walks
- Spectral flatness over simple DFT power spectrum
- Fractional derivative stability monitoring
- Entropy/Levenshtein helpers for autonomous navigation
"""
from __future__ import annotations

import hashlib
import math
from typing import Iterable, List, Optional, Sequence, Tuple

from .models import TopologyProfile, UIElementCU, UISnapshotState


INTERACTIVE_NAV_ROLES = {"menu", "menuitem", "combobox", "tab", "tabitem", "button", "listitem", "link"}
EXPANDABLE_ROLES = {"menu", "menuitem", "combobox", "tab", "tabitem", "toolbar", "pane"}


def _safe_text(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def lz_complexity(bits_str: str) -> int:
    """Lempel-Ziv style incremental dictionary complexity for a binary string."""
    if not bits_str:
        return 0
    dictionary: set[str] = set()
    current = ""
    complexity = 0
    for ch in bits_str:
        current += ch
        if current not in dictionary:
            dictionary.add(current)
            complexity += 1
            current = ""
    if current:
        complexity += 1
    return complexity


def katz_fd(bits_str: str) -> float:
    """Katz fractal dimension for a binary-derived 1D walk."""
    n = len(bits_str)
    if n < 2:
        return 0.0

    y = [0]
    for b in bits_str:
        y.append(y[-1] + (1 if b == "1" else -1))

    path_length = 0.0
    for i in range(1, n + 1):
        path_length += math.hypot(1.0, float(y[i] - y[i - 1]))

    max_distance = 0.0
    for i in range(1, n + 1):
        max_distance = max(max_distance, math.hypot(float(i), float(y[i] - y[0])))

    if max_distance <= 0.0 or path_length <= 0.0:
        return 0.0

    denom = math.log10(float(n)) + math.log10(max_distance / path_length)
    if abs(denom) < 1e-12:
        return 0.0
    return math.log10(float(n)) / denom


def spectral_flatness(bits_str: str) -> float:
    """Geometric mean / arithmetic mean of the DFT power spectrum."""
    n = len(bits_str)
    if n == 0:
        return 0.0

    x = [1.0 if b == "1" else -1.0 for b in bits_str]
    power: List[float] = []

    for k in range(n):
        real = 0.0
        imag = 0.0
        for i, value in enumerate(x):
            angle = -2.0 * math.pi * float(k) * float(i) / float(n)
            real += value * math.cos(angle)
            imag += value * math.sin(angle)
        power.append(real * real + imag * imag)

    arithmetic_mean = sum(power) / float(n)
    if arithmetic_mean <= 0.0:
        return 0.0

    geometric_mean = math.exp(sum(math.log(p + 1e-12) for p in power) / float(n))
    flatness = geometric_mean / arithmetic_mean
    if math.isnan(flatness) or math.isinf(flatness):
        return 0.0
    return max(0.0, min(1.0, flatness))


def element_topology_bits(elements: Sequence[UIElementCU]) -> str:
    """Build a binary trace from enabled/visible/interactive state."""
    bits: List[str] = []
    for element in elements:
        enabled = element.enabled is not False
        visible = element.visible is not False
        interactive = bool(element.actions) or element.role in INTERACTIVE_NAV_ROLES
        bits.append("1" if enabled and visible and interactive else "0")
    return "".join(bits)


def element_structure_signature(elements: Sequence[UIElementCU]) -> str:
    """Stable hash of the UI element structure used for fast comparison."""
    rows: List[str] = []
    for e in elements[:200]:
        rect = e.rect.as_list if e.rect else [None, None, None, None]
        label = (e.name or e.text or e.value or "")[:80]
        rows.append(
            "|".join(
                [
                    e.ref_id or "",
                    e.role or "unknown",
                    label,
                    str(e.enabled),
                    str(e.visible),
                    str(e.focused),
                    str(e.parent_ref_id or ""),
                    str(e.children_count),
                    str(e.z_index or 0),
                    ",".join(str(v) for v in rect),
                ]
            )
        )
    raw = "\n".join(rows)
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()


def compute_topology_profile(elements: Sequence[UIElementCU]) -> TopologyProfile:
    """Generate a topology profile from UI elements."""
    if not elements:
        return TopologyProfile(
            lz_complexity=0.0,
            katz_fractal_dimension=0.0,
            spectral_flatness=0.0,
            signature="",
        )

    bits = element_topology_bits(elements)
    return TopologyProfile(
        lz_complexity=float(lz_complexity(bits)),
        katz_fractal_dimension=float(katz_fd(bits)),
        spectral_flatness=float(spectral_flatness(bits)),
        signature=element_structure_signature(elements),
    )


def get_gl_weights(alpha: float, window_size: int) -> List[float]:
    """Grünwald-Letnikov weights for fractional derivative."""
    if window_size <= 0:
        return []
    weights = [1.0]
    for j in range(1, window_size):
        weights.append(weights[-1] * (1.0 - (alpha + 1.0) / float(j)))
    return weights


class FractionalStabilityMonitor:
    """Small in-memory monitor for UI physical stability."""

    def __init__(self, alpha: float = 0.9, window_size: int = 5, threshold: float = 0.01) -> None:
        self.alpha = alpha
        self.window_size = window_size
        self.threshold = threshold
        self.weights = get_gl_weights(alpha, window_size)
        self.history: List[float] = []
        self.derivative: Optional[float] = None

    def push(self, topology: TopologyProfile) -> None:
        # Combine complexity and spectral flatness so repeated same LZ but changing spectrum still registers.
        value = float(topology.lz_complexity) + float(topology.spectral_flatness)
        self.history.append(value)
        if len(self.history) > max(20, self.window_size * 4):
            self.history.pop(0)
        self.derivative = self.compute_derivative()

    def compute_derivative(self) -> Optional[float]:
        if len(self.history) < len(self.weights) or not self.weights:
            return None
        recent = self.history[-len(self.weights):]
        return float(sum(recent[::-1][i] * self.weights[i] for i in range(len(self.weights))))

    def stability_confidence(self) -> float:
        derivative = self.compute_derivative()
        if derivative is None:
            return 0.0
        # 1 when derivative is 0; approaches 0 as derivative exceeds threshold.
        scale = max(self.threshold, 1e-9)
        return max(0.0, min(1.0, 1.0 - (abs(derivative) / (scale * 2.0))))

    def is_stable(self) -> bool:
        derivative = self.compute_derivative()
        if derivative is None:
            return False
        return abs(derivative) < self.threshold


def compute_boundary_entropy(snapshot: UISnapshotState, ref_id: str) -> float:
    """Estimate how many new UI paths may open from an element."""
    target = next((e for e in snapshot.elements if e.ref_id == ref_id), None)
    if not target:
        return 0.0

    children = [e for e in snapshot.elements if e.parent_ref_id == target.ref_id]
    sibling_count = 0
    if target.parent_ref_id:
        sibling_count = sum(1 for e in snapshot.elements if e.parent_ref_id == target.parent_ref_id)

    role_bonus = 0.0
    if target.role in EXPANDABLE_ROLES:
        role_bonus += 2.0
    if "expand" in target.actions:
        role_bonus += 1.0
    if target.children_count:
        role_bonus += min(float(target.children_count), 5.0) * 0.5

    return float(len(children)) + min(float(sibling_count), 10.0) * 0.1 + role_bonus


def levenshtein_distance(s1: str, s2: str) -> int:
    """Pure-Python Levenshtein distance."""
    if len(s1) < len(s2):
        return levenshtein_distance(s2, s1)
    if not s2:
        return len(s1)

    previous_row = list(range(len(s2) + 1))
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (0 if c1 == c2 else 1)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row
    return previous_row[-1]


def normalized_text_similarity(s1: str, s2: str) -> float:
    """Return similarity in [0, 1]."""
    a = _safe_text(s1)
    b = _safe_text(s2)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if b in a or a in b:
        return 1.0
    denom = max(len(a), len(b), 1)
    return max(0.0, 1.0 - (levenshtein_distance(a, b) / float(denom)))


# Spatial Topology - Spec Stage 6 - Pure geometry spatial relations
def _rect_contains_other(outer, inner):
    if outer is None or inner is None:
        return False
    return (outer.x <= inner.x and outer.y <= inner.y
            and outer.x + outer.width >= inner.x + inner.width
            and outer.y + outer.height >= inner.y + inner.height)


def compute_spatial_topology(elements, max_pairs=200):
    """
    Compute spatial topology graph between UI elements.
    Returns: {nodes, edges [{src,rel,dst}], total_relations}
    Spec Stage 6: contains/left_of/right_of/above/below. Pure geometry, no ML.
    """
    nodes = [e.ref_id for e in elements if e.ref_id]
    edges = []
    checked = 0
    elem_list = list(elements)
    for i, ea in enumerate(elem_list):
        if not ea.rect or not ea.ref_id:
            continue
        for eb in elem_list[i + 1:]:
            if not eb.rect or not eb.ref_id:
                continue
            checked += 1
            if checked > max_pairs:
                break
            ra, rb = ea.rect, eb.rect
            if _rect_contains_other(ra, rb):
                edges.append({"src": ea.ref_id, "rel": "contains", "dst": eb.ref_id})
                continue
            if _rect_contains_other(rb, ra):
                edges.append({"src": eb.ref_id, "rel": "contains", "dst": ea.ref_id})
                continue
            ca_x, ca_y = ra.center
            cb_x, cb_y = rb.center
            dx, dy = cb_x - ca_x, cb_y - ca_y
            if abs(dx) >= abs(dy):
                rel = "left_of" if dx > 0 else "right_of"
            else:
                rel = "above" if dy > 0 else "below"
            edges.append({"src": ea.ref_id, "rel": rel, "dst": eb.ref_id})
        if checked > max_pairs:
            break
    return {"nodes": nodes, "edges": edges[:500], "total_relations": len(edges)}
