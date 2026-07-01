// Swarm Content Script (Upgraded v2)
// SILENCED: console.log("Swarm Worker Content Script Loaded");

// ========================================
// GPT SELECTORS & HELPERS
// ========================================

// ========================================
// TTL TIMER (Auto-suicide after 15 mins)
// ========================================
let ttlTimer = null;
const TTL_MS = 15 * 60 * 1000; // 15 mins

function resetDeathTimer() {
    if (ttlTimer) clearTimeout(ttlTimer);
    ttlTimer = setTimeout(() => {
        console.warn("[Swarm] TTL Expired (15 mins idle). Committing tab suicide to save RAM...");
        chrome.runtime.sendMessage({ action: "KILL_THIS_TAB" }); // Removed tabId: null
    }, TTL_MS);
}

// Start immediately when tab loads
resetDeathTimer();

let currentMissionId = null;
let currentTaskId = null;
let currentSubmitEnabled = true;
let streamHarvested = false; // Prevent duplicate harvest (stream vs DOM)

function isTaskBoundContext() {
    return !!currentMissionId && !!currentTaskId;
}

// ========================================
// CHATGPT MONITOR INJECTION (Background Tab Support)
// ========================================

function injectChatGPTMonitor() {
    if (document.getElementById("swarm-chatgpt-monitor")) return;
    const s = document.createElement("script");
    s.id = "swarm-chatgpt-monitor";
    s.src = chrome.runtime.getURL("chatgpt_monitor.js");
    (document.head || document.documentElement).appendChild(s);
    s.onload = () => s.remove();
    // SILENCED: console.log("[Swarm] ChatGPT Monitor injected for stream-based harvest.");
}

// Inject monitor on load
injectChatGPTMonitor();

const GPT_INPUT_SELECTORS = [
    'div#prompt-textarea[contenteditable="true"]', // Modern ChatGPT (ProseMirror)
    '#prompt-textarea[contenteditable="true"]',
    'div.ProseMirror[contenteditable="true"]',
    'textarea#prompt-textarea[data-id="root"]',    // Legacy or fallback
    'textarea[data-id="root"]',
    '#prompt-textarea',
    'textarea[placeholder*="Hỏi bất kỳ"]',          // Vietnamese
    'textarea[placeholder*="Message"]',            // English
    'textarea'
];

const GPT_SEND_BUTTON_SELECTORS = [
    'button[data-testid="send-button"]',           // Most reliable
    '[data-testid="send-button"]',
    'form button[type="submit"]',                   // Structural fallback
    'form button:has(svg)',                         // Logic-based fallback
    'form button'                                   // Last resort
];

function isVisible(el) {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length) && style.visibility !== 'hidden' && style.display !== 'none';
}

// ========================================
// DOM CACHE LAYER (lookup-only; không đụng cơ chế gõ/inject)
// ========================================

const _domCache = {
    input: null, inputSel: null,
    send: null, sendSel: null
};

function _isAlive(el) {
    return !!(el && document.body.contains(el) && isVisible(el));
}

function _isStopButton(btn) {
    try {
        return (btn.innerText || '').includes('Stop') || !!btn.querySelector('svg circle');
    } catch (e) {
        return false;
    }
}

function _getCached(selectors, slot, acceptFn) {
    const elKey = (slot === "input") ? "input" : "send";
    const selKey = (slot === "input") ? "inputSel" : "sendSel";

    const cachedEl = _domCache[elKey];

    // 1) Dùng element cached nếu còn sống + pass accept()
    if (cachedEl && _isAlive(cachedEl) && acceptFn(cachedEl)) {
        return cachedEl;
    }

    // 2) Fast path: thử selector lần trước hit
    const lastSel = _domCache[selKey];
    if (lastSel) {
        try {
            const fastEl = document.querySelector(lastSel);
            if (acceptFn(fastEl)) {
                _domCache[elKey] = fastEl;
                return fastEl;
            }
        } catch (e) { }
    }

    // 3) Full scan như cũ
    for (const selector of selectors) {
        try {
            const el = document.querySelector(selector);
            if (acceptFn(el)) {
                _domCache[elKey] = el;
                _domCache[selKey] = selector; // remember last-hit selector
                return el;
            }
        } catch (e) { }
    }

    // Miss
    _domCache[elKey] = null;
    return null;
}

