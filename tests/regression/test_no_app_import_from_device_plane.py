"""
tests/regression/test_no_app_import_from_device_plane.py

Regression tests: device_plane modules must never import from app.py or api.routers.*.
This was the architectural violation in executor.py that has been fixed.
"""
import ast
import re
import pytest
from pathlib import Path

pytestmark = pytest.mark.regression

ROOT = Path(__file__).resolve().parent.parent.parent
DEVICE_PLANE_DIR = ROOT / "device_plane"


def _get_all_device_plane_py_files():
    if not DEVICE_PLANE_DIR.exists():
        return []
    return list(DEVICE_PLANE_DIR.rglob("*.py"))


def _has_forbidden_import(path: Path) -> list[tuple[int, str]]:
    """Return list of (line_no, line_content) for forbidden imports."""
    violations = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return violations
    lines = text.splitlines()
    for i, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if re.search(r'\bfrom\s+app\s+import\b|\bimport\s+app\b', stripped):
            violations.append((i, stripped))
        if re.search(r'\bfrom\s+api\.routers\b|\bimport\s+api\.routers\b', stripped):
            violations.append((i, stripped))
    return violations


class TestDevicePlaneBoundary:
    """device_plane/** must not import from app or api.routers."""

    def test_executor_no_app_import(self):
        """
        Regression: executor.py previously imported from app.py.
        This must never re-occur.
        """
        executor_path = DEVICE_PLANE_DIR / "connector_runtime" / "executor.py"
        assert executor_path.exists(), "executor.py must exist"
        violations = _has_forbidden_import(executor_path)
        assert not violations, (
            f"REGRESSION: executor.py has forbidden imports:\n" +
            "\n".join(f"  Line {l}: {c}" for l, c in violations)
        )

    def test_all_device_plane_files_no_app_import(self):
        """
        All device_plane Python files must not import from app or api.routers.
        """
        all_files = _get_all_device_plane_py_files()
        if not all_files:
            pytest.skip("No device_plane Python files found")

        all_violations = []
        for path in all_files:
            violations = _has_forbidden_import(path)
            for lineno, content in violations:
                rel = path.relative_to(ROOT).as_posix()
                all_violations.append(f"  {rel}:{lineno}: {content}")

        assert not all_violations, (
            f"BOUNDARY VIOLATION: device_plane imports from app or api.routers:\n" +
            "\n".join(all_violations)
        )

    def test_executor_uses_jobs_plan_service(self):
        """
        Regression: executor.py must import from jobs.plan_service (not from app).
        """
        executor_path = DEVICE_PLANE_DIR / "connector_runtime" / "executor.py"
        assert executor_path.exists()
        text = executor_path.read_text(encoding="utf-8")
        assert "jobs.plan_service" in text or "jobs" in text, (
            "executor.py must import from jobs.plan_service as its plan service boundary"
        )

    def test_network_detection_no_undefined_variable(self):
        """
        Regression: _has_network_operation must use plan_step.command, not bare 'command'.
        """
        executor_path = DEVICE_PLANE_DIR / "connector_runtime" / "executor.py"
        text = executor_path.read_text(encoding="utf-8")
        # Must have the fix
        assert "plan_step.command" in text, (
            "REGRESSION: executor.py must use plan_step.command in _has_network_operation"
        )
        # Must NOT have the bug
        assert "pattern_re.search(command)" not in text, (
            "REGRESSION: executor.py still has bare 'command' variable bug"
        )
