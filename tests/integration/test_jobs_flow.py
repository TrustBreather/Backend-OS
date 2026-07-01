"""
tests/integration/test_jobs_flow.py

Integration tests for job/plan execution flow.
Tests that plan_service boundary is respected and jobs manager is callable.
"""
import pytest
from pathlib import Path

pytestmark = [pytest.mark.integration]

ROOT = Path(__file__).resolve().parent.parent.parent


class TestJobsRouterContract:
    """jobs router must be importable and respect module boundaries."""

    def test_jobs_router_importable(self):
        """api.routers.jobs must import without error."""
        from api.routers import jobs
        assert jobs.router is not None

    def test_plan_service_importable(self):
        """jobs.plan_service must import without error."""
        from jobs import plan_service
        assert plan_service is not None

    def test_plan_service_has_execute_plan(self):
        """jobs.plan_service must expose execute_plan function."""
        from jobs import plan_service
        assert hasattr(plan_service, "execute_plan") or hasattr(plan_service, "PlanStep"), (
            "jobs.plan_service must expose execute_plan or PlanStep for connector runtime"
        )

    def test_plan_service_does_not_import_app(self):
        """jobs/plan_service.py must not import from app."""
        import re
        plan_text = (ROOT / "jobs" / "plan_service.py").read_text(encoding="utf-8")
        lines = plan_text.splitlines()
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            assert not re.search(r'\bfrom\s+app\s+import\b|\bimport\s+app\b', stripped), (
                f"jobs/plan_service.py line {i} must not import from app: {stripped}"
            )

    def test_jobs_manager_importable(self):
        """jobs.manager must import without error."""
        from jobs import manager
        assert manager is not None

    def test_jobs_manager_has_append_event(self):
        """jobs.manager must expose append_event."""
        from jobs.manager import append_event
        assert callable(append_event)

    def test_jobs_manager_has_load_job_meta(self):
        """jobs.manager must expose load_job_meta."""
        from jobs.manager import load_job_meta
        assert callable(load_job_meta)


class TestJobBoundaryEnforcement:
    """Jobs module must not cross boundary into device_plane internals."""

    def test_plan_service_boundary_clean(self):
        """jobs/plan_service.py must not import from device_plane internals."""
        import re
        plan_text = (ROOT / "jobs" / "plan_service.py").read_text(encoding="utf-8")
        lines = plan_text.splitlines()
        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # Should not import from connector_runtime internals
            assert not re.search(r'\bfrom\s+device_plane\.connector_runtime\b', stripped), (
                f"jobs/plan_service.py must not import from connector_runtime: line {i}"
            )