function findGPTTextarea() {
    // Giữ tiêu chí cũ: element tồn tại + visible
    const el = _getCached(GPT_INPUT_SELECTORS, "input", (element) => element && isVisible(element));
    if (el) return el;

    return null;
}

function findGPTSendButton() {
    // Giữ tiêu chí cũ: visible + !disabled + tránh Stop
    const el = _getCached(GPT_SEND_BUTTON_SELECTORS, "send", (element) => {
        if (!element) return false;
        if (!isVisible(element)) return false;
        if (element.disabled) return false;
        if (_isStopButton(element)) return false;
        return true;
    });

    if (el) return el;

    return null;
}

function isGPTGenerating() {
    // Robust checks from v2
    const stopButton = document.querySelector('button[data-testid="stop-button"]') ||
        document.querySelector('button[aria-label="Stop generating"]') ||
        document.querySelector('button:has(rect[x="7"][y="7"])') || // Square icon
        document.querySelector('button:has(svg circle)');           // Loading spinner/circle

    if (stopButton && isVisible(stopButton)) return true;

    // Class-based indicators
    if (document.querySelector('.result-streaming')) return true;

    // If Send button is disabled AND implies loading? 
    // (Careful: empty input also disables send. Only trust this if stop button logic fails but we suspect activity)

    return false;
}

async function waitForGPTReady(timeoutMs = 60000) {
    const startTime = Date.now();
    while (Date.now() - startTime < timeoutMs) {
        if (!isGPTGenerating()) return true;
        await new Promise(r => setTimeout(r, 1000));
    }
    console.warn("Timeout waiting for GPT to finish.");
    return false;
}

async function sleep(ms) {
    return new Promise(r => setTimeout(r, ms));
}

// ========================================
// UI FEEDBACK (Badge & Notify)
// ========================================

function showNotification(text) {
    let div = document.getElementById('swarm-notify');
    if (!div) {
        div = document.createElement('div');
        div.id = 'swarm-notify';
        Object.assign(div.style, {
            position: 'fixed', top: '8px', right: '8px',
            backgroundColor: '#10a37f', color: 'white',
            padding: '4px 10px', borderRadius: '3px',
            zIndex: '999999', fontFamily: 'sans-serif',
            fontSize: '10px', fontWeight: '500', lineHeight: '1.2',
            boxShadow: '0 2px 5px rgba(0,0,0,0.2)',
            transition: 'opacity 0.3s ease',
            pointerEvents: 'none',
            display: 'none'
        });
        document.body.appendChild(div);
    }
    div.innerText = text;
    div.style.display = 'block';
    div.style.opacity = '1';

    // UI Tint for Muted mode
    if (text.includes('Injecting') && !currentSubmitEnabled) {
        div.style.backgroundColor = '#6e6e6e'; // Muted Gray
        div.innerText = "📥 Task Received (MUTED): Injecting...";
    } else if (text.includes('Injecting')) {
        div.style.backgroundColor = '#10a37f'; // GPT Green
    } else {
        div.style.backgroundColor = '#3d3d3d'; // Dark
    }

    setTimeout(() => { 
        div.style.opacity = '0'; 
        setTimeout(() => { if (div.style.opacity === '0') div.style.display = 'none'; }, 300);
    }, 3000);
}

let currentRole = null;

