"""Stable retry-lease policy shared by stream ingestion and Extension metadata."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional


RETRY_MODE_BOUNDED = "bounded"
RETRY_MODE_UNTIL_SUCCESS = "until_success"
MAX_BOUNDED_RETRY_WINDOW_MS = 300_000
DEFAULT_RETRY_WINDOW_MS = MAX_BOUNDED_RETRY_WINDOW_MS
UNTIL_SUCCESS_ACTIVITY_TIMEOUT_SECONDS = 90.0


@dataclass(frozen=True)
class RetryLease:
    """Task-scoped pre-stream retry lease.

    Bounded leases have one non-renewable deadline.  ``until_success`` leases
    intentionally allow further attempts, but only refresh when the provider
    reports a strictly newer attempt number.  A dead Extension cannot retain a
    task forever because the activity deadline remains finite.
    """

    mode: str
    deadline: Optional[float]
    activity_deadline: Optional[float]
    last_attempt: int


def normalize_retry_mode(value: object) -> str:
    return RETRY_MODE_UNTIL_SUCCESS if value == RETRY_MODE_UNTIL_SUCCESS else RETRY_MODE_BOUNDED


def bounded_retry_window_seconds(requested_window_ms: object) -> float:
    try:
        requested_seconds = float(requested_window_ms) / 1000.0
    except (TypeError, ValueError):
        requested_seconds = DEFAULT_RETRY_WINDOW_MS / 1000.0
    return max(1.0, min(requested_seconds, MAX_BOUNDED_RETRY_WINDOW_MS / 1000.0))


def normalize_attempt(value: object) -> int:
    try:
        attempt = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, attempt)


def start_or_refresh_retry_lease(
    current: Optional[RetryLease],
    *,
    now: float,
    requested_window_ms: object,
    requested_mode: object,
    attempt: object,
) -> tuple[RetryLease, str]:
    """Create a retry lease or accept only valid renewal activity.

    The first retry marker establishes the mode.  A later marker cannot switch
    an active bounded lease into an unbounded one.  Duplicate/out-of-order
    ``until_success`` attempts are observable but do not refresh its watchdog.
    """

    normalized_attempt = normalize_attempt(attempt)
    if current is not None:
        if current.mode == RETRY_MODE_UNTIL_SUCCESS and normalized_attempt > current.last_attempt:
            return (
                replace(
                    current,
                    last_attempt=normalized_attempt,
                    activity_deadline=now + UNTIL_SUCCESS_ACTIVITY_TIMEOUT_SECONDS,
                ),
                "renewed",
            )
        return current, "unchanged"

    mode = normalize_retry_mode(requested_mode)
    if mode == RETRY_MODE_UNTIL_SUCCESS:
        return (
            RetryLease(
                mode=mode,
                deadline=None,
                activity_deadline=now + UNTIL_SUCCESS_ACTIVITY_TIMEOUT_SECONDS,
                last_attempt=normalized_attempt,
            ),
            "started",
        )

    return (
        RetryLease(
            mode=mode,
            deadline=now + bounded_retry_window_seconds(requested_window_ms),
            activity_deadline=None,
            last_attempt=normalized_attempt,
        ),
        "started",
    )


def retry_lease_expiry_reason(lease: Optional[RetryLease], now: float) -> Optional[str]:
    if lease is None:
        return None
    if lease.mode == RETRY_MODE_BOUNDED and lease.deadline is not None and now >= lease.deadline:
        return "Provider retry window expired before the worker created a stream"
    if (
        lease.mode == RETRY_MODE_UNTIL_SUCCESS
        and lease.activity_deadline is not None
        and now >= lease.activity_deadline
    ):
        return "Provider retry activity stalled before the worker created a stream"
    return None


def get_retry_policy_capabilities() -> dict[str, object]:
    """Return safe read-only bounds for Extension UI controls."""

    return {
        "default_window_ms": DEFAULT_RETRY_WINDOW_MS,
        "max_bounded_window_ms": MAX_BOUNDED_RETRY_WINDOW_MS,
        "supports_until_success": True,
        "until_success_activity_timeout_ms": int(
            UNTIL_SUCCESS_ACTIVITY_TIMEOUT_SECONDS * 1000
        ),
    }
