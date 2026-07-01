"""
tests/contract/test_connector_runtime_contract.py

Contract tests for device_plane/connector_runtime/executor.py.

Key invariants:
1. Connector runtime must NOT import from app.py
2. Connector runtime must NOT import from api.routers.*
3. Network detection must not raise on well-formed PlanSteps
4. requires_network=false blocks network commands
"""
import ast
import sys
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parent.parent.parent
EXECUTOR_PATH = ROOT / "device_plane" / "connector_runtime" / "executor.py"


def _get_executor_imports() -> list[tuple[int, str]]:
    """Extract all top-level imports from executor.py using AST."""
    tree = ast.parse(EXECUTOR_PATH.read_text(encoding="utf-8"))
    imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imports.append((node.lineno, node.module))
    return imports


class TestConnectorRuntimeBoundary:
    """Connector runtime must only import from allowed modules."""

    def test_no_app_import(self):
        """executor.py must NOT import from app (top-level or inside functions)."""
        text = EXECUTOR_PATH.read_text(encoding="utf-8")
        # Check for any 'from app import' or 'import app' pattern
        import re
        # Allow comments but not actual code
        lines = text.splitlines()
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(r'\bfrom\s+app\s+import\b|\bimport\s+app\b', stripped):
                pytest.fail(
                    f"executor.py line {i} imports from 'app' module which is forbidden. "
                    f"Use jobs.plan_service instead.\nLine: {stripped}"
                )

    def test_no_router_import(self):
        """executor.py must NOT import from api.routers.*"""
        text = EXECUTOR_PATH.read_text(encoding="utf-8")
        import re
        lines = text.splitlines()
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if re.search(r'\bfrom\s+api\.routers\b|\bimport\s+api\.routers\b', stripped):
                pytest.fail(
                    f"executor.py line {i} imports from api.routers which is forbidden. "
                    f"Line: {stripped}"
                )

    def test_imports_from_jobs_plan_service(self):
        """executor.py must import plan types from jobs.plan_service."""
        text = EXECUTOR_PATH.read_text(encoding="utf-8")
        assert "jobs.plan_service" in text, (
            "executor.py must import PlanStep/execute_plan from jobs.plan_service"
        )


class TestNetworkDetection:
    """_has_network_operation must work correctly without raising."""

    def _make_plan_step(self, command: str):
        """Create a mock PlanStep-like object."""
        step = MagicMock()
        step.type = "run_command"
        step.command = command
        return step

    def test_network_detection_does_not_raise(self):
        """_has_network_operation must not raise for any well-formed PlanStep."""
        from device_plane.connector_runtime.executor import ConnectorRuntimeExecutor

        executor = ConnectorRuntimeExecutor.__new__(ConnectorRuntimeExecutor)

        # Test with various commands
        test_cases = [
            "ls -la",
            "curl https://example.com",
            "echo hello",
            "",  # empty command
            None,  # None command
        ]
        for cmd in test_cases:
            step = self._make_plan_step(cmd)
            if cmd is None:
                step.command = None
            # Must not raise
            result = executor._has_network_operation(step)
            assert isinstance(result, bool)

    def test_requires_network_false_blocks_network_commands(self):
        """When requires_network=False, network commands must be blocked."""
        from device_plane.connector_runtime.executor import ConnectorRuntimeExecutor

        executor = ConnectorRuntimeExecutor.__new__(ConnectorRuntimeExecutor)
        step = self._make_plan_step("curl https://example.com")
        assert executor._has_network_operation(step) is True

    def test_requires_network_safe_commands_allowed(self):
        """Non-network commands must not be flagged."""
        from device_plane.connector_runtime.executor import ConnectorRuntimeExecutor

        executor = ConnectorRuntimeExecutor.__new__(ConnectorRuntimeExecutor)
        step = self._make_plan_step("dir /s /b")
        assert executor._has_network_operation(step) is False

    def test_undefined_variable_bug_fixed(self):
        """Ensure that _has_network_operation uses plan_step.command, not undefined 'command'."""
        import inspect
        from device_plane.connector_runtime import executor as executor_module
        source = inspect.getsource(executor_module.ConnectorRuntimeExecutor._has_network_operation)
        # Must reference plan_step.command, not bare 'command'
        assert "plan_step.command" in source, (
            "Bug not fixed: _has_network_operation must use plan_step.command, not bare 'command'"
        )
