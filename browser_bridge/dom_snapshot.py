from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from ui_computer_use.models import UIElementCU

from .cdp_client import CDPClient
from .dom_to_ui_elements import convert_dom_to_ui_elements

logger = logging.getLogger(__name__)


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


def get_dom_snapshot(
    debug_port: Optional[int] = None,
    preferred_title: Optional[str] = None,
    preferred_url: Optional[str] = None,
) -> List[UIElementCU]:
    """Fetch browser DOM via CDP and convert visible controls to U-DOM.

    Returns [] when CDP is unavailable. This avoids the previous unsafe behavior
    where a mock "Submit" button could be exposed as a clickable target.
    """

    for port in _candidate_debug_ports(debug_port):
        client = CDPClient(debug_port=port)
        try:
            if not client.connect(preferred_title=preferred_title, preferred_url=preferred_url):
                continue
            raw_elements = client.collect_accessible_dom()
            elements = convert_dom_to_ui_elements(raw_elements)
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
    return []


def scroll_browser_page(
    debug_port: Optional[int] = None,
    preferred_title: Optional[str] = None,
    preferred_url: Optional[str] = None,
    direction: str = "down",
    amount: int = 5,
) -> Optional[Dict[str, Any]]:
    """Scroll the active browser page through CDP when available."""

    for port in _candidate_debug_ports(debug_port):
        client = CDPClient(debug_port=port)
        try:
            if not client.connect(preferred_title=preferred_title, preferred_url=preferred_url):
                continue
            result = client.scroll_page(direction=direction, amount=amount)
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
    return None