const LOGO_SVG = `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M22.28 9.82a5.98 5.98 0 0 0-.51-4.91 6.04 6.04 0 0 0-4-2.83 6.03 6.03 0 0 0-5.49 1.23 6 6 0 0 0-4.28-1.77 6.06 6.06 0 0 0-5.18 3.16 6.06 6.06 0 0 0 1.07 6.73 6.03 6.03 0 0 0 .52 4.91 6.05 6.05 0 0 0 4.02 2.81 6.01 6.01 0 0 0 5.49-1.25A6.05 6.05 0 0 0 18.2 19.3a6.06 6.06 0 0 0 5.18-3.16 6.06 6.06 0 0 0-1.1-6.32zM12 13.52l-3.99-2.29 3.99-2.29 3.99 2.29-3.99 2.29z" fill="white"/></svg>`;

function updateSwarmBadge(role) {
    currentRole = role;
    let badge = document.getElementById('swarm-badge');
    if (!role) {
        if (badge) badge.style.display = 'none';
        return;
    }

    chrome.runtime.sendMessage({ action: "IS_PIP" }, (res) => {
        const isPip = !!(res && res.isPip);
        
        if (!badge) {
            badge = document.createElement('div');
            badge.id = 'swarm-badge';
            Object.assign(badge.style, {
                position: 'fixed', 
                color: 'white', padding: '6px 14px',
                zIndex: '999998', fontFamily: 'monospace', fontSize: '12px',
                fontWeight: 'bold', border: '1px solid rgba(255,255,255,0.2)',
                boxShadow: '0 4px 12px rgba(0,0,0,0.5)',
                pointerEvents: 'auto', transition: 'all 0.3s ease',
                display: 'flex', alignItems: 'center', gap: '8px',
                cursor: 'default', userSelect: 'none'
            });
            document.body.appendChild(badge);
        }

        // Anchor to Top-Left in PiP mode for stability during resize
        if (isPip) {
            Object.assign(badge.style, {
                bottom: 'auto', right: 'auto',
                top: '20px', left: '20px',
                borderRadius: '12px'
            });
        } else {
            Object.assign(badge.style, {
                top: 'auto', left: 'auto',
                bottom: '20px', right: '20px',
                borderRadius: '100px'
            });
        }

        badge.style.display = 'flex';
        badge.style.backgroundColor = role.includes('hub') ? '#ff4b4b' : '#3d3d3d';

        let controls = "";
        if (isPip) {
            controls = `
                <div style="display: flex; gap: 4px; align-items: center; background: rgba(0,0,0,0.2); border-radius: 8px; padding: 2px 6px; margin-right: 4px;">
                    <button class="sw-r" data-dw="-100" title="Narrow">◀</button>
                    <button class="sw-r" data-dw="100" title="Wide">▶</button>
                    <span style="color: rgba(255,255,255,0.2); font-size: 10px;">|</span>
                    <button class="sw-r" data-dh="-100" title="Short">▲</button>
                    <button class="sw-r" data-dh="100" title="Tall">▼</button>
                </div>
            `;
        }

        badge.innerHTML = `
            <div style="display: flex; align-items: center; gap: 6px;">
                ${LOGO_SVG}
                <span style="opacity: 0.9;">${String(role).toUpperCase()}</span>
            </div>
            ${controls}
            <div id="swarm-pip-btn" style="
                background: rgba(255,255,255,0.15); 
                border: 1px solid rgba(255,255,255,0.2); 
                border-radius: 6px; 
                width: 24px; height: 24px;
                display: flex; align-items: center; justify-content: center;
                cursor: pointer; 
                transition: all 0.2s ease;
                font-size: 14px;
            " title="Toggle Picture-in-Picture">📌</div>
        `;

        // Attach resize listeners
        badge.querySelectorAll('.sw-r').forEach(btn => {
            Object.assign(btn.style, {
                background: 'none', border: 'none', color: 'white', 
                cursor: 'pointer', padding: '2px 4px', fontSize: '13px',
                opacity: '0.7', transition: 'opacity 0.2s'
            });
            btn.onmouseover = () => btn.style.opacity = '1';
            btn.onmouseout = () => btn.style.opacity = '0.7';
            btn.onclick = (e) => {
                e.stopPropagation();
                const dw = parseInt(btn.getAttribute('data-dw') || '0');
                const dh = parseInt(btn.getAttribute('data-dh') || '0');
                chrome.runtime.sendMessage({ action: "RESIZE_PIP", widthDelta: dw, heightDelta: dh });
            };
        });

        const pipBtn = badge.querySelector('#swarm-pip-btn');
        if (pipBtn) {
            pipBtn.onmouseover = () => { pipBtn.style.background = 'rgba(255,255,255,0.3)'; pipBtn.style.transform = 'scale(1.1)'; };
            pipBtn.onmouseout = () => { pipBtn.style.background = 'rgba(255,255,255,0.15)'; pipBtn.style.transform = 'scale(1)'; };
            pipBtn.onclick = (e) => {
                e.stopPropagation();
                pipBtn.style.opacity = '0.5';
                chrome.runtime.sendMessage({ action: "TOGGLE_PIP", options: { noFocus: true } }, () => {
                    pipBtn.style.opacity = '1';
                    updateSwarmBadge(role); // Refresh for PiP state
                });
            };
        }
    });
}



