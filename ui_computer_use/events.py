"""
UI Computer Use Runtime — Event logging helper.

Thin wrapper around jobs.manager.append_event so callers don't
need to import from the jobs package directly.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


def append_ui_event(job_id: str, event_type: str, **kwargs: Any) -> None:
    """
    Append a structured UI event to the job event log.

    Parameters
    ----------
    job_id:     The job context ID.
    event_type: Event type string, e.g. "ui_observe", "ui_click_element".
    **kwargs:   Additional key-value pairs included in the event payload.
    """
    try:
        from jobs.manager import append_event  # type: ignore

        payload: Dict[str, Any] = {
            "level": "info",
            "type": event_type,
        }
        payload.update(kwargs)
        append_event(job_id, payload)
    except Exception as exc:
        logger.debug(f"[events] append_ui_event failed (non-fatal): {exc}")


def append_ui_error_event(job_id: str, event_type: str, error: str, **kwargs: Any) -> None:
    """Append an error-level UI event."""
    try:
        from jobs.manager import append_event  # type: ignore

        payload: Dict[str, Any] = {
            "level": "error",
            "type": event_type,
            "error": error,
        }
        payload.update(kwargs)
        append_event(job_id, payload)
    except Exception as exc:
        logger.debug(f"[events] append_ui_error_event failed (non-fatal): {exc}")
