"""Backend-owned response-wait policy for browser-provider client streams.

This policy is intentionally separate from provider retry/continuation leases.
It controls how long a client request may wait without real provider output.
"""

from __future__ import annotations


MIN_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS = 15_000
MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS = 1_800_000
DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS = MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
PROVIDER_RESPONSE_WAIT_PRESETS_MS = (
    120_000,
    300_000,
    600_000,
    900_000,
)


def normalize_provider_response_wait_timeout_ms(value: object) -> int:
    """Return a safe, finite per-task no-provider-progress window."""

    try:
        timeout_ms = int(value)
    except (TypeError, ValueError):
        timeout_ms = DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS
    return max(
        MIN_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS,
        min(MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS, timeout_ms),
    )


def get_provider_response_wait_capabilities() -> dict[str, object]:
    """Expose the Dashboard's stable choices and server hard cap."""

    return {
        "default_timeout_ms": DEFAULT_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS,
        "presets_ms": list(PROVIDER_RESPONSE_WAIT_PRESETS_MS),
        "max_timeout_ms": MAX_PROVIDER_RESPONSE_WAIT_TIMEOUT_MS,
    }