// ========================================
// CORE INJECTION LOGIC
// ========================================

// State

async function injectPrompt(text, autoSend = true) {
    // Force extra newlines for Draft injection to ensure cursor is on a new line
    // We add a zero-width space \u200B at the end to prevent the editor from stripping trailing newlines
    if (!autoSend) {
        text = text.trimEnd() + "\n\u200B";
    }
    const inputEl = findGPTTextarea();
    if (!inputEl) {
        console.error("[Swarm] ChatGPT Textarea not found! Unlocking...");
        chrome.runtime.sendMessage({ action: "UNLOCK" });
        return;
    }

    // Wait if busy
    const ready = await waitForGPTReady();
    if (!ready) {
        console.warn("[Swarm] GPT stuck generating. Unlocking...");
        chrome.runtime.sendMessage({ action: "UNLOCK" });
        return;
    }

    showNotification("📥 Task Received: Injecting...");

    // ========================================
    // IMAGE EXTRACTION & PASTE MOCKING
    // ========================================
    let imageUrls = [];
    text = text.replace(/\[OPENCLAW_IMAGE:\s*(data:image\/[^;]+;base64,[^\]]+)\]/g, (match, url) => {
        imageUrls.push(url);
        return ""; // Remove from text
    }).trim();

    inputEl.focus();
    await sleep(100);

    if (imageUrls.length > 0) {
        showNotification("🎨 Pasting Image...");
        for (const dataUrl of imageUrls) {
            try {
                const arr = dataUrl.split(',');
                const mime = arr[0].match(/:(.*?);/)[1];
                const bstr = atob(arr[1]);
                let n = bstr.length;
                const u8arr = new Uint8Array(n);
                while (n--) {
                    u8arr[n] = bstr.charCodeAt(n);
                }
                const blob = new Blob([u8arr], { type: mime });
                const ext = mime.split('/')[1] || "png";
                const file = new File([blob], `image.${ext}`, { type: mime });

                const dt = new DataTransfer();
                dt.items.add(file);

                const pasteEvent = new ClipboardEvent('paste', {
                    bubbles: true,
                    cancelable: true,
                    clipboardData: dt
                });

                inputEl.dispatchEvent(pasteEvent);
                await sleep(500); // Give ChatGPT UI time to process the image attachment
            } catch (err) {
                console.error("[Swarm] Failed to paste image:", err);
            }
        }
    }

    // Smart Typing
    if (inputEl.isContentEditable) {
        // Clear
        document.execCommand('selectAll', false, null);
        document.execCommand('delete', false, null);

        // Insert
        if (text) {
            document.execCommand('insertText', false, text);
            inputEl.dispatchEvent(new InputEvent('input', { bubbles: true, data: text, inputType: 'insertText' }));
        }

        // 4. Click Send (Only if autoSend is true)
        if (autoSend) {
            // INCREASED: Wait up to 5s (instead of 2s) for Send button to become active.
            // Large aggregated results can cause UI lag/busy state.
            const maxWaitTime = imageUrls.length > 0 ? 15000 : 5000;
            const pollInterval = 250;
            let elapsed = 0;

            const trySend = () => {
                const sendBtn = findGPTSendButton();
                // Check if button is actively disabled (meaning backend is uploading the image or processing text)
                const isDisabled = sendBtn ? (sendBtn.disabled || sendBtn.hasAttribute('disabled')) : false;

                if (sendBtn && !isDisabled) {
                    console.log("[Swarm] Send button is active. Clicking Send...");
                    sendBtn.click();
                    monitorProgress();
                    chrome.runtime.sendMessage({ action: "RESTORE_FOCUS" });
                } else if (elapsed < maxWaitTime) {
                    elapsed += pollInterval;
                    setTimeout(trySend, pollInterval);
                } else {
                    console.log("[Swarm] Send button not found or still disabled, forcing Enter...");
                    // Ensure focus before Enter
                    inputEl.focus();
                    const enterEvent = new KeyboardEvent('keydown', {
                        bubbles: true, cancelable: true, keyCode: 13, key: 'Enter'
                    });
                    inputEl.dispatchEvent(enterEvent);
                    monitorProgress();
                    chrome.runtime.sendMessage({ action: "RESTORE_FOCUS" });
                }
            };
            setTimeout(trySend, 300);
        } else {
            console.log("[Swarm] Draft Injected. Auto-send skipped.");
        }
    }

    // ========================================
    // HARVEST LOGIC
    // ========================================

    let isWorking = false;
    let checkInterval = null;

    function monitorProgress() {
        if (isWorking) return;
        isWorking = true;
        console.log("[Swarm] Monitoring progress (Robust 2-Phase)...");

        // Phase 1: Wait for Generation to START
        // We use isGPTGenerating() which checks for Stop button OR .result-streaming
        let attempts = 0;
        const startInterval = setInterval(() => {
            attempts++;
            const generating = isGPTGenerating();

            // If generating, we are executing!
            if (generating) {
                clearInterval(startInterval);
                console.log("[Swarm] Generation STARTED. Waiting for completion...");
                waitForCompletion();
                return;
            }

            // Timeout logic
            if (attempts > 20) {
                // Maybe it was instant? Check if Send button is ready
                const sendBtn = findGPTSendButton(); // Use robust helper
                if (sendBtn) {
                    console.warn("[Swarm] Generation didn't seem to start (or was instant). Proceeding to check result...");
                    clearInterval(startInterval);
                    waitForCompletion();
                }
            }
        }, 500);

        function waitForCompletion() {
            checkInterval = setInterval(() => {
                const generating = isGPTGenerating();

                // OPTIONAL: We can check Send button as a secondary signal, 
                // but v2 logic relies primarily on "not generating".
                // We use a relaxed check: If NOT generating, we are likely done.
                if (!generating) {
                    // Double check after small buffer to avoid "blinking" state
                    setTimeout(() => {
                        if (!isGPTGenerating()) {
                            clearInterval(checkInterval);
                            isWorking = false;
                            console.log("[Swarm] Generation COMPLETED (Robust).");
                            harvestResult();
                        }
                    }, 500); // 500ms stability check
                }
            }, 1000);
        }
    }

    function harvestResult() {
        // ✅ GUARD: Prevent duplicate harvest if stream already harvested
        if (streamHarvested) {
            console.log("[Swarm] DOM harvest skipped (stream already harvested).");
            isWorking = false;
            return;
        }

        // ✅ GUARD: Don't harvest if mission/task already reset (stream beat us)
        if (!currentMissionId && !currentTaskId) {
            console.log("[Swarm] DOM harvest skipped (no active mission/task).");
            isWorking = false;
            return;
        }

        console.log("[Swarm] Harvesting (Robust Mode)...");
        showNotification("📤 Harvested! Sending to Host...");

        // 1. Find the last assistant turn using robust selector from Reference
        const turns = [...document.querySelectorAll('article[data-testid^="conversation-turn-"]')];
        const lastAssistantTurn = turns.reverse().find(t =>
            t.querySelector('[data-message-author-role="assistant"]')
        );

        if (!lastAssistantTurn) {
            console.error("[Swarm] No assistant turn found.");
            return;
        }

        // 2. Extract Text precisely
        const prose = lastAssistantTurn.querySelector('.markdown, .prose');
        let capturedText = "";

        if (prose) {
            // Use textContent instead of innerText (Reference Logic)
            capturedText = prose.textContent.trim();
        }

        // Safety Net / Fallback
        if (!capturedText) {
            const rawTurnText = lastAssistantTurn.innerText.trim();
            capturedText = rawTurnText;
        }

        if (!capturedText) {
            console.error("[Swarm] Harvest failed: Empty content.");
            return;
        }

        console.log("[Swarm] Sending harvest result:", capturedText.substring(0, 50) + "...");

        chrome.runtime.sendMessage({
            action: "HARVEST",
            content: capturedText,
            mission_id: currentMissionId, // Send it back!
            task_id: currentTaskId        // Send Task ID back!
        });
        currentMissionId = null; // Reset after send
        currentTaskId = null;
    }

    function fallbackHarvest() {
        // Old simple logic as last resort
        const messages = document.querySelectorAll('[data-message-author-role="assistant"]');
        if (messages.length > 0) {
            const lastMsg = messages[messages.length - 1];
            chrome.runtime.sendMessage({
                action: "HARVEST",
                content: lastMsg.innerText
            });
        }
    }
}

