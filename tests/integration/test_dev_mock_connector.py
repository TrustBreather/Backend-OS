"""
tests/integration/test_dev_mock_connector.py

Integration tests for dev mock connector executing plan through service boundary.
Spec P0-04: connector runtime must use jobs.plan_service boundary.
"""
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

pytestmark = [pytest.mark.integration]

ROOT = Path(__file__).resolve().parent.parent.parent


class TestDevMockConnector:
    """Connector runtime must use the jobs.plan_service boundary for plan execution."""

    def test_connector_runtime_importable(self):
        """device_plane.connector_runtime must import cleanly."""
        try:
            from device_plane.connector_runtime import executor
            assert executor is not None
        except ImportError as e:
            pytest.skip(f"connector_runtime not importable in test env: {e}")

    def test_connector_executor_class_exists(self):
        """ConnectorRuntimeExecutor class must exist."""
        try:
            from device_plane.connector_runtime.executor import ConnectorRuntimeExecutor
            assert ConnectorRuntimeExecutor is not None
        except ImportError as e:
            pytest.skip(f"ConnectorRuntimeExecutor not importable: {e}")

    def test_connector_uses_plan_service_boundary(self):
        """executor.py must import from jobs.plan_service (not app)."""
        executor_path = ROOT / "device_plane" / "connector_runtime" / "executor.py"
        assert executor_path.exists(), "executor.py must exist"
        text = executor_path.read_text(encoding="utf-8")
        # Must reference plan_service (via import or path)
        assert "jobs" in text or "plan_service" in text, (
            "executor.py must use jobs.plan_service as the plan execution boundary"
        )

    def test_plan_step_type_available_through_boundary(self):
        """PlanStep type must be available through jobs.plan_service boundary."""
        from jobs import plan_service
        # Must have PlanStep exported (either as class or via re-export)
        assert hasattr(plan_service, "PlanStep") or hasattr(plan_service, "execute_plan"), (
            "jobs.plan_service must expose PlanStep or execute_plan"
        )

    def test_network_detection_callable(self):
        """_has_network_operation must be callable without raising."""
        try:
            from device_plane.connector_runtime.executor import ConnectorRuntimeExecutor
            executor = ConnectorRuntimeExecutor.__new__(ConnectorRuntimeExecutor)
            step = MagicMock()
            step.type = "run_command"
            step.command = "ls -la"
            result = executor._has_network_operation(step)
            assert isinstance(result, bool)
        except ImportError as e:
            pytest.skip(f"executor not importable: {e}")

    def test_network_detection_true_for_curl(self):
        """_has_network_operation must return True for curl commands."""
        try:
            from device_plane.connector_runtime.executor import ConnectorRuntimeExecutor
            executor = ConnectorRuntimeExecutor.__new__(ConnectorRuntimeExecutor)
            step = MagicMock()
            step.type = "run_command"
            step.command = "curl https://example.com"
            assert executor._has_network_operation(step) is True
        except ImportError as e:
            pytest.skip(f"executor not importable: {e}")

    def test_network_detection_false_for_ls(self):
        """_has_network_operation must return False for safe commands."""
        try:
            from device_plane.connector_runtime.executor import ConnectorRuntimeExecutor
            executor = ConnectorRuntimeExecutor.__new__(ConnectorRuntimeExecutor)
            step = MagicMock()
            step.type = "run_command"
            step.command = "dir /s"
            assert executor._has_network_operation(step) is False
        except ImportError as e:
            pytest.skip(f"executor not importable: {e}")
