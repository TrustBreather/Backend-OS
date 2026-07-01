from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, List, Optional

from ui_computer_use_contract.ui_models import UIElementCU

from .cdp_client import CDPClient
from .dom_to_ui_elements import convert_dom_to_ui_elements

logger = logging.getLogger(__name__)


def _float_env(name: str, default: float, *, minimum: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return min(max(value, minimum), maximum)


CDP_SCAN_BUDGET_SECONDS = _float_env("BROWSER_CDP_SCAN_BUDGET", 1.75, minimum=0.1, maximum=10.0)
CDP_NEGATIVE_CACHE_SECONDS = _float_env("BROWSER_CDP_NEGATIVE_CACHE_SECONDS", 3.0, minimum=0.0, maximum=60.0)
CDP_POSITIVE_CACHE_SECONDS = _float_env("BROWSER_CDP_POSITIVE_CACHE_SECONDS", 30.0, minimum=0.0, maximum=300.0)

_LAST_GOOD_PORT: Optional[int] = None
_LAST_GOOD_PORT_EXPIRES_AT = 0.0
_CDP_UNAVAILABLE_UNTIL = 0.0


def _candidate_debug_ports(debug_port: Optional[int] = None) -> List[int]:
    """Return CDP ports to probe, preserving explicit caller preference first."""

    if debug_port is not None:
        return [debug_port]

    raw = (
        os.getenv("BROWSER_CDP_PORTS")
        or os.getenv("BROWSER_CDP_PORT")
        or "9222-9249"
    )
    ports: List[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            if "-" in token:
                start_raw, end_raw = token.split("-", 1)
                start = int(start_raw.strip())
                end = int(end_raw.strip())
                if start <= end:
                    ports.extend(range(start, end + 1))
                else:
                    ports.extend(range(start, end - 1, -1))
            else:
                ports.append(int(token))
        except ValueError:
            logger.debug("[browser_bridge] Ignoring invalid CDP port token: %s", token)

    deduped: List[int] = []
    seen = set()
    for port in ports:
        if port <= 0 or port > 65535 or port in seen:
            continue
        deduped.append(port)
        seen.add(port)
    return deduped or [9222]


def _ordered_ports_for_scan(debug_port: Optional[int] = None) -> List[int]:
    global _CDP_UNAVAILABLE_UNTIL

    if debug_port is not None:
        return _candidate_debug_ports(debug_port)

    now = time.monotonic()
    if _CDP_UNAVAILABLE_UNTIL > now:
        return []

    ports = _candidate_debug_ports(None)
    if _LAST_GOOD_PORT is not None and _LAST_GOOD_PORT_EXPIRES_AT > now and _LAST_GOOD_PORT in ports:
        return [_LAST_GOOD_PORT] + [port for port in ports if port != _LAST_GOOD_PORT]
    return ports


def _remember_good_port(port: int) -> None:
    global _LAST_GOOD_PORT, _LAST_GOOD_PORT_EXPIRES_AT, _CDP_UNAVAILABLE_UNTIL

    _LAST_GOOD_PORT = port
    _LAST_GOOD_PORT_EXPIRES_AT = time.monotonic() + CDP_POSITIVE_CACHE_SECONDS
    _CDP_UNAVAILABLE_UNTIL = 0.0


def _remember_unavailable(debug_port: Optional[int]) -> None:
    global _CDP_UNAVAILABLE_UNTIL

    if debug_port is None and CDP_NEGATIVE_CACHE_SECONDS > 0:
        _CDP_UNAVAILABLE_UNTIL = time.monotonic() + CDP_NEGATIVE_CACHE_SECONDS


def get_dom_snapshot(
    debug_port: Optional[int] = None,
    preferred_title: Optional[str] = None,
    preferred_url: Optional[str] = None,
) -> List[UIElementCU]:
    """Fetch browser DOM via CDP and convert visible controls to U-DOM.

    Returns [] when CDP is unavailable. This avoids the previous unsafe behavior
    where a mock "Submit" button could be exposed as a clickable target.
    """

    deadline = time.monotonic() + CDP_SCAN_BUDGET_SECONDS
    attempted = False
    connected = False
    for port in _ordered_ports_for_scan(debug_port):
        if debug_port is None and time.monotonic() >= deadline:
            break
        attempted = True
        client = CDPClient(debug_port=port)
        try:
            if not client.connect(preferred_title=preferred_title, preferred_url=preferred_url):
                continue
            connected = True
            raw_elements = client.collect_accessible_dom()
            elements = convert_dom_to_ui_elements(raw_elements)
            _remember_good_port(port)
            logger.info(
                "[browser_bridge] Extracted %s DOM elements via CDP port %s.",
                len(elements),
                port,
            )
            if elements:
                return elements
        except Exception as exc:
            logger.debug("[browser_bridge] Error capturing DOM snapshot on %s: %s", port, exc)
        finally:
            client.close()
    if attempted and not connected:
        _remember_unavailable(debug_port)
    return []


def scroll_browser_page(
    debug_port: Optional[int] = None,
    preferred_title: Optional[str] = None,
    preferred_url: Optional[str] = None,
    direction: str = "down",
    amount: int = 5,
) -> Optional[Dict[str, Any]]:
    """Scroll the active browser page through CDP when available."""

    deadline = time.monotonic() + CDP_SCAN_BUDGET_SECONDS
    attempted = False
    connected = False
    for port in _ordered_ports_for_scan(debug_port):
        if debug_port is None and time.monotonic() >= deadline:
            break
        attempted = True
        client = CDPClient(debug_port=port)
        try:
            if not client.connect(preferred_title=preferred_title, preferred_url=preferred_url):
                continue
            connected = True
            result = client.scroll_page(direction=direction, amount=amount)
            _remember_good_port(port)
            if isinstance(result, dict):
                result["port"] = port
                logger.info(
                    "[browser_bridge] Scrolled page via CDP port %s direction=%s amount=%s changed=%s.",
                    port,
                    direction,
                    amount,
                    result.get("changed"),
                )
                return result
        except Exception as exc:
            logger.debug("[browser_bridge] Error scrolling page on %s: %s", port, exc)
        finally:
            client.close()
    if attempted and not connected:
        _remember_unavailable(debug_port)
    return None