// ========================================
// STREAM HARVEST BRIDGE (postMessage from Monitor)
// This bridge handles both FINAL results (DONE) and REAL-TIME chunks (PARTIAL).
// By handling both here, we ensure that streaming and harvesting use the 
// same data pipeline and security guards (mission_id/task_id check).
// ========================================

window.addEventListener("message", (e) => {
    if (e.source !== window) return;
    const type = e.data?.type;
    if (type !== "SWARM_MONITOR_DONE" && type !== "SWARM_MONITOR_PARTIAL") return;

    const text = (e.data.text || "").trim();
    if (!text) return;

    if (type === "SWARM_MONITOR_PARTIAL") {
        // Stream Sync (Real-time side-care)
        // NOTE: We send snapshot even if currentMissionId is null to support manual chat sync.
        // To restrict to only swarm-assigned tasks, add: if (!currentMissionId) return;
        const isTaskBound = isTaskBoundContext();
        chrome.runtime.sendMessage({
            action: "STREAM_SYNC",
            kind: "snapshot",
            text: text,
            stream_id: e.data.conversationId ? `gpt_${e.data.conversationId}` : null,
            mission_id: isTaskBound ? currentMissionId : null,
            task_id: isTaskBound ? currentTaskId : null
        });
        if (typeof resetDeathTimer === 'function') resetDeathTimer(); // TTL Reset on manual/stream activity
        return;
    }

    // SWARM_MONITOR_DONE logic
    // Final stream sync
    const isTaskBound = isTaskBoundContext();
    chrome.runtime.sendMessage({
        action: "STREAM_SYNC",
        kind: "done",
        text: text,
        stream_id: e.data.conversationId ? `gpt_${e.data.conversationId}` : null,
        mission_id: isTaskBound ? currentMissionId : null,
        task_id: isTaskBound ? currentTaskId : null
    });
    if (typeof resetDeathTimer === 'function') resetDeathTimer(); // TTL Reset on activity end

    // Guard: Only harvest if we have active mission/task (prevent capturing user's manual chats)
    if (!currentMissionId && !currentTaskId) return;

    // Guard: Prevent duplicate harvest (stream arrives before DOM harvest)
    if (streamHarvested) return;
    streamHarvested = true;

    console.log("[Swarm] Stream harvest received (background-safe):", text.substring(0, 100) + "...");

    chrome.runtime.sendMessage({
        action: "HARVEST",
        content: text,
        mission_id: currentMissionId,
        task_id: currentTaskId
    });

    // Reset state (same as DOM harvest)
    currentMissionId = null;
    currentTaskId = null;
});

