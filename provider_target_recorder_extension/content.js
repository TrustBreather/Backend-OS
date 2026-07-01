(function () {
  const RECORDER_VERSION = "0.2.0";
  if (window.__PROVIDER_TARGET_RECORDER__?.version === RECORDER_VERSION) return;
  window.__PROVIDER_TARGET_RECORDER__ = { version: RECORDER_VERSION };

  const HIGHLIGHT_ID = "ptr-highlight-box";
  const LABEL_ID = "ptr-hover-label";
  const PANEL_ID = "ptr-page-panel";
  const CAPTURE_CLASS = "ptr-captured-target";

  let captureType = null;
  let hoverElement = null;
  let captureConsumed = false;

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || typeof message !== "object") return false;

    if (message.type === "PTR_GET_PAGE") {
      sendResponse({
        ok: true,
        page: {
          title: document.title,
          url: location.href,
          host: location.host,
          provider: guessProvider(location.host)
        }
      });
      return true;
    }

    if (message.type === "PTR_START_CAPTURE" || message.type === "PTR2_START_CAPTURE") {
      startCapture(message.target);
      sendResponse({ ok: true });
      return true;
    }

    if (message.type === "PTR_SHOW_PANEL" || message.type === "PTR2_SHOW_PANEL") {
      showPanel(message.target);
      sendResponse({ ok: true });
      return true;
    }

    if (message.type === "PTR_TEST_PROFILE" || message.type === "PTR2_TEST_PROFILE") {
      const result = testProfile(message.profile);
      sendResponse({ ok: true, result });
      return true;
    }

    if (message.type === "PTR_CLEAR_MARKS" || message.type === "PTR2_CLEAR_MARKS") {
      clearMarks();
      sendResponse({ ok: true });
      return true;
    }

    return false;
  });

  function guessProvider(host) {
    const value = String(host || "").toLowerCase();
    if (value.includes("deepseek")) return "deepseek";
    if (value.includes("chatgpt") || value.includes("openai")) return "chatgpt";
    if (value.includes("gemini")) return "gemini";
    if (value.includes("grok") || value.includes("x.com")) return "grok";
    return value.split(".").slice(-2, -1)[0] || "custom";
  }

  function startCapture(target) {
    stopCapture();
    captureType = target === "submit" ? "submit" : "textbox";
    captureConsumed = false;
    showStatusLabel(`Click the ${captureType} target`);
    document.addEventListener("mouseover", onMouseOver, true);
    document.addEventListener("mouseout", onMouseOut, true);
    document.addEventListener("pointerdown", onPickPointer, true);
    document.addEventListener("mousedown", onPickPointer, true);
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKeyDown, true);
  }

  function stopCapture() {
    document.removeEventListener("mouseover", onMouseOver, true);
    document.removeEventListener("mouseout", onMouseOut, true);
    document.removeEventListener("pointerdown", onPickPointer, true);
    document.removeEventListener("mousedown", onPickPointer, true);
    document.removeEventListener("click", onClick, true);
    document.removeEventListener("keydown", onKeyDown, true);
    captureType = null;
    hoverElement = null;
    captureConsumed = false;
    removeElement(HIGHLIGHT_ID);
    removeElement(LABEL_ID);
  }

  function onMouseOver(event) {
    if (!captureType) return;
    hoverElement = event.target;
    drawBox(resolveTarget(event.target, captureType), "#3b82f6", `Record ${captureType}`);
  }

  function onMouseOut() {
    if (!captureType) return;
    removeElement(HIGHLIGHT_ID);
  }

  function onKeyDown(event) {
    if (event.key !== "Escape") return;
    stopCapture();
    chrome.runtime.sendMessage({ type: "PTR_CAPTURE_CANCELLED" }).catch(() => {});
  }

  function onPickPointer(event) {
    recordFromEvent(event);
  }

  function onClick(event) {
    recordFromEvent(event);
  }

  function recordFromEvent(event) {
    if (!captureType || captureConsumed) return;
    captureConsumed = true;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation();

    const clicked = pickElementFromEvent(event) || event.target;
    const selected = resolveTargetAtPoint(clicked, captureType, event.clientX, event.clientY);
    const capture = buildCapture(selected, clicked, captureType);
    const target = captureType;
    markCaptured(selected, captureType);
    persistCapture(target, capture);
    chrome.runtime.sendMessage({
      type: "PTR_CAPTURE_RESULT",
      target,
      capture
    }).catch(() => {});
    stopCapture();
    showPanel(null, `${target} recorded`);
  }

  function resolveTarget(element, target) {
    if (!element || element.nodeType !== Node.ELEMENT_NODE) return element;
    if (target === "textbox") {
      return closestEditable(element) || element;
    }
    return closestClickable(element) || element;
  }

  function resolveTargetAtPoint(element, target, x, y) {
    if (target === "textbox") {
      return closestEditable(element) || findEditableNearPoint(x, y) || element;
    }
    return closestClickable(element) || element;
  }

  function pickElementFromEvent(event) {
    if (typeof document.elementsFromPoint !== "function") return event.target;
    const elements = document.elementsFromPoint(event.clientX, event.clientY);
    return elements.find(el => {
      if (!el || el.nodeType !== Node.ELEMENT_NODE) return false;
      if (el.id === PANEL_ID || el.id === HIGHLIGHT_ID || el.id === LABEL_ID) return false;
      if (safeClosest(el, `#${PANEL_ID}, #${HIGHLIGHT_ID}, #${LABEL_ID}`)) return false;
      return true;
    }) || event.target;
  }

  function findEditableNearPoint(x, y) {
    const selectors = [
      "textarea",
      "input[type='text']",
      "input[type='search']",
      "input:not([type])",
      "[contenteditable='true']",
      "[contenteditable='plaintext-only']",
      "[role='textbox']"
    ].join(",");

    const editables = Array.from(document.querySelectorAll(selectors)).filter(isVisible);
    let best = null;
    let bestScore = Infinity;

    for (const el of editables) {
      const rect = el.getBoundingClientRect();
      const inside = x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom;
      if (inside) return el;

      const dx = x < rect.left ? rect.left - x : x > rect.right ? x - rect.right : 0;
      const dy = y < rect.top ? rect.top - y : y > rect.bottom ? y - rect.bottom : 0;
      const dist = Math.hypot(dx, dy);
      if (dist < bestScore) {
        best = el;
        bestScore = dist;
      }
    }

    return bestScore <= 120 ? best : null;
  }

  function closestEditable(element) {
    return safeClosest(
      element,
      [
        "textarea",
        "input[type='text']",
        "input[type='search']",
        "input:not([type])",
        "[contenteditable='true']",
        "[contenteditable='plaintext-only']",
        "[role='textbox']"
      ].join(",")
    );
  }

  function closestClickable(element) {
    return safeClosest(
      element,
      [
        "button",
        "input[type='submit']",
        "input[type='button']",
        "[role='button']",
        "a[role='button']",
        ".ds-button",
        ".ds-button__background"
      ].join(",")
    );
  }

  function isVisible(element) {
    if (!element || !element.getBoundingClientRect) return false;
    const rect = element.getBoundingClientRect();
    const style = window.getComputedStyle(element);
    return rect.width > 0 &&
      rect.height > 0 &&
      style.display !== "none" &&
      style.visibility !== "hidden" &&
      style.pointerEvents !== "none";
  }

  function safeClosest(element, selector) {
    try {
      return element && element.closest ? element.closest(selector) : null;
    } catch (_err) {
      return null;
    }
  }

  function buildCapture(targetElement, clickedElement, targetType) {
    const targetSelectors = buildSelectors(targetElement, targetType);
    const clickedSelectors = clickedElement === targetElement ? [] : buildSelectors(clickedElement, targetType);
    const selectors = unique([...targetSelectors, ...clickedSelectors]).slice(0, 24);

    return {
      type: targetType,
      selectors,
      primarySelector: selectors[0] || null,
      element: describeElement(targetElement),
      clickedElement: describeElement(clickedElement),
      rect: rectFor(targetElement),
      rectUse: "debug_only",
      capturedAt: new Date().toISOString()
    };
  }

  function persistCapture(target, capture) {
    const key = profileKey(location.host);
    chrome.storage.local.get(key, data => {
      const profile = data[key] || emptyProfile();
      profile.targets[target] = capture;
      profile.updatedAt = new Date().toISOString();
      chrome.storage.local.set({ [key]: profile });
    });
  }

  function emptyProfile() {
    const now = new Date().toISOString();
    return {
      schema: "provider-target-profile@1",
      provider: guessProvider(location.host),
      host: location.host,
      urlPattern: `*://${location.host}/*`,
      createdAt: now,
      updatedAt: now,
      targets: {
        textbox: null,
        submit: null
      }
    };
  }

  function profileKey(host) {
    return `profile:${host}`;
  }

  function buildSelectors(element, targetType) {
    if (!element || element.nodeType !== Node.ELEMENT_NODE) return [];

    const tag = element.tagName.toLowerCase();
    const selectors = [];
    const id = element.getAttribute("id");
    if (id && isStableToken(id)) selectors.push(`#${cssEscape(id)}`);

    addAttrSelector(selectors, tag, element, "data-testid");
    addAttrSelector(selectors, tag, element, "data-test-id");
    addAttrSelector(selectors, tag, element, "data-qa");
    addAttrSelector(selectors, tag, element, "data-cy");

    if (targetType === "textbox") {
      addAttrSelector(selectors, tag, element, "placeholder", true);
    }

    addAttrSelector(selectors, tag, element, "aria-label", true);
    addAttrSelector(selectors, tag, element, "title", true);

    if (targetType === "textbox") {
      if (element.getAttribute("role") === "textbox") selectors.push("[role='textbox']");
      if (tag === "textarea") selectors.push("textarea");
      if (tag === "input") selectors.push(inputSelector(element));
      if (element.isContentEditable) selectors.push("[contenteditable='true']");
      addAttrSelector(selectors, tag, element, "name");
    }

    if (targetType === "submit") {
      stableClasses(element)
        .filter(cls => /button|send|submit|primary|background|icon/i.test(cls))
        .forEach(cls => {
          selectors.push(`.${cssEscape(cls)}`);
          selectors.push(`${tag}.${cssEscape(cls)}`);
        });
      if (tag === "button") selectors.push("button");
      if (element.getAttribute("role") === "button") selectors.push("[role='button']");
      if (tag === "input") selectors.push(inputSelector(element));
    }

    stableClasses(element).forEach(cls => {
      selectors.push(`.${cssEscape(cls)}`);
      selectors.push(`${tag}.${cssEscape(cls)}`);
    });

    const role = element.getAttribute("role");
    if (role) selectors.push(`${tag}[role='${cssEscape(role)}']`);

    const shortPath = cssPath(element, 5);
    if (shortPath) selectors.push(shortPath);

    return unique(selectors).filter(sel => canQuery(sel));
  }

  function addAttrSelector(selectors, tag, element, attr, contains = false) {
    const value = element.getAttribute(attr);
    if (!value) return;
    const trimmed = value.trim();
    if (!trimmed) return;

    if (contains) {
      const token = trimmed.slice(0, 40).replace(/\s+/g, " ").trim();
      selectors.push(`${tag}[${attr}*="${cssString(token)}" i]`);
      selectors.push(`[${attr}*="${cssString(token)}" i]`);
    } else if (isStableToken(trimmed)) {
      selectors.push(`${tag}[${attr}="${cssString(trimmed)}"]`);
      selectors.push(`[${attr}="${cssString(trimmed)}"]`);
    }
  }

  function inputSelector(element) {
    const type = element.getAttribute("type") || "";
    return type ? `input[type='${cssEscape(type)}']` : "input";
  }

  function stableClasses(element) {
    return Array.from(element.classList || [])
      .filter(cls => cls && cls.length <= 48)
      .filter(cls => !/^(active|disabled|selected|focus|hover|open|closed)$/i.test(cls))
      .slice(0, 8);
  }

  function cssPath(element, maxDepth) {
    const parts = [];
    let current = element;
    let depth = 0;
    while (current && current.nodeType === Node.ELEMENT_NODE && current !== document.body && depth < maxDepth) {
      const tag = current.tagName.toLowerCase();
      const id = current.getAttribute("id");
      if (id && isStableToken(id)) {
        parts.unshift(`${tag}#${cssEscape(id)}`);
        break;
      }

      const classes = stableClasses(current).slice(0, 2).map(cls => `.${cssEscape(cls)}`).join("");
      let part = `${tag}${classes}`;
      const parent = current.parentElement;
      if (parent) {
        const sameTagSiblings = Array.from(parent.children).filter(child => child.tagName === current.tagName);
        if (sameTagSiblings.length > 1) {
          part += `:nth-of-type(${sameTagSiblings.indexOf(current) + 1})`;
        }
      }
      parts.unshift(part);
      current = parent;
      depth += 1;
    }
    return parts.join(" > ");
  }

  function describeElement(element) {
    if (!element || element.nodeType !== Node.ELEMENT_NODE) return null;
    return {
      tag: element.tagName.toLowerCase(),
      id: element.id || "",
      classes: Array.from(element.classList || []).slice(0, 20),
      role: element.getAttribute("role") || "",
      ariaLabel: element.getAttribute("aria-label") || "",
      title: element.getAttribute("title") || "",
      placeholder: element.getAttribute("placeholder") || "",
      text: (element.innerText || element.textContent || "").trim().slice(0, 120)
    };
  }

  function testProfile(profile) {
    const textbox = resolveFromSelectors(profile?.targets?.textbox?.selectors || []);
    const submit = resolveFromSelectors(profile?.targets?.submit?.selectors || []);
    clearMarks();
    if (textbox.element) markCaptured(textbox.element, "textbox");
    if (submit.element) markCaptured(submit.element, "submit");
    return {
      textbox: selectorResult(textbox),
      submit: selectorResult(submit)
    };
  }

  function resolveFromSelectors(selectors) {
    for (const selector of selectors || []) {
      try {
        const element = document.querySelector(selector);
        if (element && isVisible(element)) {
          return { found: true, selector, element };
        }
      } catch (_err) {
        // Ignore invalid selectors from older profiles.
      }
    }
    return { found: false, selector: null, element: null };
  }

  function selectorResult(result) {
    return {
      found: !!result.found,
      selector: result.selector,
      element: describeElement(result.element),
      rect: rectFor(result.element)
    };
  }

  function markCaptured(element, type) {
    if (!element) return;
    element.classList.add(CAPTURE_CLASS);
    element.dataset.ptrCaptured = type;
    drawBox(element, type === "textbox" ? "#10b981" : "#3b82f6", type);
    setTimeout(() => removeElement(HIGHLIGHT_ID), 1600);
  }

  function showPanel(preferredTarget = null, statusText = "") {
    removeElement(PANEL_ID);
    const panel = document.createElement("div");
    panel.id = PANEL_ID;
    panel.style.position = "fixed";
    panel.style.left = "18px";
    panel.style.top = "64px";
    panel.style.zIndex = "2147483647";
    panel.style.width = "260px";
    panel.style.background = "#111827";
    panel.style.color = "#f9fafb";
    panel.style.border = "1px solid #374151";
    panel.style.borderRadius = "8px";
    panel.style.boxShadow = "0 12px 36px rgba(0,0,0,0.35)";
    panel.style.font = "12px system-ui, sans-serif";
    panel.style.padding = "10px";

    const status = statusText || (preferredTarget ? `Ready to record ${preferredTarget}` : "Record textbox or submit");
    panel.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
        <strong style="font-size:13px;">Target Recorder</strong>
        <button data-ptr-close style="border:0;background:#374151;color:white;border-radius:5px;padding:2px 7px;cursor:pointer;">x</button>
      </div>
      <div style="color:#9ca3af;margin-bottom:9px;">${escapeHtml(status)}</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:7px;">
        <button data-ptr-record="textbox" style="${buttonStyle("#10b981", preferredTarget === "textbox")}">Textbox</button>
        <button data-ptr-record="submit" style="${buttonStyle("#3b82f6", preferredTarget === "submit")}">Submit</button>
      </div>
      <div style="color:#9ca3af;margin-top:8px;line-height:1.35;">Click a button here, then click the matching UI target. Press Escape to cancel.</div>
    `;

    panel.querySelector("[data-ptr-close]").addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      removeElement(PANEL_ID);
    });

    panel.querySelectorAll("[data-ptr-record]").forEach(button => {
      button.addEventListener("click", event => {
        event.preventDefault();
        event.stopPropagation();
        const target = button.getAttribute("data-ptr-record");
        removeElement(PANEL_ID);
        setTimeout(() => startCapture(target), 0);
      });
    });

    document.documentElement.appendChild(panel);
  }

  function buttonStyle(color, active) {
    return [
      "border:1px solid " + color,
      "background:" + (active ? color : "#1f2937"),
      "color:white",
      "border-radius:6px",
      "padding:7px 8px",
      "cursor:pointer",
      "font:12px system-ui,sans-serif"
    ].join(";");
  }

  function escapeHtml(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function drawBox(element, color, label) {
    if (!element || !isVisible(element)) return;
    const rect = element.getBoundingClientRect();
    let box = document.getElementById(HIGHLIGHT_ID);
    if (!box) {
      box = document.createElement("div");
      box.id = HIGHLIGHT_ID;
      box.style.position = "fixed";
      box.style.pointerEvents = "none";
      box.style.zIndex = "2147483646";
      box.style.borderRadius = "6px";
      document.documentElement.appendChild(box);
    }
    Object.assign(box.style, {
      left: `${rect.left}px`,
      top: `${rect.top}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
      border: `3px solid ${color}`,
      boxShadow: `0 0 0 9999px rgba(0,0,0,0.06)`
    });
    showStatusLabel(label || "");
  }

  function showStatusLabel(text) {
    let label = document.getElementById(LABEL_ID);
    if (!label) {
      label = document.createElement("div");
      label.id = LABEL_ID;
      label.style.position = "fixed";
      label.style.left = "16px";
      label.style.top = "16px";
      label.style.zIndex = "2147483647";
      label.style.background = "#111827";
      label.style.color = "#fff";
      label.style.font = "12px system-ui, sans-serif";
      label.style.padding = "8px 10px";
      label.style.borderRadius = "6px";
      label.style.boxShadow = "0 8px 24px rgba(0,0,0,0.24)";
      label.style.pointerEvents = "none";
      document.documentElement.appendChild(label);
    }
    label.textContent = `Provider Target Recorder: ${text}`;
  }

  function clearMarks() {
    removeElement(HIGHLIGHT_ID);
    removeElement(LABEL_ID);
    removeElement(PANEL_ID);
    document.querySelectorAll(`.${CAPTURE_CLASS}`).forEach(el => {
      el.classList.remove(CAPTURE_CLASS);
      delete el.dataset.ptrCaptured;
    });
  }

  function removeElement(id) {
    const element = document.getElementById(id);
    if (element) element.remove();
  }

  function rectFor(element) {
    if (!element || !element.getBoundingClientRect) return null;
    const rect = element.getBoundingClientRect();
    return {
      x: Math.round(rect.x),
      y: Math.round(rect.y),
      width: Math.round(rect.width),
      height: Math.round(rect.height)
    };
  }

  function isStableToken(value) {
    return /^[A-Za-z_][A-Za-z0-9_-]{1,80}$/.test(value);
  }

  function cssEscape(value) {
    if (window.CSS && typeof window.CSS.escape === "function") {
      return window.CSS.escape(value);
    }
    return String(value).replace(/[^A-Za-z0-9_-]/g, "\\$&");
  }

  function cssString(value) {
    return String(value).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  }

  function canQuery(selector) {
    try {
      document.querySelector(selector);
      return true;
    } catch (_err) {
      return false;
    }
  }

  function unique(values) {
    return Array.from(new Set(values.filter(Boolean)));
  }
})();
