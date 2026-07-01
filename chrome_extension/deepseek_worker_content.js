// deepseek_worker_content.js
(() => {
    // ===== Swarm contract state =====
    let currentMissionId = null;
    let currentTaskId = null;
    let submitEnabled = true;
    let streamHarvested = false;
    let currentManualStreamId = null;

    // ===== TTL TIMER (Auto-suicide after 15 mins) =====
    let ttlTimer = null;
    const TTL_MS = 15 * 60 * 1000; // 15 mins

    function resetDeathTimer() {
        if (ttlTimer) clearTimeout(ttlTimer);
        ttlTimer = setTimeout(() => {
            console.warn("[Swarm] TTL Expired (15 mins idle). Committing tab suicide to save RAM...");
            chrome.runtime.sendMessage({ action: "KILL_THIS_TAB" });
        }, TTL_MS);
    }
    resetDeathTimer(); // Start timer immediately upon load

    // ===== Helpers =====
    function resetTask(missionId, taskId, submit_enabled) {
        currentMissionId = missionId ?? null;
        currentTaskId = taskId ?? null;
        submitEnabled = submit_enabled !== false;
        streamHarvested = false;
        currentManualStreamId = null;
    }

    function canHarvest() {
        return !!currentMissionId && !!currentTaskId && !streamHarvested;
    }

    function isTaskBoundContext() {
        return !!currentMissionId && !!currentTaskId;
    }

    function getActiveStreamId(payloadStreamId) {
        if (isTaskBoundContext()) {
            return payloadStreamId;
        }
        if (!currentManualStreamId) {
            currentManualStreamId = `deepseek_${Date.now()}`;
        }
        return currentManualStreamId;
    }

    function sendHarvest(text) {
        if (!canHarvest()) return;
        streamHarvested = true;

        showNotification("📤 Harvested! Sending to Host...");

        chrome.runtime.sendMessage({
            action: "HARVEST",
            content: text ?? "",
            mission_id: currentMissionId,
            task_id: currentTaskId,
        });

        currentMissionId = null;
        currentTaskId = null;
        currentManualStreamId = null;
    }

    // ===== UI Feedback (Ported from content.js) =====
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

        // UI Tint for Muted mode or specific actions
        if (text.includes('Injecting') && !submitEnabled) {
            div.style.backgroundColor = '#6e6e6e'; // Muted Gray
            div.innerText = "📥 Task Received (MUTED): Injecting...";
        } else if (text.includes('Injecting')) {
            div.style.backgroundColor = '#10a37f'; // Green
        } else {
            div.style.backgroundColor = '#3d3d3d'; // Dark
        }

        setTimeout(() => { 
            if (div) {
                div.style.opacity = '0'; 
                setTimeout(() => { if (div.style.opacity === '0') div.style.display = 'none'; }, 300);
            }
        }, 3000);
    }

    let currentRole = null;

    const LOGO_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M12 2C6.47 2 2 6.47 2 12c0 4.42 2.87 8.17 6.84 9.39.25.08.5-.12.5-.38V18.6c-2.3 0-2.8-1.1-2.8-1.1-.38-.96-.92-1.22-.92-1.22-.75-.51.06-.5.06-.5.83.06 1.27.85 1.27.85.74 1.25 1.94.89 2.4.68.08-.53.29-.89.52-1.1-1.84-.21-3.77-.92-3.77-4.1 0-.91.32-1.65.85-2.23-.09-.21-.37-1.05.08-2.18 0 0 .7-.22 2.3.85.67-.19 1.38-.28 2.08-.28s1.41.09 2.08.28c1.6-1.07 2.3-.85 2.3-.85.45 1.13.17 1.97.08 2.18.53.58.85 1.32.85 2.23 0 3.19-1.94 3.88-3.78 4.09.3.26.57.77.57 1.55v2.3c0 .26.25.46.5.38C19.13 20.17 22 16.42 22 12c0-5.53-4.47-10-10-10z" fill="#2D5AFE"/></svg>`;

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



    // ===== Bridge: page(injected) -> content =====
    window.addEventListener("message", (event) => {
        const data = event?.data;
        if (!data || typeof data !== "object") return;

        // DeepSeek injected monitor emits this when response captured
        if (data.type === "DEEPSEEK_STREAM_CAPTURED") {
            const payload = data.payload || {};
            const text = payload.responseText ?? payload.fullText ?? payload.text ?? payload.content ?? "";

            // Final completion sync
            const isTaskBound = isTaskBoundContext();
            chrome.runtime.sendMessage({
                action: "STREAM_SYNC",
                kind: "done",
                text: text,
                stream_id: getActiveStreamId(payload.streamId),
                mission_id: isTaskBound ? currentMissionId : null,
                task_id: isTaskBound ? currentTaskId : null
            });

            if (text && canHarvest()) sendHarvest(text);
            return;
        }

        if (data.type === "DEEPSEEK_STREAM_PARTIAL") {
            const payload = data.payload || {};
            // For live streaming, we send the full current responseText as a snapshot/delta
            // NOTE: We allow syncing even without mission_id to support manual chat logging.
            // To restrict, add: if (!canHarvest()) return;

            const isTaskBound = isTaskBoundContext();
            chrome.runtime.sendMessage({
                action: "STREAM_SYNC",
                kind: "snapshot",
                text: payload.responseText || "",
                stream_id: getActiveStreamId(payload.streamId),
                mission_id: isTaskBound ? currentMissionId : null,
                task_id: isTaskBound ? currentTaskId : null
            });
            if (typeof resetDeathTimer === 'function') resetDeathTimer(); // Keep alive while streaming
            return;
        }

        // Optional: if you want to support DOM fallback completion signal
        if (data.type === "DEEPSEEK_MONITOR_DONE") {
            const text = data.text ?? "";
            if (typeof resetDeathTimer === 'function') resetDeathTimer(); // TTL Reset on finish
            if (text && canHarvest()) sendHarvest(text);
        }
    });

    // ===== Inbound: background -> content =====
    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
        if (!msg || typeof msg !== "object") return;

        if (msg.action === "PING") {
            sendResponse?.({ status: "pong", provider: "deepseek" });
            return true;
        }

        if (msg.type === "PIP_CHANGED") {
            updateSwarmBadge(currentRole);
        }

        if (msg.action === "SET_ROLE") {
            updateSwarmBadge(msg.role);
            resetDeathTimer(); // TTL Reset on connection
            sendResponse?.({ ok: true });
            return true;
        }

        if (msg.action === "CLEAR_SESSION") {
            currentMissionId = null;
            currentTaskId = null;
            console.log("[Swarm] DeepSeek session cleared via UNLOCK signal.");
            return true;
        }

        if (msg.action === "INJECT_PROMPT") {
            const { text, mission_id, task_id, submit_enabled, pressEnter } = msg;
            const autoSend = (typeof pressEnter !== 'undefined') ? pressEnter : true;

            resetTask(mission_id, task_id, submit_enabled);
            resetDeathTimer(); // TTL Reset

            showNotification("📥 Task Received: Injecting...");

            // Send prompt to injected page-context injector:
            window.postMessage(
                { type: "DEEPSEEK_PROMPT_SEND", text: text ?? "", submitEnabled, autoSend },
                "*"
            );

            sendResponse?.({ ok: true });
            return true;
        }
    });

    // Listen for completion from prompt injector
    window.addEventListener("message", (e) => {
        if (e.source !== window) return;
        if (e.data?.type === "DEEPSEEK_INJECTION_DONE") {
            chrome.runtime.sendMessage({ action: "RESTORE_FOCUS" });
        }
    });

    // ===== Bootstrap: inject required page scripts (monitor + injector) =====
    function injectScript(file) {
        try {
            const s = document.createElement("script");
            s.src = chrome.runtime.getURL(file);
            s.async = false;
            (document.head || document.documentElement).appendChild(s);
            s.onload = () => s.remove();
        } catch (e) {
            // ignore
        }
    }

    // Inject monitor and injector
    injectScript("deepseek_stream_monitor.js");
    injectScript("deepseek_prompt_injector.js");

    // Initial role check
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
                        console.log("[Swarm] Found pending registration intent (DeepSeek). Auto-connecting...");
                        chrome.runtime.sendMessage({ action: "CONNECT_WORKER", role: role }, (response) => {
                            if (response && response.success) {
                                updateSwarmBadge(role);
                                showNotification("🚀 Auto-Connected: " + role);
                                
                                // NEW: Handle Auto-PiP if requested
                                if (data.pendingRegistration.autoPip) {
                                    chrome.runtime.sendMessage({ action: "TOGGLE_PIP", options: { noFocus: true } });
                                }

                                chrome.storage.local.remove(['pendingRegistration']);
                            }
                        });
                    }
                }
            });
        }
    });
})();