// ========================================
// MESSAGE LISTENER
// ========================================

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.action === "INJECT_PROMPT") {
        currentMissionId = request.mission_id || null; // Capture Mission ID
        currentTaskId = request.task_id || null;       // Capture Task ID
        currentSubmitEnabled = (typeof request.submit_enabled !== 'undefined') ? request.submit_enabled : true;

        // Honor pressEnter flag (default true if missing)
        const autoSend = (typeof request.pressEnter !== 'undefined') ? request.pressEnter : true;

        streamHarvested = false; // Reset duplicate guard for new task
        if (typeof resetDeathTimer === 'function') resetDeathTimer(); // TTL Reset
        injectPrompt(request.text, autoSend).then(() => {
            console.log("[Swarm] Injection complete.");
        });
        sendResponse({ success: true }); // Respond immediately
    }
    if (request.action === "INJECT_DRAFT") {
        console.log("[Swarm] Injecting Draft...");
        injectPrompt(request.text, false).then(() => {
            console.log("[Swarm] Draft Injected.");
        });
        sendResponse({ success: true });
    }
    if (request.action === "SET_ROLE") {
        updateSwarmBadge(request.role);
        if (typeof resetDeathTimer === 'function') resetDeathTimer(); // TTL Reset on connection
    }
    if (request.action === "CLEAR_SESSION") {
        currentMissionId = null;
        currentTaskId = null;
        console.log("[Swarm] Session cleared via UNLOCK signal.");
    }
    if (request.action === "PING") {
        sendResponse({ status: "pong" });
    }
    if (request.type === "PIP_CHANGED") {
        updateSwarmBadge(currentRole);
    }
});

