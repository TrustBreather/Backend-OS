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
  let rafId = null;
  let lastMoveEvent = null;

  // --- Message Handling ---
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

  // Export for DevTools evaluation
  window.__PTR_CAPTURE_SELECTED__ = function(el, targetType) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return { error: "No element selected or invalid element" };
    const selected = resolveTarget(el, targetType);
    const capture = buildCapture(selected, el, targetType, "devtools-$0");
    persistCapture(targetType, capture);
    markCaptured(selected, targetType);
    return capture;
  };

  // --- Inspector Core ---
  function startCapture(target) {
    stopCapture();
    captureType = target === "submit" ? "submit" : "textbox";
    captureConsumed = false;
    showStatusLabel(`Hover to find ${captureType}. Press Enter to pick or Escape to cancel.`);
    
    document.addEventListener("pointermove", onPointerMoveThrottle, true);
    document.addEventListener("pointerdown", onPickPointer, true);
    document.addEventListener("mousedown", onPickPointer, true);
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKeyDown, true);
  }

  function stopCapture() {
    document.removeEventListener("pointermove", onPointerMoveThrottle, true);
    document.removeEventListener("pointerdown", onPickPointer, true);
    document.removeEventListener("mousedown", onPickPointer, true);
    document.removeEventListener("click", onClick, true);
    document.removeEventListener("keydown", onKeyDown, true);
    if (rafId) cancelAnimationFrame(rafId);
    
    captureType = null;
    hoverElement = null;
    captureConsumed = false;
    removeElement(HIGHLIGHT_ID);
    removeElement(LABEL_ID);
  }

  function onPointerMoveThrottle(event) {
    lastMoveEvent = event;
    if (!rafId) {
      rafId = requestAnimationFrame(() => {
        rafId = null;
        if (lastMoveEvent) processPointerMove(lastMoveEvent);
      });
    }
  }

  function processPointerMove(event) {
    if (!captureType || event.shiftKey) return; // Shift pauses hover
    const el = pickElementFromEvent(event);
    if (el === hoverElement) return;
    hoverElement = el;
    
    const target = resolveTargetAtPoint(el, captureType, event.clientX, event.clientY);
    if (target) {
      const { element, shadowPath } = target;
      const selectors = buildSelectors(element, captureType);
      const best = selectors[0]?.selector || "none";
      const desc = describeElement(element);
      const isVis = isVisible(element);
      const color = captureType === "textbox" ? "#10b981" : "#3b82f6";
      
      const labelText = `
        <div style="font-family:ui-monospace,monospace;font-size:11px;margin-bottom:4px;word-break:break-all">${escapeHtml(best)}</div>
        <div style="font-size:11px;color:#cbd5e1">role=${desc.role||'none'} | text="${escapeHtml(desc.text.slice(0, 15))}"</div>
        <div style="font-size:11px;color:${isVis ? '#cbd5e1' : '#ef4444'}">visible=${isVis} ${shadowPath ? '| in shadow' : ''}</div>
      `;
      drawBox(element, color, labelText, true);
    } else {
      removeElement(HIGHLIGHT_ID);
      removeElement(LABEL_ID);
    }
  }

  function onKeyDown(event) {
    if (!captureType) return;
    
    if (event.key === "Escape") {
      event.preventDefault();
      stopCapture();
      chrome.runtime.sendMessage({ type: "PTR_CAPTURE_CANCELLED" }).catch(() => {});
      showPanel(null, "Capture cancelled");
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (hoverElement) {
        const targetObj = resolveTargetAtPoint(hoverElement, captureType, lastMoveEvent?.clientX || 0, lastMoveEvent?.clientY || 0);
        if (targetObj) recordTarget(targetObj.element, hoverElement, targetObj.shadowPath);
      }
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (hoverElement && hoverElement.parentElement) {
        hoverElement = hoverElement.parentElement;
        const target = resolveTargetAtPoint(hoverElement, captureType, 0, 0);
        if (target) {
            drawBox(target.element, "#a855f7", "Parent Selected (Press Enter to pick)", false);
        }
      }
    } else if (event.key === "c" || event.key === "C") {
       // copy best selector
       if (hoverElement) {
         const targetObj = resolveTargetAtPoint(hoverElement, captureType, lastMoveEvent?.clientX || 0, lastMoveEvent?.clientY || 0);
         if (targetObj) {
            const selectors = buildSelectors(targetObj.element, captureType);
            if (selectors.length) {
              navigator.clipboard.writeText(selectors[0].selector);
              showStatusLabel("Selector copied!");
            }
         }
       }
    }
  }

  function onPickPointer(event) {
    if (!captureType || captureConsumed) return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation();
  }

  function onClick(event) {
    if (!captureType || captureConsumed) return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation();
    
    const clicked = pickElementFromEvent(event) || event.target;
    const targetObj = resolveTargetAtPoint(clicked, captureType, event.clientX, event.clientY);
    
    if (targetObj) {
      recordTarget(targetObj.element, clicked, targetObj.shadowPath);
    }
  }

  function recordTarget(targetElement, clickedElement, shadowPath) {
    captureConsumed = true;
    const capture = buildCapture(targetElement, clickedElement, captureType, "standalone-inspector", shadowPath);
    const target = captureType;
    markCaptured(targetElement, captureType);
    persistCapture(target, capture);
    chrome.runtime.sendMessage({
      type: "PTR_CAPTURE_RESULT",
      target,
      capture
    }).catch(() => {});
    stopCapture();
    showPanel(null, `${target} recorded`);
  }

  // --- Element Resolving & Shadow DOM ---
  function getShadowHostAndRoot(el) {
    let current = el;
    let shadowPath = [];
    while (current) {
        if (current.getRootNode) {
            const root = current.getRootNode();
            if (root instanceof ShadowRoot) {
                const host = root.host;
                if (host) {
                    shadowPath.unshift(host.tagName.toLowerCase());
                    current = host;
                    continue;
                }
            }
        }
        break;
    }
    return shadowPath.length > 0 ? shadowPath : null;
  }

  function resolveTarget(element, targetType) {
    if (!element || element.nodeType !== Node.ELEMENT_NODE) return element;
    if (targetType === "textbox") {
      return closestEditable(element) || element;
    }
    return closestClickable(element) || element;
  }

  function resolveTargetAtPoint(element, targetType, x, y) {
    if (!element || element.nodeType !== Node.ELEMENT_NODE) return null;
    const shadowPath = getShadowHostAndRoot(element);
    let resolved = null;
    if (targetType === "textbox") {
      resolved = closestEditable(element) || findEditableNearPoint(x, y) || element;
    } else {
      resolved = closestClickable(element) || element;
    }
    return { element: resolved, shadowPath };
  }

  function pickElementFromEvent(event) {
    if (typeof document.elementsFromPoint !== "function") return event.target;
    // Walk down shadow roots if supported
    let root = document;
    let x = event.clientX;
    let y = event.clientY;
    let elements = root.elementsFromPoint(x, y);
    
    let el = elements.find(e => {
        if (!e || e.nodeType !== Node.ELEMENT_NODE) return false;
        if (e.id === PANEL_ID || e.id === HIGHLIGHT_ID || e.id === LABEL_ID) return false;
        if (safeClosest(e, `#${PANEL_ID}, #${HIGHLIGHT_ID}, #${LABEL_ID}`)) return false;
        return true;
    });

    if (el && el.shadowRoot) {
        // Dig into open shadow root
        const shadowElements = el.shadowRoot.elementsFromPoint(x, y);
        if (shadowElements && shadowElements.length > 0) {
            el = shadowElements[0];
        }
    }

    return el || event.target;
  }

  function findEditableNearPoint(x, y) {
    if (!x || !y) return null;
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
    ) || (element.getAttribute("aria-multiline") === "true" ? element : null);
  }

  function closestClickable(element) {
    let el = element;
    while(el && el.nodeType === Node.ELEMENT_NODE) {
      const tag = el.tagName.toLowerCase();
      const role = el.getAttribute("role");
      const type = el.getAttribute("type");
      if (tag === "button") return el;
      if (tag === "input" && (type === "submit" || type === "button")) return el;
      if (role === "button") return el;
      
      const ariaLabel = (el.getAttribute("aria-label") || "").toLowerCase();
      if (ariaLabel.includes("send") || ariaLabel.includes("submit") || ariaLabel.includes("gửi")) return el;
      
      el = el.parentElement;
    }
    return null;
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

  // --- Selector Builder v2 ---
  function buildCapture(targetElement, clickedElement, targetType, source = "standalone-inspector", shadowPath = null) {
    const targetSelectors = buildSelectors(targetElement, targetType);
    const clickedSelectors = clickedElement === targetElement ? [] : buildSelectors(clickedElement, targetType);
    
    const allCandidates = uniqueCandidates([...targetSelectors, ...clickedSelectors]).sort((a,b) => b.score - a.score);
    const topCandidates = allCandidates.slice(0, 10);
    const primary = topCandidates[0] ? topCandidates[0].selector : null;

    return {
      type: targetType,
      primarySelector: primary,
      selectors: topCandidates.map(c => c.selector),
      selectorCandidates: topCandidates,
      devtools: {
        source,
        frameUrl: location.href,
        shadowPath: shadowPath
      },
      element: describeElement(targetElement),
      clickedElement: describeElement(clickedElement),
      rect: rectFor(targetElement),
      fallback: {
        clickPoint: {
            xRatio: 0.5,
            yRatio: 0.5
        },
        enterToSubmit: targetType === "textbox" ? true : undefined
      },
      capturedAt: new Date().toISOString()
    };
  }

  function buildSelectors(element, targetType) {
    if (!element || element.nodeType !== Node.ELEMENT_NODE) return [];

    const tag = element.tagName.toLowerCase();
    const candidates = [];
    const id = element.getAttribute("id");
    if (id && isStableToken(id)) {
        candidates.push({ selector: `#${cssEscape(id)}`, type: "id" });
    }

    addAttrCandidate(candidates, tag, element, "data-testid");
    addAttrCandidate(candidates, tag, element, "data-test-id");
    addAttrCandidate(candidates, tag, element, "data-qa");
    addAttrCandidate(candidates, tag, element, "data-cy");

    if (targetType === "textbox") {
      addAttrCandidate(candidates, tag, element, "placeholder", true);
    }
    addAttrCandidate(candidates, tag, element, "aria-label", true);
    addAttrCandidate(candidates, tag, element, "title", true);

    if (targetType === "textbox") {
      if (element.getAttribute("role") === "textbox") candidates.push({ selector: `${tag}[role='textbox']`, type: "role" });
      if (tag === "textarea") candidates.push({ selector: "textarea", type: "tag" });
      if (tag === "input") candidates.push({ selector: inputSelector(element), type: "tag" });
      if (element.isContentEditable) candidates.push({ selector: "[contenteditable='true']", type: "attr" });
      addAttrCandidate(candidates, tag, element, "name");
    }

    if (targetType === "submit") {
      if (tag === "button") candidates.push({ selector: "button", type: "tag" });
      if (element.getAttribute("role") === "button") candidates.push({ selector: `${tag}[role='button']`, type: "role" });
      if (tag === "input") candidates.push({ selector: inputSelector(element), type: "tag" });
    }

    stableClasses(element).forEach(cls => {
      candidates.push({ selector: `.${cssEscape(cls)}`, type: "class" });
      candidates.push({ selector: `${tag}.${cssEscape(cls)}`, type: "tag+class" });
    });

    const shortPath = cssPath(element, 5);
    if (shortPath) candidates.push({ selector: shortPath, type: "css-path" });
    
    // Evaluate, Score, and Validate
    const results = [];
    for (const cand of candidates) {
        if (!canQuery(cand.selector)) continue;
        const matches = Array.from(document.querySelectorAll(cand.selector));
        const matchCount = matches.length;
        if (matchCount === 0 || !matches.includes(element)) continue;
        
        let score = 50;
        let reason = "Found selector";
        
        if (matchCount === 1) score += 30;
        else score -= 20;

        if (cand.type.startsWith("data-")) score += 25;
        if (cand.type === "id") score += 25;
        
        if (cand.selector.includes("nth-of-type")) score -= 15;
        if (cand.selector.length > 80) score -= 10;
        if (/[0-9a-f]{8,}/i.test(cand.selector)) score -= 30; // looks like hash
        
        const isVis = isVisible(element);
        if (isVis) score += 5;
        
        results.push({
            selector: cand.selector,
            type: cand.type,
            score: Math.max(0, Math.min(100, score)),
            unique: matchCount === 1,
            matchCount,
            targetType,
            visible: isVis,
            reason
        });
    }

    return results;
  }

  function addAttrCandidate(candidates, tag, element, attr, contains = false) {
    const value = element.getAttribute(attr);
    if (!value) return;
    const trimmed = value.trim();
    if (!trimmed) return;

    if (contains) {
      const token = trimmed.slice(0, 40).replace(/\s+/g, " ").trim();
      candidates.push({ selector: `${tag}[${attr}*="${cssString(token)}" i]`, type: attr });
    } else if (isStableToken(trimmed)) {
      candidates.push({ selector: `${tag}[${attr}="${cssString(trimmed)}"]`, type: attr });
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
      .filter(cls => !/[0-9a-f]{8,}/i.test(cls))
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

  // --- Utility & Storage ---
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
      schema: "provider-target-profile@2",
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

  function guessProvider(host) {
    const value = String(host || "").toLowerCase();
    if (value.includes("deepseek")) return "deepseek";
    if (value.includes("chatgpt") || value.includes("openai")) return "chatgpt";
    if (value.includes("gemini")) return "gemini";
    if (value.includes("grok") || value.includes("x.com")) return "grok";
    return value.split(".").slice(-2, -1)[0] || "custom";
  }

  function profileKey(host) {
    return `profile:${host}`;
  }

  function testProfile(profile) {
    const textbox = resolveFromSelectors(profile?.targets?.textbox?.selectors || []);
    const submit = resolveFromSelectors(profile?.targets?.submit?.selectors || []);
    clearMarks();
    if (textbox.element) markCaptured(textbox.element, "textbox");
    if (submit.element) markCaptured(submit.element, "submit");
    return {
      textbox: selectorResult(textbox, "textbox"),
      submit: selectorResult(submit, "submit")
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

  function selectorResult(result, type) {
    let score = 0;
    if (result.found) score = 90; // basic score for legacy/mock
    
    // Find the original score if it was in the profile candidates
    // Not strictly needed for a simple validation pass, but we'll try to keep format.
    
    const isVis = result.element ? isVisible(result.element) : false;
    let isEditable = false;
    let isClickable = false;
    
    if (result.element) {
        isEditable = !!closestEditable(result.element);
        isClickable = !!closestClickable(result.element);
    }
    
    return {
      found: !!result.found,
      selector: result.selector,
      score: score,
      visible: isVis,
      editable: type === "textbox" ? isEditable : undefined,
      clickable: type === "submit" ? isClickable : undefined,
      element: describeElement(result.element),
      rect: rectFor(result.element)
    };
  }

  // --- UI Rendering ---
  function markCaptured(element, type) {
    if (!element) return;
    element.classList.add(CAPTURE_CLASS);
    element.dataset.ptrCaptured = type;
    drawBox(element, type === "textbox" ? "#10b981" : "#3b82f6", type, false);
    setTimeout(() => removeElement(HIGHLIGHT_ID), 1600);
  }

  function drawBox(element, color, labelText, isHtml = false) {
    if (!element || !isVisible(element)) return;
    const rect = element.getBoundingClientRect();
    let box = document.getElementById(HIGHLIGHT_ID);
    if (!box) {
      box = document.createElement("div");
      box.id = HIGHLIGHT_ID;
      box.style.position = "fixed";
      box.style.pointerEvents = "none";
      box.style.zIndex = "2147483646";
      box.style.borderRadius = "4px";
      box.style.transition = "all 0.1s ease";
      document.documentElement.appendChild(box);
    }
    Object.assign(box.style, {
      left: `${rect.left}px`,
      top: `${rect.top}px`,
      width: `${rect.width}px`,
      height: `${rect.height}px`,
      border: `2px solid ${color}`,
      boxShadow: `0 0 0 9999px rgba(0,0,0,0.4)`
    });
    
    if (labelText) {
      showStatusLabel(labelText, isHtml);
      // Position label near the box
      const label = document.getElementById(LABEL_ID);
      if (label) {
          let lTop = rect.bottom + 8;
          if (lTop + label.offsetHeight > window.innerHeight) {
              lTop = rect.top - label.offsetHeight - 8;
          }
          label.style.top = `${Math.max(8, lTop)}px`;
          label.style.left = `${Math.max(8, rect.left)}px`;
      }
    }
  }

  function showStatusLabel(text, isHtml = false) {
    let label = document.getElementById(LABEL_ID);
    if (!label) {
      label = document.createElement("div");
      label.id = LABEL_ID;
      label.style.position = "fixed";
      label.style.left = "16px";
      label.style.top = "16px";
      label.style.zIndex = "2147483647";
      label.style.background = "#1e293b";
      label.style.color = "#f8fafc";
      label.style.font = "12px system-ui, sans-serif";
      label.style.padding = "10px 12px";
      label.style.borderRadius = "6px";
      label.style.boxShadow = "0 10px 25px rgba(0,0,0,0.5)";
      label.style.pointerEvents = "none";
      label.style.border = "1px solid #334155";
      label.style.maxWidth = "320px";
      document.documentElement.appendChild(label);
    }
    if (isHtml) {
        label.innerHTML = text;
    } else {
        label.textContent = text;
    }
  }

  function showPanel(preferredTarget = null, statusText = "") {
    removeElement(PANEL_ID);
    const panel = document.createElement("div");
    panel.id = PANEL_ID;
    panel.style.position = "fixed";
    panel.style.right = "24px";
    panel.style.top = "24px";
    panel.style.zIndex = "2147483647";
    panel.style.width = "280px";
    panel.style.background = "#0f172a";
    panel.style.color = "#f8fafc";
    panel.style.border = "1px solid #334155";
    panel.style.borderRadius = "8px";
    panel.style.boxShadow = "0 12px 40px rgba(0,0,0,0.5)";
    panel.style.font = "13px system-ui, sans-serif";
    panel.style.padding = "14px";

    const status = statusText || (preferredTarget ? `Ready to record ${preferredTarget}` : "Record textbox or submit");
    panel.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:12px;">
        <strong style="font-size:14px;color:#e2e8f0;">Inspector Panel</strong>
        <button data-ptr-close style="border:0;background:transparent;color:#94a3b8;cursor:pointer;font-size:16px;">×</button>
      </div>
      <div style="color:#94a3b8;margin-bottom:12px;font-size:12px;">${escapeHtml(status)}</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
        <button data-ptr-record="textbox" style="${buttonStyle("#10b981", preferredTarget === "textbox")}">Record Textbox</button>
        <button data-ptr-record="submit" style="${buttonStyle("#3b82f6", preferredTarget === "submit")}">Record Submit</button>
      </div>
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
      "background:" + (active ? color : "transparent"),
      "color:" + (active ? "#fff" : color),
      "border-radius:6px",
      "padding:8px 10px",
      "cursor:pointer",
      "font:12px system-ui,sans-serif",
      "font-weight:600"
    ].join(";");
  }

  function escapeHtml(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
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
    return /^[A-Za-z_][A-Za-z0-9_-]{1,80}$/.test(value) && !/[0-9a-f]{8,}/i.test(value);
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

  function uniqueCandidates(candidates) {
    const seen = new Set();
    const result = [];
    for (const cand of candidates) {
      if (!seen.has(cand.selector)) {
        seen.add(cand.selector);
        result.push(cand);
      }
    }
    return result;
  }
})();
