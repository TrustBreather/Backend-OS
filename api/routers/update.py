"""Local, authenticated artifact update endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from api.deps import auth_dep
from backend_update_manager import UpdateError, apply_update, check_update, update_error_payload


router = APIRouter(tags=["Updates"])


def _require_local_request(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise HTTPException(status_code=403, detail="BackendOS updates are local-only.")


def _raise_update_error(error: UpdateError) -> None:
    status_code = 409 if error.code in {
        "UPDATE_REPOSITORY_DIRTY",
        "UPDATE_PACKAGED_ONLY",
        "UPDATE_SHUTDOWN_UNAVAILABLE",
    } else 503
    raise HTTPException(status_code=status_code, detail=update_error_payload(error)) from error


@router.get("/v1/update/check", dependencies=[Depends(auth_dep)])
def update_check(request: Request):
    """Refresh the dedicated artifact checkout and report whether EXE bytes differ."""

    _require_local_request(request)
    try:
        return check_update()
    except UpdateError as error:
        _raise_update_error(error)


@router.post("/v1/update/apply", dependencies=[Depends(auth_dep)])
def update_apply(request: Request):
    """Stage a verified candidate and schedule a graceful helper-driven swap."""

    _require_local_request(request)
    try:
        return apply_update()
    except UpdateError as error:
        _raise_update_error(error)
