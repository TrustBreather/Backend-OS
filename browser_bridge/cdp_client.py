from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)


def _float_env(name: str, default: float, *, minimum: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return min(max(value, minimum), maximum)


CDP_COMMAND_TIMEOUT_SECONDS = _float_env("BROWSER_CDP_COMMAND_TIMEOUT", 0.75, minimum=0.05, maximum=10.0)
CDP_DISCOVERY_TIMEOUT_SECONDS = _float_env("BROWSER_CDP_DISCOVERY_TIMEOUT", 0.18, minimum=0.03, maximum=2.0)


class CDPClient:
    """Small Chrome DevTools Protocol client used for deterministic DOM grounding.

    The bridge intentionally fails closed. If Chrome/Edge was not launched with
    remote debugging enabled, no DOM elements are returned rather than inventing
    mock targets.
    """

    def __init__(
        self,
        debug_port: int = 9222,
        timeout: Optional[float] = None,
        discovery_timeout: Optional[float] = None,
    ):
        self.debug_port = debug_port
        self.timeout = timeout if timeout is not None else CDP_COMMAND_TIMEOUT_SECONDS
        self.discovery_timeout = (
            discovery_timeout
            if discovery_timeout is not None
            else min(self.timeout, CDP_DISCOVERY_TIMEOUT_SECONDS)
        )
        self._ws = None
        self._msg_id = 0
        self._page: Optional[Dict[str, Any]] = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.debug_port}"

    def connect(self, preferred_title: Optional[str] = None, preferred_url: Optional[str] = None) -> bool:
        try:
            pages = requests.get(f"{self.base_url}/json", timeout=self.discovery_timeout).json()
        except Exception as exc:
            logger.debug("[CDPClient] DevTools endpoint unavailable on %s: %s", self.debug_port, exc)
            return False

        page = self._choose_page(pages, preferred_title=preferred_title, preferred_url=preferred_url)
        if not page:
            logger.debug("[CDPClient] No inspectable page found on %s", self.debug_port)
            return False

        ws_url = page.get("webSocketDebuggerUrl")
        if not ws_url:
            return False

        try:
            import websocket  # type: ignore

            self._ws = websocket.create_connection(ws_url, timeout=self.timeout, suppress_origin=True)
            self._page = page
            return True
        except Exception as exc:
            logger.debug("[CDPClient] WebSocket connection failed: %s", exc)
            self._ws = None
            return False

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None

    def evaluate_json(self, expression: str) -> Optional[Any]:
        if self._ws is None:
            return None
        payload = self._send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
                "timeout": int(self.timeout * 1000),
            },
        )
        result = ((payload.get("result") or {}).get("result") or {})
        if result.get("subtype") == "error":
            logger.debug("[CDPClient] Runtime.evaluate returned error: %s", result)
            return None
        value = result.get("value")
        if value is None:
            return None
        if isinstance(value, str):
            try:
                return json.loads(value)
            except Exception:
                return value
        return value

    def collect_accessible_dom(self) -> List[Dict[str, Any]]:
        result = self.evaluate_json(_COLLECT_DOM_EXPRESSION)
        if isinstance(result, dict):
            return result.get("elements") or []
        if isinstance(result, list):
            return result
        return []

    def scroll_page(self, direction: str = "down", amount: int = 5) -> Optional[Dict[str, Any]]:
        """Scroll the inspected page viewport without relying on pointer position."""

        direction = (direction or "down").lower()
        amount = max(1, int(amount or 1))
        pixels = amount * 100
        dx = 0
        dy = 0
        if direction == "up":
            dy = -pixels
        elif direction == "down":
            dy = pixels
        elif direction == "left":
            dx = -pixels
        elif direction == "right":
            dx = pixels
        else:
            return None

        expression = f"""
(() => new Promise((resolve) => {{
  const before = {{ x: window.scrollX, y: window.scrollY }};
  window.scrollBy({{ left: {dx}, top: {dy}, behavior: 'instant' }});
  requestAnimationFrame(() => {{
    const after = {{ x: window.scrollX, y: window.scrollY }};
    resolve({{
      before,
      after,
      changed: before.x !== after.x || before.y !== after.y,
      max: {{
        x: Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
        y: Math.max(0, document.documentElement.scrollHeight - window.innerHeight)
      }}
    }});
  }});
}}))()
"""
        result = self.evaluate_json(expression)
        return result if isinstance(result, dict) else None

    def _send(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("CDP client is not connected")
        self._msg_id += 1
        msg_id = self._msg_id
        self._ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            raw = self._ws.recv()
            data = json.loads(raw)
            if data.get("id") == msg_id:
                if "error" in data:
                    raise RuntimeError(str(data["error"]))
                return data
        raise TimeoutError(f"CDP command timed out: {method}")

    @staticmethod
    def _choose_page(
        pages: Any,
        *,
        preferred_title: Optional[str] = None,
        preferred_url: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(pages, list):
            return None
        candidates = [
            page for page in pages
            if page.get("type") == "page" and page.get("webSocketDebuggerUrl")
        ]
        if not candidates:
            return None
        if preferred_url:
            url = preferred_url.lower()
            for page in candidates:
                if url in str(page.get("url") or "").lower():
                    return page
        if preferred_title:
            title_variants = CDPClient._preferred_title_variants(preferred_title)
            for page in candidates:
                page_title = CDPClient._normalize_title(str(page.get("title") or ""))
                if any(
                    variant and (variant in page_title or page_title in variant)
                    for variant in title_variants
                ):
                    return page
        if preferred_url or preferred_title:
            return None
        visible = [
            page for page in candidates
            if not str(page.get("url") or "").startswith(("devtools://", "edge://", "chrome://"))
        ]
        return visible[0] if visible else candidates[0]

    @staticmethod
    def _normalize_title(title: str) -> str:
        return " ".join(
            title.replace("\u200b", "")
            .replace("\ufeff", "")
            .lower()
            .split()
        )

    @staticmethod
    def _preferred_title_variants(title: str) -> List[str]:
        normalized = CDPClient._normalize_title(title)
        variants = [normalized]
        for marker in (
            " - [inprivate]",
            " - microsoft edge",
            " - google chrome",
            " - chrome",
            " - edge",
        ):
            if marker in normalized:
                variants.append(normalized.split(marker, 1)[0].strip())
        if " - " in normalized:
            variants.append(normalized.split(" - ", 1)[0].strip())
        deduped: List[str] = []
        for variant in variants:
            if len(variant) >= 4 and variant not in deduped:
                deduped.append(variant)
        return deduped


_COLLECT_DOM_EXPRESSION = r"""
(() => {
  const selectors = [
    'button',
    'input',
    'textarea',
    'select',
    'a[href]',
    'summary',
    '[role]',
    '[contenteditable="true"]',
    'canvas',
    'iframe',
    '[draggable="true"]',
    'details',
    'header',
    'nav',
    '[aria-live]',
    '[role="status"]',
    '[role="alert"]',
    '[role="dialog"]',
    'dialog',
    '[id*="status" i]',
    '[class*="status" i]',
    '[id*="modal" i]',
    '[class*="modal" i]',
    '[id*="toast" i]',
    '[class*="toast" i]',
    '[id*="drop" i]',
    '[class*="drop" i]',
    '[id*="scroll" i]',
    '[class*="scroll" i]',
    '[style*="position: sticky" i]',
    '[style*="position: fixed" i]'
  ].join(',');

  const devicePixelRatio = window.devicePixelRatio || 1;
  const borderX = Math.max(0, (window.outerWidth - window.innerWidth) / 2);
  const chromeY = Math.max(0, window.outerHeight - window.innerHeight - borderX);
  const screenLeft = (window.screenX || window.screenLeft || 0) + borderX;
  const screenTop = (window.screenY || window.screenTop || 0) + chromeY;

  function textOf(node) {
    if (!node) return '';
    return (node.innerText || node.textContent || node.value || node.getAttribute?.('aria-label') || '').trim().replace(/\s+/g, ' ');
  }

  function identityOf(el) {
    return [
      el.id || '',
      el.className || '',
      el.getAttribute('role') || '',
      el.getAttribute('aria-label') || '',
      el.getAttribute('aria-live') || '',
      el.getAttribute('title') || '',
      textOf(el)
    ].join(' ');
  }

  function labelFor(el) {
    const aria = el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('placeholder');
    if (aria) return aria.trim();
    if (el.id) {
      const explicit = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (explicit && textOf(explicit)) return textOf(explicit);
    }
    const label = el.closest('label');
    if (label && textOf(label)) return textOf(label);
    if (el.tagName === 'CANVAS') {
      const prev = el.previousElementSibling;
      if (prev && textOf(prev)) return textOf(prev);
    }
    if (el.tagName === 'IFRAME') return el.getAttribute('title') || 'iframe';
    const previous = el.previousElementSibling;
    const style = window.getComputedStyle(el);
    const scrollable = (
      (el.scrollHeight > el.clientHeight + 4 || el.scrollWidth > el.clientWidth + 4) &&
      /(auto|scroll|overlay)/.test(`${style.overflow} ${style.overflowX} ${style.overflowY}`)
    );
    if (scrollable && previous && /^H[1-6]$/.test(previous.tagName || '') && textOf(previous)) {
      return textOf(previous);
    }
    return textOf(el) || el.id || el.name || el.tagName.toLowerCase();
  }

  function regionFlags(el) {
    const style = window.getComputedStyle(el);
    const ident = identityOf(el);
    const scrollable = (
      (el.scrollHeight > el.clientHeight + 4 || el.scrollWidth > el.clientWidth + 4) &&
      /(auto|scroll|overlay)/.test(`${style.overflow} ${style.overflowX} ${style.overflowY}`)
    );
    const dropLike = /drop|drag.?target|drop.?target|dropzone/i.test(ident);
    const stickyLike = style.position === 'sticky' || style.position === 'fixed';
    return { scrollable, dropLike, stickyLike };
  }

  function roleFor(el) {
    const explicit = (el.getAttribute('role') || '').toLowerCase();
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const flags = regionFlags(el);
    const ident = identityOf(el);
    if (tag === 'button' || type === 'button' || type === 'submit' || type === 'reset' || tag === 'summary') return 'button';
    if (tag === 'a') return 'link';
    if (tag === 'textarea' || tag === 'select') return tag === 'select' ? 'combobox' : 'textbox';
    if (tag === 'input') {
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      if (type === 'range') return 'slider';
      return 'textbox';
    }
    if (tag === 'canvas') return 'canvas_region';
    if (tag === 'iframe') return 'panel';
    if (tag === 'dialog' || /modal|dialog/i.test(ident)) return 'dialog';
    if (tag === 'details') return 'panel';
    if (el.isContentEditable) return 'textbox';
    if (flags.scrollable) return 'scroll_region';
    if (flags.dropLike || flags.stickyLike) return 'panel';
    if (/status|alert|toast|message|aria-live/i.test(ident)) return 'text';
    return 'unknown';
  }

  function actionsFor(el, role) {
    const actions = [];
    const flags = regionFlags(el);
    const clickRoles = [
      'button', 'link', 'checkbox', 'radio', 'combobox', 'slider',
      'textbox', 'menuitem', 'tab', 'tabitem', 'canvas_region', 'panel',
      'scroll_region'
    ];
    const hasPointerHandler = !!el.onclick || el.getAttribute('onclick') !== null || el.tabIndex >= 0;
    if (!el.disabled && (clickRoles.includes(role) || hasPointerHandler)) actions.push('click');
    if (['textbox', 'combobox'].includes(role) && !el.disabled) actions.push('type');
    if (['checkbox', 'radio'].includes(role)) actions.push('toggle');
    if (role === 'slider' || el.draggable) actions.push('drag');
    if (role === 'canvas_region') actions.push('click', 'drag', 'draw');
    if (role === 'scroll_region') actions.push('scroll');
    if (flags.dropLike) actions.push('drag');
    return [...new Set(actions)];
  }

  function isVisible(el, rect) {
    const style = window.getComputedStyle(el);
    return rect.width > 1 && rect.height > 1 && style.display !== 'none' && style.visibility !== 'hidden' && Number(style.opacity || 1) > 0.01;
  }

  function collectFrom(doc, frameOffsetX = 0, frameOffsetY = 0, frameId = '') {
    const out = [];
    for (const el of Array.from(doc.querySelectorAll(selectors))) {
      const rect = el.getBoundingClientRect();
      if (!isVisible(el, rect)) continue;
      const role = roleFor(el);
      const label = labelFor(el);
      const viewportVisible = rect.bottom > 0 && rect.right > 0 && rect.top < window.innerHeight && rect.left < window.innerWidth;
      const absX = screenLeft + frameOffsetX + rect.left;
      const absY = screenTop + frameOffsetY + rect.top;
      out.push({
        tag: el.tagName.toLowerCase(),
        role,
        label,
        text: textOf(el),
        id: el.id || null,
        name: el.getAttribute('name') || null,
        type: el.getAttribute('type') || null,
        disabled: !!el.disabled,
        viewport_visible: viewportVisible,
        checked: typeof el.checked === 'boolean' ? el.checked : null,
        selected: typeof el.selected === 'boolean' ? el.selected : null,
        rect: {
          x: Math.round(absX * devicePixelRatio),
          y: Math.round(absY * devicePixelRatio),
          width: Math.round(rect.width * devicePixelRatio),
          height: Math.round(rect.height * devicePixelRatio)
        },
        viewport_rect: {
          x: Math.round((frameOffsetX + rect.left) * devicePixelRatio),
          y: Math.round((frameOffsetY + rect.top) * devicePixelRatio),
          width: Math.round(rect.width * devicePixelRatio),
          height: Math.round(rect.height * devicePixelRatio)
        },
        actions: actionsFor(el, role),
        frame_id: frameId,
        href: el.href || null,
        z_index: window.getComputedStyle(el).zIndex || null
      });
      if (el.tagName === 'IFRAME') {
        try {
          if (el.contentDocument) {
            const childRect = el.getBoundingClientRect();
            out.push(...collectFrom(el.contentDocument, frameOffsetX + childRect.left, frameOffsetY + childRect.top, label || el.id || 'iframe'));
          }
        } catch (_) {}
      }
    }
    return out;
  }

  return JSON.stringify({
    url: location.href,
    title: document.title,
    viewport: {
      innerWidth,
      innerHeight,
      outerWidth,
      outerHeight,
      screenX,
      screenY,
      screenLeft,
      screenTop,
      devicePixelRatio,
      borderX,
      chromeY
    },
    elements: collectFrom(document).slice(0, 1000)
  });
})()
"""
