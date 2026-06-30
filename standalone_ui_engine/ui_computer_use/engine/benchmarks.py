"""Benchmark scenario descriptors for UI Control Engine reliability tests."""
from __future__ import annotations

from typing import Dict, List

from .models import UIBenchmarkResult

BASIC_ENGINE_SCENARIOS: List[str] = [
    "notepad_open_type_save_dialog",
    "file_explorer_navigate_folder",
    "browser_click_menu_item",
    "browser_form_fill",
    "popup_close_then_continue",
    "ambiguous_target_detection",
    "stale_snapshot_recovery",
    "ocr_unavailable_fallback",
]


def summarize_benchmark_results(results: List[UIBenchmarkResult]) -> Dict[str, float]:
    if not results:
        return {"scenario_count": 0.0, "avg_success_rate": 0.0, "avg_latency_ms": 0.0}
    return {
        "scenario_count": float(len(results)),
        "avg_success_rate": sum(item.success_rate for item in results) / float(len(results)),
        "avg_latency_ms": sum(item.avg_latency_ms for item in results) / float(len(results)),
    }
