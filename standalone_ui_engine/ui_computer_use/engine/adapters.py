"""Generalized UI backend adapter contract for UI Control Engine."""
from __future__ import annotations

from typing import List, Optional, Protocol

from ui_computer_use_contract.ui_models import UISnapshotState

from .models import ExecutionResult, UIActionCandidate, UIEngineBudget, UIEngineGoal


class UIBackendAdapter(Protocol):
    name: str
    priority: int

    def can_handle(self, snapshot: Optional[UISnapshotState], goal: Optional[UIEngineGoal]) -> bool: ...
    def observe(self, job_id: str, tier: str, budget: UIEngineBudget) -> UISnapshotState: ...
    def find_candidates(self, snapshot: UISnapshotState, goal: UIEngineGoal) -> List[UIActionCandidate]: ...
    def execute(self, candidate: UIActionCandidate, budget: UIEngineBudget) -> ExecutionResult: ...
    def verify(self, before: UISnapshotState, after: UISnapshotState, candidate: UIActionCandidate, goal: UIEngineGoal) -> dict: ...


class AdapterDescriptor:
    def __init__(self, name: str, priority: int) -> None:
        self.name = name
        self.priority = priority

    def can_handle(self, snapshot: Optional[UISnapshotState], goal: Optional[UIEngineGoal]) -> bool:
        return True


class WindowsUIAAdapter(AdapterDescriptor):
    def __init__(self) -> None:
        super().__init__("windows_uia", 80)


class OCRAdapter(AdapterDescriptor):
    def __init__(self) -> None:
        super().__init__("ocr", 60)


class BrowserDOMAdapter(AdapterDescriptor):
    def __init__(self) -> None:
        super().__init__("browser_dom", 70)


class CoordinateAdapter(AdapterDescriptor):
    def __init__(self) -> None:
        super().__init__("coordinate", 40)


class KeyboardAdapter(AdapterDescriptor):
    def __init__(self) -> None:
        super().__init__("keyboard", 45)


class ScrollAdapter(AdapterDescriptor):
    def __init__(self) -> None:
        super().__init__("scroll", 35)


class TerminalAdapter(AdapterDescriptor):
    def __init__(self) -> None:
        super().__init__("terminal", 30)


BUILTIN_ADAPTERS = [WindowsUIAAdapter(), OCRAdapter(), BrowserDOMAdapter(), CoordinateAdapter(), KeyboardAdapter(), ScrollAdapter(), TerminalAdapter()]


def rank_adapters(snapshot: Optional[UISnapshotState], goal: Optional[UIEngineGoal], failure_history_penalty: Optional[dict[str, float]] = None) -> List[AdapterDescriptor]:
    penalties = failure_history_penalty or {}
    ranked = []
    for adapter in BUILTIN_ADAPTERS:
        can_handle_bonus = 20 if adapter.can_handle(snapshot, goal) else -100
        source_confidence = 0
        if snapshot is not None:
            if adapter.name == "windows_uia" and snapshot.metrics.get("uia_elements", 0):
                source_confidence += 10
            if adapter.name == "ocr" and snapshot.metrics.get("ocr_blocks", 0):
                source_confidence += 8
            if adapter.name == "browser_dom" and snapshot.metrics.get("dom_elements", 0):
                source_confidence += 12
        ranked.append((adapter.priority + can_handle_bonus + source_confidence - penalties.get(adapter.name, 0.0), adapter))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [adapter for _, adapter in ranked]