// Initial role check & Reconnection signal
chrome.runtime.sendMessage({ action: "GET_STATE" }, (state) => {
    if (state && state.role && state.isRegistered) {
        updateSwarmBadge(state.role);
        showNotification("🐝 Swarm Connected (" + state.role + ")");
    } else {
        // QUICK CONNECT: Check if we are a newly opened tab waiting for registration
        chrome.storage.local.get(['pendingRegistration'], (data) => {
            if (data.pendingRegistration) {
                const { url, role } = data.pendingRegistration;
                if (window.location.href.includes(url) || url.includes(window.location.host)) {
                    console.log("[Swarm] Found pending registration intent for this tab. Auto-connecting...");
                    chrome.runtime.sendMessage({
                        action: "CONNECT_WORKER",
                        role: role
                    }, (response) => {
                        if (response && response.success) {
                            updateSwarmBadge(role);
                            showNotification("🚀 Auto-Connected: " + role);
                            
                            // NEW: Handle Auto-PiP if requested
                            if (data.pendingRegistration.autoPip) {
                                chrome.runtime.sendMessage({ action: "TOGGLE_PIP", options: { noFocus: true } });
                            }

                            // Clear intent
                            chrome.storage.local.remove(['pendingRegistration']);
                        }
                    });
                }
            }
        });
    }
});

// Heartbeat to keep connection fresh
// Heartbeat to keep connection fresh
const heartbeatInterval = setInterval(() => {
    if (!chrome.runtime?.id) {
        clearInterval(heartbeatInterval);
        return;
    }
    chrome.runtime.sendMessage({ action: "PING" }).catch(() => {
        // Ignore errors, likely just disconnected
    });
}, 10000);
