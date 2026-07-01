"""
jobs/plan_service.py

Public service layer for plan execution.

This module is the ONLY allowed import path for plan execution logic
from device_plane, connectors, and any module outside api/routers.

Contract:
  - Connector runtime may import: api.models, jobs.plan_service
  - Routers may import: jobs.plan_service
  - NOBODY may import execute_plan from app.py
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, TYPE_CHECKING

logger = logging.getLogger(__name__)

# Re-export model types so connector_runtime only needs to import from here
from api.models import (
    PlanStep,
    PlanExecuteRequest,
    PlanExecuteResponse,
    PlanStepResult,
    CaptureSettings,
    ChangedInfo,
    RunCommandRequest,
    FsWriteRequest,
    FsReadRequest,
    FsListRequest,
)


def execute_plan(
    req: PlanExecuteRequest,
    *,
    request: Any = None,
) -> PlanExecuteResponse:
    """
    Execute a plan of steps sequentially.

    This is the canonical plan execution entry point.
    Both api/routers/jobs.py and device_plane/connector_runtime/executor.py
    must call this function rather than implementing their own logic.

    Args:
        req: PlanExecuteRequest containing job_id, plan steps and settings.
        request: Optional FastAPI Request object (for URL generation in large-response
                 offloading). May be None when called from connector runtime.

    Returns:
        PlanExecuteResponse

    This function delegates to the router-level execute_plan which has the full
    implementation. This avoids circular imports: router imports plan_service,
    connector_runtime imports plan_service, plan_service calls router via late import.
    """
    from api.routers.jobs import execute_plan as _router_execute_plan
    return _router_execute_plan(req, request)  # type: ignore[arg-type]


__all__ = [
    "execute_plan",
    "PlanStep",
    "PlanExecuteRequest",
    "PlanExecuteResponse",
    "PlanStepResult",
    "CaptureSettings",
    "ChangedInfo",
    "RunCommandRequest",
    "FsWriteRequest",
    "FsReadRequest",
    "FsListRequest",
]
