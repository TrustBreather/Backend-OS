// gemini_worker_content.js
(() => {
    // ===== Swarm contract state =====
    let currentMissionId = null;
    let currentTaskId = null;
    let submitEnabled = true;

    let streamHarvested = false;
    let aggregateText = "";
    let doneTimer = null;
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

    const DONE_DEBOUNCE_MS = 1000; // Gemini often has long pauses

    function resetTask(missionId, taskId, submit_enabled) {
        currentMissionId = missionId ?? null;
        currentTaskId = taskId ?? null;
        submitEnabled = submit_enabled !== false;

        streamHarvested = false;
        aggregateText = "";
        currentManualStreamId = null;
        if (doneTimer) clearTimeout(doneTimer);
        doneTimer = null;
    }

    function canHarvest() {
        return !!currentMissionId && !!currentTaskId && !streamHarvested;
    }

    function isTaskBoundContext() {
        return !!currentMissionId && !!currentTaskId;
    }

    function getActiveStreamId() {
        if (isTaskBoundContext()) {
            return `gemini_${currentTaskId}`;
        }
        if (!currentManualStreamId) {
            currentManualStreamId = `gemini_${Date.now()}`;
        }
        return currentManualStreamId;
    }

    /**
     * Cleans Markdown formatting for the final harvest submission.
     * This ensures the data stored on the server is clean and readable.
     * Refined to handle single *, _, and basic list markers.
     */
    function cleanMarkdown(text) {
        if (!text) return "";

        // PROTECT CODE BLOCKS: Isolate ```[\s\S]*?``` segments
        const segments = text.split(/(```[\s\S]*?```)/g);

        return segments.map(seg => {
            if (seg.startsWith("```")) return seg; // Keep code blocks intact

            // STRIP UGLY MARKERS: Clean bold, headers, and rules for a "beautiful" harvest
            return seg
                .replace(/\*\*\*(.*?)\*\*\*/g, "$1") // Bold + Italic -> Text only
                .replace(/\*\*(.*?)\*\*/g, "$1")    // Bold -> Text only
                .replace(/\*(.*?)\*/g, "$1")         // Single asterisk (Italic) -> Text only
                .replace(/###\s+/g, "")              // H3 Headers
                .replace(/##\s+/g, "")               // H2 Headers
                .replace(/#\s+/g, "")                // H1 Headers
                .replace(/^---\s*$/gm, "---")        // Simplify rules
                .replace(/_{2,}(.*?)_{2,}/g, "$1")  // Bold underscores
                .replace(/_(.*?)_/g, "$1")           // Single underscore (Italic) -> Text only
                .replace(/^\s*[-*+]\s+/gm, "• ")     // Standardize bullet points
                .replace(/`{1,2}(.*?)`{1,2}/g, "$1"); // Inline code ticks
        }).join("");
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

    const LOGO_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><path d="M12 3L14.5 9.5L21 12L14.5 14.5L12 21L9.5 14.5L3 12L9.5 9.5L12 3Z" fill="#8E75FF"/></svg>`;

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



    function harvestNow(text) {
        if (!canHarvest()) return;
        streamHarvested = true;

        // NOTE: Internal postMessage flow keeps original Markdown for accuracy.
        // We clean it ONLY here, just before sending to background/server,
        // so the final result is "beautiful" and readable.
        const cleanedText = cleanMarkdown(text ?? "");

        showNotification("📤 Harvested! Sending to Host...");

        chrome.runtime.sendMessage({
            action: "HARVEST",
            content: cleanedText,
            mission_id: currentMissionId,
            task_id: currentTaskId,
        });

        // Clear context after harvest so manual chats don't inherit it
        currentMissionId = null;
        currentTaskId = null;
        aggregateText = "";
        currentManualStreamId = null;
        submitEnabled = true;

        if (doneTimer) {
            clearTimeout(doneTimer);
            doneTimer = null;
        }
    }

    function scheduleDone() {
        if (!canHarvest()) return;
        if (doneTimer) clearTimeout(doneTimer);
        doneTimer = setTimeout(() => {
            // Consider stream finished if no new tokens recently
            if (typeof resetDeathTimer === 'function') resetDeathTimer(); // TTL Reset on debounce
            if (aggregateText && canHarvest()) harvestNow(aggregateText);
        }, DONE_DEBOUNCE_MS);
    }

    // ===== Bridge: Gemini sniffer (via CustomEvent from bridge) =====
    window.addEventListener("SWARM_GEMINI_SNIFFER", (e) => {
        const t = e?.detail?.text || "";
        if (t) {
            aggregateText = t;

            // Stream Sync: Send partial snapshot
            // NOTE: mission_id check removed to allow sync for manual chats.
            // To re-enable strict mode, add: if (!canHarvest()) return;
            const isTaskBound = isTaskBoundContext();
            chrome.runtime.sendMessage({
                action: "STREAM_SYNC",
                kind: "snapshot",
                text: cleanMarkdown(t), // Clean it just like harvest
                stream_id: getActiveStreamId(),
                mission_id: isTaskBound ? currentMissionId : null,
                task_id: isTaskBound ? currentTaskId : null
            });
            if (typeof resetDeathTimer === 'function') resetDeathTimer(); // Keep alive while streaming

            // Gemini sniffer currently only sends "FINAL_TEXT" or debounce results
            // We use our own secondary debounce for safety
            scheduleDone();
        }
    });

    // Support legacy message bridge for 100% path safety
    window.addEventListener("message", (event) => {
        const data = event?.data;
        if (!data || typeof data !== "object") return;
        if (data.source === "GEMINI_SNIFFER" && !window.__SWARM_GEMINI_BRIDGE_LOADED__) {
            const t = data.text || "";
            if (t) {
                aggregateText = t;

                // Stream Sync for legacy bridge
                const isTaskBound = isTaskBoundContext();
                chrome.runtime.sendMessage({
                    action: "STREAM_SYNC",
                    kind: "snapshot",
                    text: cleanMarkdown(t),
                    stream_id: getActiveStreamId(),
                    mission_id: isTaskBound ? currentMissionId : null,
                    task_id: isTaskBound ? currentTaskId : null
                });

                if (typeof resetDeathTimer === 'function') resetDeathTimer(); // TTL Reset for legacy bridge
                scheduleDone();
            }
        }
    });

    // ===== Inbound: background -> content =====
    chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
        if (!msg || typeof msg !== "object") return;

        if (msg.action === "PING") {
            sendResponse?.({ status: "pong", provider: "gemini" });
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
            aggregateText = "";
            console.log("[Swarm] Gemini session cleared via UNLOCK signal.");
            return true;
        }

        if (msg.action === "INJECT_PROMPT") {
            const { text, mission_id, task_id, submit_enabled } = msg;

            // Helper to wait for busy state to clear
            const waitForGeminiReady = async (timeoutMs = 60000) => {
                const startTime = Date.now();
                while (Date.now() - startTime < timeoutMs) {
                    // Lazy init check
                    if (!window.GeminiDOMInstance && window.GeminiDOM) {
                        const dom = new window.GeminiDOM();
                        await dom.init();
                        window.GeminiDOMInstance = dom;
                    }

                    if (window.GeminiDOMInstance) {
                        const generating = window.GeminiDOMInstance.isGenerating();
                        if (!generating) return true; // Ready!
                    }
                    await new Promise(r => setTimeout(r, 1000));
                }
                console.warn("[Swarm] Timeout waiting for Gemini to finish generating.");
                return false;
            };

            // Non-blocking async flow
            (async () => {
                const ready = await waitForGeminiReady();
                if (!ready) {
                    showNotification("⚠️ Busy: Retrying task in 5s...");
                    // Consider a retry logic or forced unlock here
                }

                resetTask(mission_id, task_id, submit_enabled);
                resetDeathTimer(); // TTL Reset
                showNotification("📥 Task Received: Injecting...");

                if (window.GeminiDOMInstance) {
                    await window.GeminiDOMInstance.injectAndSend(text ?? "");
                    chrome.runtime.sendMessage({ action: "RESTORE_FOCUS" });
                }
            })();

            sendResponse?.({ ok: true }); // Ack immediately
            return true;
        }
    });

    // Gemini workers rely on gemini-dom-module.js and sniffer-bridge.js
    // being loaded as content scripts via manifest.json for isolated world access.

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
                        console.log("[Swarm] Found pending registration intent (Gemini). Auto-connecting...");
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
