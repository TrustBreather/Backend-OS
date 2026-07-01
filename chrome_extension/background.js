// ----------------------------------------------------------------------------
// ARCHITECTURAL PHILOSOPHY: EXTERNAL STREAM SYNC (PHASE 1)
// ----------------------------------------------------------------------------
// This feature implements a "side-car" channel to sync real-time AI responses 
// to the backend without disrupting the primary harvest/mission flow.
//
// KEY PRINCIPLES:
// 1. REUSE PARSERS: Always use the provider-specific monitors to extract 
//    "clean" text. Do not create separate parsers for streaming vs harvesting.
// 2. SIDE-CAR: Stream data is logged to a separate channel/file on the backend.
//    The final harvest remains the single source of truth for mission results.
// 3. OPT-IN: Streaming is only active if 'stream_external_enabled' is set 
//    in the dashboard for the specific tab.
// ----------------------------------------------------------------------------

const DEFAULT_CONTROLLER_HOST = "127.0.0.1";
const DEFAULT_CONTROLLER_PORT = 3210;

// Multi-provider configuration
const PROVIDERS = {
    chatgpt: {
        match: (url) => url.includes("chatgpt.com") || url.includes("chat.openai.com"),
        workerFile: "content.js"
    },
    gemini: {
        match: (url) => url.includes("gemini.google.com"),
        workerFile: "gemini_worker_content.js"
    },
    deepseek: {
        match: (url) => url.includes("chat.deepseek.com"),
        workerFile: "deepseek_worker_content.js"
    }
};

function detectProvider(url = "") {
    for (const [key, p] of Object.entries(PROVIDERS)) {
        if (p.match(url)) return key;
    }
    return null;
}

async function getControllerUrl() {
    const { controllerHost, controllerPort } = await chrome.storage.local.get([
        "controllerHost",
        "controllerPort",
    ]);

    const host = (controllerHost || DEFAULT_CONTROLLER_HOST).trim();
    const portNum = Number(controllerPort || DEFAULT_CONTROLLER_PORT);
    const port = Number.isFinite(portNum) ? portNum : DEFAULT_CONTROLLER_PORT;

    return `http://${host}:${port}/v1/swarm`;
}
let offscreenCreating = null; // Lock for offscreen creation

// Logging Config
const LOG_CONFIG = {
    ENABLED: false, // Default to OFF for a clean console
    PREFIX: "[Background]"
};

// Global Logger Helper
function log(...args) {
    if (LOG_CONFIG.ENABLED) {
        console.log(LOG_CONFIG.PREFIX, ...args);
    }
}

// Global Control for DevTools
self.swarmBackground = {
    verbose: () => { LOG_CONFIG.ENABLED = true; console.log("📢 Background Logging: ON"); },
    quiet: () => { LOG_CONFIG.ENABLED = false; console.log("🤫 Background Logging: OFF (Logic still running)"); }
};

// Global Token (Shared across tabs)
let GLOBAL_TOKEN = ""; // Empty by default, fetched from server

// Auto-fetch token from local backend
// Auto-fetch token from local backend with retry
async function fetchLocalToken() {
    // Always try to fetch fresh token from backend, even if we have one from storage
    // But if we already have a token, we don't block operations.

    try {
        const controllerUrl = await getControllerUrl();
        const res = await fetch(`${controllerUrl.replace('/v1/swarm', '')}/auth/local_token`);
        if (res.ok) {
            const data = await res.json();
            if (data.token) {
                // Only update if different (avoid storage write churn)
                if (GLOBAL_TOKEN !== data.token) {
                    GLOBAL_TOKEN = data.token;
                    chrome.storage.local.set({ swarmToken: GLOBAL_TOKEN });
                    console.log("[Swarm] Auto-fetched NEW token from local backend success.");
                } else {
                    log("[Swarm] Verified existing token with backend.");
                }
                return true;
            }
        }
    } catch (e) {
        // Silent fail on retry
    }

    // If we still don't have ANY token (and backend failed), keep retrying
    if (!GLOBAL_TOKEN) {
        setTimeout(fetchLocalToken, 5000);
    } else {
        // If we have a token (from storage) but backend failed, 
        // we might be in offline mode or backend down.
        // Retry slower just to re-verify later? Or stop? 
        // Let's retry slowly to self-heal if backend comes up with NEW token.
        setTimeout(fetchLocalToken, 30000);
    }
    return false;
}

// Start fetching
fetchLocalToken();

// Keyed by tabId
let TAB_STATES = {};

// P1 FIX: Normalize tabId to prevent string/number mismatch
function normalizeTabId(tabId) {
    if (tabId === null || tabId === undefined) {
        return null;
    }
    return Number(tabId);
}

function initTabState(tabId) {
    // P0 FIX: Validate tabId before creating state
    const validTabId = normalizeTabId(tabId);
    if (!validTabId) {
        console.error(`[Swarm] initTabState called with invalid tabId: ${tabId}`);
        return null;
    }

    if (!TAB_STATES[validTabId]) {
        TAB_STATES[validTabId] = {
            tabId: validTabId,
            role: null,
            isRegistered: false,
            busy: false,
            pollingInterval: null,
            stream_external_enabled: false,
            stream_external_alias: "",
            autoPip: false // New: Auto-PiP request
        };
    }
    return TAB_STATES[validTabId];
}

let restorePromise = null;

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    const tabId = sender.tab ? sender.tab.id : null;

    // [STABILITY WARNING] DO NOT "standardize" this to REGISTER without thorough testing.
    // Reverted to CONNECT_WORKER (Logic b30) because it is the most stable manual trigger.
    if (request.action === "CONNECT_WORKER") {
        const targetTabId = request.tabId || tabId;
        registerWorker(request.role, request.token, targetTabId).then(sendResponse);
        return true;
    }
    if (request.action === "FOCUS_TAB") {
        if (request.tabId) {
            chrome.tabs.update(parseInt(request.tabId), { active: true });
            chrome.windows.update(sender.tab.windowId, { focused: true }).catch(() => { });
            sendResponse({ success: true });
        } else {
            sendResponse({ success: false, error: "Missing tabId" });
        }
        return true;
    }
    if (request.action === "HARVEST") {
        // P0 FIX: Validate tabId before harvest
        const validTabId = normalizeTabId(request.tabId || tabId);
        if (!validTabId) {
            console.error('[Swarm] HARVEST: Invalid tabId', tabId, request.tabId);
            sendResponse({ success: false, error: "Invalid or missing tabId" });
            return true;
        }
        submitHarvest(validTabId, request.content, request.mission_id, request.task_id).then(sendResponse);
        return true;
    }
    if (request.action === "GET_STATE") {
        restorePromise.then(() => {
            // P2 FIX: Prioritize request.tabId (from popup/dashboard) over sender.tab
            const effectiveTabId = request.tabId || (sender.tab ? sender.tab.id : null);

            if (effectiveTabId) {
                const validTabId = normalizeTabId(effectiveTabId);
                if (validTabId) {
                    sendResponse({ ...initTabState(validTabId), token: GLOBAL_TOKEN });
                    return;
                }
            }

            // Fallback: query active tab
            chrome.tabs.query({ active: true, lastFocusedWindow: true }, (tabs) => {
                if (tabs.length > 0) {
                    const validTabId = normalizeTabId(tabs[0].id);
                    if (validTabId) {
                        sendResponse({ ...initTabState(validTabId), token: GLOBAL_TOKEN });
                    } else {
                        sendResponse({ token: GLOBAL_TOKEN });
                    }
                } else {
                    sendResponse({ token: GLOBAL_TOKEN });
                }
            });
        });
        return true;
    }
    if (request.action === "UNLOCK") {
        // P0 FIX: Validate tabId before unlock
        const validTabId = normalizeTabId(request.tabId || tabId);
        if (!validTabId) {
            console.error('[Swarm] UNLOCK: Invalid tabId', tabId, request.tabId);
            sendResponse({ success: false, error: "Invalid or missing tabId" });
            return true;
        }

        const state = initTabState(validTabId);
        if (!state) {
            console.error('[Swarm] UNLOCK: Failed to init state for tab', validTabId);
            sendResponse({ success: false, error: "Failed to initialize tab state" });
            return true;
        }

        state.busy = false;
        if (state.busyTimeout) clearTimeout(state.busyTimeout);
        if (state.ackTimeout) clearTimeout(state.ackTimeout);

        // CLEAR_SESSION: Notify content script to reset local IDs immediately
        chrome.tabs.sendMessage(validTabId, { action: "CLEAR_SESSION" }).catch(() => { });

        // Persist to storage so Dashboard sees the change
        chrome.storage.local.set({ swarmTabStates: TAB_STATES }, () => {
            console.log(`[Swarm] Tab ${validTabId} requested UNLOCK and state persisted.`);
            sendResponse({ success: true });
        });
        return true;
    }
    if (request.action === "KILL_THIS_TAB") {
        const targetTabId = request.tabId || tabId;
        if (targetTabId) {
            const state = TAB_STATES[targetTabId];
            // ONLY ALLOW KILLING IF TAB IS A REGISTERED WORKER
            if (state && state.isRegistered) {
                console.warn(`[Swarm] Received KILL_THIS_TAB for registered Worker ${targetTabId}. Closing it to save RAM...`);
                chrome.tabs.remove(Number(targetTabId)).catch(e => console.error("Error killing tab:", e));
            } else {
                console.log(`[Swarm] IGNORING KILL_THIS_TAB for ${targetTabId} - It is a personal User Tab (Not registered).`);
            }
        }
        sendResponse({ success: true });
        return true;
    }
    if (request.action === "UNREGISTER") {
        const targetTabId = request.tabId || tabId;
        unregisterWorker(targetTabId).then(sendResponse);
        return true;
    }
    if (request.action === "STREAM_SYNC") {
        const validTabId = normalizeTabId(request.tabId || tabId);
        if (!validTabId) return true;

        const state = initTabState(validTabId);
        if (state && state.stream_external_enabled) {
            forwardStreamSync(validTabId, request).then(sendResponse);
        } else {
            sendResponse({ success: false, error: "Stream sync disabled for this tab" });
        }
        return true;
    }

    if (request.action === "UPDATE_TAB_STATE") {
        const tid = normalizeTabId(request.tabId);
        if (!tid) {
            sendResponse({ success: false, error: "Invalid tabId" });
            return true;
        }

        chrome.storage.local.get(["swarmRegistry"], (items) => {
            const registry = items.swarmRegistry || {};
            const meta = registry[tid] || registry[String(tid)];
            if (meta) {
                const state = initTabState(tid);
                if (state) {
                    state.stream_external_enabled = !!meta.stream_external_enabled;
                    state.stream_external_alias = (meta.stream_external_alias || "").trim();
                    log(`[Swarm] Updated TAB_STATE ${tid} stream_external_enabled: ${state.stream_external_enabled}`);
                    sendResponse({ success: true, enabled: state.stream_external_enabled });
                } else {
                    sendResponse({ success: false, error: "State init failed" });
                }
            } else {
                sendResponse({ success: false, error: "No registry found for tab" });
            }
        });
        return true;
    }

    if (request.action === "RESTORE_FOCUS") {
        const tid = normalizeTabId(request.tabId || tabId);
        const state = TAB_STATES[tid];
        if (state && state.previousWindowId) {
            chrome.windows.update(state.previousWindowId, { focused: true }).catch(() => { });
            delete state.previousWindowId; // Clear after use
            sendResponse({ success: true });
        } else {
            sendResponse({ success: false, error: "No previous window to restore" });
        }
        return true;
    }
});

// RESTORE STATE ON STARTUP
function restoreState() {
    return new Promise((resolve) => {
        chrome.storage.local.get(['swarmToken', 'swarmTabStates'], (items) => {
            if (chrome.runtime.lastError) {
                console.warn("[Swarm] Restore State Failed (will retry):", chrome.runtime.lastError.message);
                // Retry once after 1s
                setTimeout(restoreState, 1000);
                return;
            }
            if (!items) {
                // Should rarely happen if no error, but safety first
                return;
            }

            if (items.swarmToken) GLOBAL_TOKEN = items.swarmToken;

            if (items.swarmTabStates) {
                console.log("[Swarm] Restoring states for multiple tabs...");
                // Standardize keys to Numbers (JSON makes them strings)
                const savedStates = items.swarmTabStates;
                TAB_STATES = {};
                Object.keys(savedStates).forEach(id => {
                    const tid = parseInt(id);
                    TAB_STATES[tid] = savedStates[id];
                    TAB_STATES[tid].tabId = tid; // Ensure tabId property is also a number
                    TAB_STATES[tid].busy = false; // Reset busy lock on reload
                    if (TAB_STATES[tid].pollingInterval) TAB_STATES[tid].pollingInterval = null;
                    if (TAB_STATES[tid].busyTimeout) TAB_STATES[tid].busyTimeout = null;
                });

                // Resume polling for each alive tab
                const tabIds = Object.keys(TAB_STATES);
                tabIds.forEach(id => {
                    const tid = parseInt(id);
                    if (!TAB_STATES[tid].role) return; // Skip empty states

                    console.log(`[Swarm] Attempting to resume Tab ${tid} (${TAB_STATES[tid].role})`);

                    // Resume polling. If server says 404/403, startPolling will now auto-kill this state.
                    startPolling(tid);

                    // Check liveness only, don't blindly re-inject.
                    chrome.tabs.sendMessage(tid, { action: "PING" })
                        .then(() => {
                            // Alive: refresh UI just in case
                            chrome.tabs.sendMessage(tid, { action: "SET_ROLE", role: TAB_STATES[tid].role }).catch(() => { });
                        })
                        .catch(() => {
                            console.log(`[Swarm] Tab ${tid} appears orphaned/reloaded. Re-injecting...`);

                            // Detect correct worker file
                            chrome.tabs.get(tid).then(tab => {
                                const provider = detectProvider(tab.url || "") || "chatgpt";
                                const scriptFiles = provider === "gemini"
                                    ? ["gemini-dom-module.js", "sniffer-bridge.js", "gemini_worker_content.js"]
                                    : (provider === "deepseek" ? ["deepseek_worker_content.js"] : ["content.js"]);

                                chrome.scripting.executeScript({
                                    target: { tabId: tid },
                                    files: scriptFiles
                                }).then(() => {
                                    setTimeout(() => {
                                        chrome.tabs.sendMessage(tid, { action: "SET_ROLE", role: TAB_STATES[tid].role }).catch(() => { });
                                    }, 1000);
                                }).catch(async err => {
                                    console.warn(`[Swarm] Failed to re-inject Tab ${tid} (maybe closed?):`, err);
                                    // tab mất -> xóa state
                                    delete TAB_STATES[tid];
                                    chrome.storage.local.set({ swarmTabStates: TAB_STATES });
                                });
                            }).catch(() => {
                                delete TAB_STATES[tid];
                                chrome.storage.local.set({ swarmTabStates: TAB_STATES });
                            });
                        });
                });
                resolve();
            } else {
                // If no saved states, we might still want to check open AI provider tabs 
                // and inject them just in case they were orphaned
                reinjectToAllProviderTabs().then(resolve);
            }
        });
    });
}

async function reinjectToAllProviderTabs() {
    const urls = ["*://chatgpt.com/*", "*://chat.openai.com/*", "*://gemini.google.com/*", "*://chat.deepseek.com/*"];

    const tabs = await chrome.tabs.query({ url: urls });
    for (const tab of tabs) {
        try {
            // Check if alive
            await chrome.tabs.sendMessage(tab.id, { action: "PING" });
        } catch (e) {
            const provider = detectProvider(tab.url || "") || "chatgpt";

            // DEPENDENCY MAP: Inject all required scripts for the provider
            const scriptFiles = provider === "gemini"
                ? ["gemini-dom-module.js", "sniffer-bridge.js", "gemini_worker_content.js"]
                : (provider === "deepseek" ? ["deepseek_worker_content.js"] : ["content.js"]);

            console.log(`[Swarm] Healing orphaned ${provider} tab ${tab.id} with ${scriptFiles.join(", ")}...`);
            await chrome.scripting.executeScript({
                target: { tabId: tab.id },
                files: scriptFiles
            }).catch(() => { });
        }
    }
}
restorePromise = restoreState();

// P1 FIX: Cleanup orphaned tabs when closed
chrome.tabs.onRemoved.addListener((tabId) => {
    console.log(`[Swarm] Tab ${tabId} closed, cleaning up...`);

    // Normalize tabId
    const validTabId = normalizeTabId(tabId);

    // 1. CLEANUP REGISTRY (Storage) - FIXED: Remove "dead" configured workers
    chrome.storage.local.get(['swarmRegistry'], (items) => {
        const registry = items.swarmRegistry || {};
        // P3 FIX: Use String() to ensure key match, as JSON object keys are strings
        const key = String(validTabId);
        if (registry[key] || registry[validTabId]) {
            console.log(`[Swarm] Removing closed tab ${validTabId} from Registry.`);
            delete registry[key];
            delete registry[validTabId]; // Delete both to be safe
            chrome.storage.local.set({ swarmRegistry: registry });
        }
    });

    if (!validTabId || !TAB_STATES[validTabId]) {
        return; // Not a swarm tab (active RAM state)
    }

    const state = TAB_STATES[validTabId];

    // Stop polling
    if (state.pollingInterval) {
        clearInterval(state.pollingInterval);
        console.log(`[Swarm] Stopped polling for closed tab ${validTabId}`);
    }

    // Clear busy timeout
    if (state.busyTimeout) {
        clearTimeout(state.busyTimeout);
    }

    // Remove from state
    delete TAB_STATES[validTabId];

    // Persist immediately
    chrome.storage.local.set({ swarmTabStates: TAB_STATES });

    // Notify backend to unregister (fire and forget)
    if (GLOBAL_TOKEN) {
        getControllerUrl().then(url => {
            fetch(`${url}/unregister`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${GLOBAL_TOKEN}`,
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ tab_id: validTabId })
            }).catch(err => console.warn(`[Swarm] Backend unregister failed for closed tab ${validTabId}:`, err));
        });
    }

    console.log(`[Swarm] Cleaned up state for closed tab ${validTabId}`);
});

// Debounced persist for heartbeat updates
let persistTimeout = null;
function debouncedPersistState() {
    if (persistTimeout) clearTimeout(persistTimeout);
    persistTimeout = setTimeout(() => {
        chrome.storage.local.set({ swarmTabStates: TAB_STATES });
        log('[Swarm] Heartbeat state persisted');
    }, 200); // FIX: Lowered to 200ms to avoid debounce starvation with fast polling
}


/**
 * [STABILITY WARNING] Logic reverted to b30 state.
 * DO NOT change the signature to accept extraMeta.
 * This function MUST read metadata from storage to ensure it is the absolute source of truth.
 */
async function registerWorker(role, token, specificTabId = null, provisionId = null) {
    const finalToken = token || GLOBAL_TOKEN;
    const cid = GLOBAL_CONNECTION_ID;

    try {
        let tid = specificTabId;

        if (!tid) {
            let [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });
            const provider = activeTab ? detectProvider(activeTab.url) : null;
            if (!activeTab || !provider) {
                return { success: false, error: "Please open a supported AI chat (ChatGPT, Gemini, DeepSeek) first!" };
            }
            tid = activeTab.id;
        }

        // P1 FIX: Normalize and stringify tabId
        tid = normalizeTabId(tid);
        if (!tid || tid === "null") {
            return { success: false, error: "Invalid tabId" };
        }

        const state = initTabState(tid);
        if (!state) {
            return { success: false, error: "Failed to initialize tab state" };
        }

        // P1 FIX: Revert to b30 data flow
        // The background script reads the registry to get metadata, ensuring absolute truth
        const { swarmRegistry } = await chrome.storage.local.get(["swarmRegistry"]);
        const registry = swarmRegistry || {};
        const meta = registry[tid] || registry[String(tid)];

        if (!meta) {
            console.error(`[Swarm] No metadata found for tab ${tid}. Connect anyway? (Logic b30)`);
        }

        const payload = {
            tab_id: tid,
            role: role || (meta?.role),
            connection_id: cid,
            provision_id: provisionId,
            meta: meta || {}
        };

        state.role = role;
        state.isRegistered = false; // Reset to force re-auth
        state.busy = false;         // Reset any stuck lock
        state.stream_external_enabled = !!meta?.stream_external_enabled;
        state.stream_external_alias = (meta?.stream_external_alias || "").trim();
        state.autoPip = !!meta?.autoPip;

        if (state.busyTimeout) clearTimeout(state.busyTimeout);

        GLOBAL_TOKEN = finalToken;

        const webhook = meta?.webhook || null;

        const controllerUrl = await getControllerUrl();
        const response = await fetch(`${controllerUrl}/register`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "Authorization": `Bearer ${finalToken}`
            },
            body: JSON.stringify({
                tab_id: Number(tid),
                role: role,
                provision_id: provisionId,
                connection_id: cid,
                external_webhook: webhook,
                webhook_secret: meta?.webhook_secret || null,
                webhook_header: meta?.webhook_header || "X-BackendOSSwarm-Signature"
            })
        });

        if (response.ok) {
            state.isRegistered = true;
            await chrome.storage.local.set({
                swarmToken: finalToken,
                swarmTabStates: TAB_STATES
            });

            chrome.tabs.sendMessage(Number(tid), { action: "SET_ROLE", role: role }).catch(() => { });
            startPolling(Number(tid));
            return { success: true };
        } else {
            return { success: false, error: response.statusText };
        }
    } catch (e) {
        return { success: false, error: e.message };
    }
}

async function unregisterWorker(specificTabId = null) {
    try {
        let tabId = specificTabId;

        if (!tabId) {
            let [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });
            if (!activeTab) return { success: false, error: "No active tab found" };
            tabId = activeTab.id;
        }

        // P1 FIX: Normalize tabId
        tabId = normalizeTabId(tabId);
        if (!tabId) {
            return { success: false, error: "Invalid tabId" };
        }

        // Stop polling
        if (TAB_STATES[tabId]?.pollingInterval) {
            clearInterval(TAB_STATES[tabId].pollingInterval);
            TAB_STATES[tabId].pollingInterval = null;
        }

        // Notify backend
        const controllerUrl = await getControllerUrl();
        const response = await fetch(`${controllerUrl}/unregister`, {
            method: 'POST',
            headers: {
                'Authorization': `Bearer ${GLOBAL_TOKEN}`,
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({ tab_id: tabId })
        });

        // Update local state
        if (TAB_STATES[tabId]) {
            TAB_STATES[tabId].isRegistered = false;
            TAB_STATES[tabId].role = null;
        }

        // Clean up from TAB_STATES
        delete TAB_STATES[tabId];
        await chrome.storage.local.set({ swarmTabStates: TAB_STATES });

        // Update UI in tab
        chrome.tabs.sendMessage(tabId, { action: "SET_ROLE", role: null }).catch(() => { });

        // ALWAYS return success: true for UI, because local cleanup is done.
        return { success: true, serverOk: response.ok };
    } catch (e) {
        console.error("[Swarm] Unregister failed (network/server), forcing local cleanup:", e);

        // FORCE CLEANUP even on error
        const tabId = normalizeTabId(specificTabId);
        if (tabId && TAB_STATES[tabId]) delete TAB_STATES[tabId];
        await chrome.storage.local.set({ swarmTabStates: TAB_STATES });
        if (tabId) chrome.tabs.sendMessage(tabId, { action: "SET_ROLE", role: null }).catch(() => { });

        return { success: true }; // Treat as success for UI to unblock user
    }
}


function startPolling(tabId) {
    const state = TAB_STATES[tabId];
    if (!state) return;

    if (state.pollingInterval) clearInterval(state.pollingInterval);

    console.log(`[Swarm] Polling started for Tab ${tabId} (${state.role})`);
    startKeepAlive();

    state.pollingInterval = setInterval(async () => {
        try {
            // OPTIMISTIC: If we have a role and a token, TRY to poll. 
            // Don't wait for isRegistered if we know who we are.
            if (!state.role || !GLOBAL_TOKEN) return;

            // FIX: Heartbeat Update (Do this BEFORE state.busy guard!)
            state.lastSeenTs = Date.now();
            debouncedPersistState();

            if (state.busy) return;

            // NEW: PING Tab first to ensure Content Script is alive
            try {
                await chrome.tabs.sendMessage(tabId, { action: "PING" });
            } catch (e) {
                log(`[Swarm] Tab ${tabId} not responsive. Attempting healing...`);
                // HEAL: Try to re-inject right now!
                try {
                    const tab = await chrome.tabs.get(tabId);
                    const provider = detectProvider(tab.url || "") || "chatgpt";
                    const scriptFiles = provider === "gemini"
                        ? ["gemini-dom-module.js", "sniffer-bridge.js", "gemini_worker_content.js"]
                        : (provider === "deepseek" ? ["deepseek_worker_content.js"] : ["content.js"]);

                    await chrome.scripting.executeScript({
                        target: { tabId: tabId },
                        files: scriptFiles
                    });
                    log(`[Swarm] Tab ${tabId} (${provider}) healed successfully.`);
                    // Try to restore UI
                    chrome.tabs.sendMessage(tabId, { action: "SET_ROLE", role: state.role }).catch(() => { });
                } catch (err) {
                    console.error(`[Swarm] Failed to heal Tab ${tabId}:`, err);
                    return; // Give up for this cycle
                }
            }

            const controllerUrl = await getControllerUrl();
            const res = await fetch(`${controllerUrl}/pending_tasks?tab_id=${tabId}`, {
                headers: { "Authorization": `Bearer ${GLOBAL_TOKEN}` }
            });

            if (res.status === 403 || res.status === 401 || res.status === 404) {
                console.warn(`[Swarm] Tab ${tabId} Server Rejected (Deleted/Auth). Auto-Unregistering.`);
                // Clean up state immediately
                state.isRegistered = false;
                state.role = null;
                if (state.pollingInterval) clearInterval(state.pollingInterval);
                state.pollingInterval = null;

                // Persist the removal
                delete TAB_STATES[tabId];
                chrome.storage.local.set({ swarmTabStates: TAB_STATES });

                // Notify UI to reset
                chrome.tabs.sendMessage(tabId, { action: "SET_ROLE", role: null }).catch(() => { });
                return;
            }

            const data = await res.json();

            // Check if backend says tab not registered
            if (data && data.registered === false) {
                console.warn(`[Swarm] Tab ${tabId} not registered on backend, cleaning up...`);
                await unregisterWorker(tabId);
                return;
            }

            // Heartbeat: If server responds with registered=true, we are alive in backend
            if (data && data.registered === true) {
                state.isRegistered = true;
            }

            // Sync submit_enabled to tab state (Default true if not provided)
            state.submit_enabled = (data && typeof data.submit_enabled !== 'undefined') ? data.submit_enabled : true;

            if (data && data.prompt) {
                console.log(`[Swarm] Tab ${tabId} Received Task:`, data.prompt);

                // [HUB POLLING PATCH]
                // If this is a HUB, we DO NOT lock it with 'busy'.
                // Hubs just receive injections and keep working (they don't harvest).
                const isHub = (state.role === 'hub' || state.role === 'swarm_hub');

                if (!isHub) {
                    state.busy = true;

                    // SAFETY TIMEOUT: Unlock after 5 mins if no harvest
                    if (state.busyTimeout) clearTimeout(state.busyTimeout);
                    state.busyTimeout = setTimeout(() => {
                        if (state.busy) {
                            console.warn(`[Swarm] Tab ${tabId} Busy-lock timeout! Resetting.`);
                            state.busy = false;
                        }
                    }, 5 * 60 * 1000);
                } else {
                    console.log(`[Swarm] Tab ${tabId} is HUB. Skipping busy-lock.`);
                }

                // 1. Capture current normal window before focusPiP
                chrome.windows.getLastFocused({ windowTypes: ['normal'] }, (lastWin) => {
                    if (lastWin && lastWin.id && !pipWindows.has(tabId)) {
                        state.previousWindowId = lastWin.id;
                    }

                    // 2. Focus PiP immediately to wake up the tab
                    focusPiP(tabId);

                    // 3. Inject the prompt
                    chrome.tabs.sendMessage(tabId, {
                        action: "INJECT_PROMPT",
                        text: data.prompt,
                        mission_id: data.mission_id,
                        step_id: data.step_id,
                        task_id: data.task_id,
                        submit_enabled: state.submit_enabled,
                        pressEnter: (typeof data.pressEnter !== 'undefined') ? data.pressEnter : true,
                        humanLike: (typeof data.humanLike !== 'undefined') ? data.humanLike : true
                    }).catch(() => { });
                });
            }
        } catch (e) {
            console.error(`[Swarm] Polling error (Tab ${tabId}):`, e);
        }
    }, 500); // FIX: Lowered polling interval to 500ms for faster injection response
}

async function submitHarvest(tabId, content, missionId = null, taskId = null) {
    try {
        const state = TAB_STATES[tabId];

        // ✅ FIX: Hub should never submit harvest (prevents feedback loop)
        const isHub = (state?.role === 'hub' || state?.role === 'swarm_hub');
        if (state && isHub) {
            console.log(`[Swarm] Harvest ignored from HUB tab ${tabId}.`);
            return { success: true, ignored: true };
        }

        // Policy Guard: If submit is disabled for this task, DO NOT POST to server.
        if (state && state.submit_enabled === false) {
            console.log(`[Swarm] submit_enabled=false for tab ${tabId}. Skipping POST /harvest (Muted).`);
            // Still unlock busy state so worker can pick up next task
            state.busy = false;
            if (state.busyTimeout) clearTimeout(state.busyTimeout);
            return { success: true, muted: true };
        }

        // [DEBUG PATCH] Logging to diagnose "stuck" workers
        console.log(`[Swarm] Debug Harvest: Tab ${tabId} | Registered: ${state?.isRegistered} | Token: ${GLOBAL_TOKEN ? "OK" : "MISSING"}`);

        // [DEBUG PATCH] Relaxed Gate: Allow harvest even if isRegistered is false (as long as we have state & token)
        // This helps us see if the server returns 401/403/200 instead of silently blocking here.
        if (!state || !GLOBAL_TOKEN) return { success: false };

        console.log(`[Swarm] Tab ${tabId} Submitting harvest (Mission: ${missionId || "None"}, Task: ${taskId || "None"})...`);

        const isExternal = missionId && missionId.startsWith("ext:");
        const endpoint = isExternal ? "/external/harvest" : "/harvest";
        const controllerUrl = await getControllerUrl();

        const payload = {
            tab_id: tabId,
            content: content,
            mission_id: missionId,
            task_id: taskId
        };

        // If external, mapping task_id to job_id field as expected by the new endpoint
        if (isExternal) {
            payload.job_id = taskId;
        }

        const res = await fetch(`${controllerUrl}${endpoint}`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "Authorization": `Bearer ${GLOBAL_TOKEN}`
            },
            body: JSON.stringify(payload)
        });

        if (res.ok) {
            console.log(`[Swarm] Tab ${tabId} Harvest OK. Unlocking.`);
            state.busy = false;
            if (state.busyTimeout) clearTimeout(state.busyTimeout);
        }
        return { success: res.ok };
    } catch (e) {
        console.error(`[Swarm] Harvest error (Tab ${tabId}):`, e);
        return { success: false, error: e.message };
    }
}

async function forwardStreamSync(tabId, request) {
    try {
        const controllerUrl = await (await getControllerUrl()).replace('/v1/swarm', '');
        const state = TAB_STATES[tabId] || {};
        const payload = {
            stream_id: request.stream_id || `tab_${tabId}`,
            tab_id: tabId,
            task_id: request.task_id,
            mission_id: request.mission_id,
            kind: request.kind,
            text: request.text,
            ts: request.ts || Date.now() / 1000,
            stream_alias: state.stream_external_alias || null
        };

        const res = await fetch(`${controllerUrl}/v1/swarm/streams/append`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "Authorization": `Bearer ${GLOBAL_TOKEN}`
            },
            body: JSON.stringify(payload)
        });
        return { success: res.ok };
    } catch (e) {
        console.error(`[Swarm] Stream Sync error (Tab ${tabId}):`, e);
        return { success: false, error: e.message };
    }
}

// ========================================
// OFFSCREEN KEEP ALIVE LOGIC
// ========================================

async function ensureOffscreenDocument() {
    try {
        const existingContexts = await chrome.runtime.getContexts({
            contextTypes: ['OFFSCREEN_DOCUMENT'],
            documentUrls: ['offscreen.html']
        });

        if (existingContexts.length > 0) return;

        log("[Background] Creating new Offscreen doc...");
        if (offscreenCreating) {
            await offscreenCreating;
        } else {
            offscreenCreating = chrome.offscreen.createDocument({
                url: 'offscreen.html',
                reasons: ['AUDIO_PLAYBACK'],
                justification: 'Keep extension alive for autonomous polling'
            });
            await offscreenCreating;
            log("[Background] Offscreen doc CREATED.");
            offscreenCreating = null;
        }
    } catch (e) {
        if (!e.message.includes('Only a single offscreen')) {
            console.error("[Background] Failed to create offscreen doc:", e);
        }
    }
}

async function startKeepAlive() {
    const { audioKeepAliveEnabled } = await chrome.storage.local.get(["audioKeepAliveEnabled"]);
    if (audioKeepAliveEnabled === false) {
        log("[Background] Keep-Alive requested but DISABLED by user setting.");
        return;
    }

    await ensureOffscreenDocument();
    chrome.runtime.sendMessage({ target: "offscreen", type: "play_audio" }).catch(() => { });
}

async function stopKeepAlive() {
    log("[Background] Stopping Keep-Alive...");
    chrome.runtime.sendMessage({ target: "offscreen", type: "stop_audio" }).catch(() => { });
    // We keep the offscreen doc but stop the audio. 
    // Or we could remove the doc entirely. For now, just stop audio.
}

// Listen for audio toggle changes
chrome.storage.onChanged.addListener((changes, area) => {
    if (area === 'local' && changes.audioKeepAliveEnabled) {
        const enabled = changes.audioKeepAliveEnabled.newValue;
        log(`[Background] Audio Keep-Alive setting changed: ${enabled}`);
        if (enabled !== false) {
            startKeepAlive();
        } else {
            stopKeepAlive();
        }
    }
});

// ========================================
// PIP (PICTURE-IN-PICTURE) ENGINE
// ========================================

const pipWindows = new Map(); // tabId → { pipWinId, originWinId }
const snapTimers = new Map(); // windowId → timer
const pendingTabs = new Set(); // tabId → boolean (lock)

const SNAP_MARGIN = 28;   // Snap margin in px (DISABLED)
const GAP = 10;           // Distance from edge (DISABLED)
const PIP_DEFAULT_W = 300; // Reduced to very compact size
const PIP_DEFAULT_H = 200;

// ========================================
// FOCUS ROTATION (ANTI-DETECTION)
// ========================================


async function focusPiP(tabId) {
    const data = pipWindows.get(tabId);
    if (data && data.pipWinId) {
        try {
            await chrome.windows.update(data.pipWinId, { focused: true });
            log(`[Rotation] Focused PiP Window ${data.pipWinId} (Tab ${tabId})`);
            return true;
        } catch (e) {
            // Window might be gone
        }
    }
    return false;
}



function broadcastPipChanged() {
    try {
        // Notify extension pages (popups, options)
        chrome.runtime.sendMessage({ type: "PIP_CHANGED" }, () => {
            if (chrome.runtime.lastError) { /* ignore */ }
        });

        // Notify all tabs (for content scripts)
        chrome.tabs.query({}, (tabs) => {
            tabs.forEach(tab => {
                try {
                    chrome.tabs.sendMessage(tab.id, { action: "PIP_CHANGED", type: "PIP_CHANGED" }).catch(() => {});
                } catch (e) {}
            });
        });
    } catch (err) {
        console.error("[PiP] Broadcast error:", err);
    }
}


function syncStorageAdd(winId) {
    chrome.storage.local.get(["pipWinIds"], (d) => {
        const s = new Set(d.pipWinIds || []);
        s.add(winId);
        chrome.storage.local.set({ pipWinIds: [...s] });
    });
}

function syncStorageRemove(winId) {
    chrome.storage.local.get(["pipWinIds"], (d) => {
        const s = new Set(d.pipWinIds || []);
        s.delete(winId);
        chrome.storage.local.set({ pipWinIds: [...s] });
    });
}

// PiP Message Handlers (thêm vào existing listener)
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    const tabId = sender?.tab?.id;

    if (msg.action === "TOGGLE_PIP" || msg.type === "TOGGLE_PIP") {
        (async () => {
            const targetTabId = msg.tabId || tabId;
            const options = msg.options || {}; // Extract options

            if (!targetTabId) return sendResponse({ ok: false, error: "No tabId" });
            // ... existing handlers ...

            if (pendingTabs.has(targetTabId)) return sendResponse({ ok: false, error: "Busy" });
            pendingTabs.add(targetTabId);

            try {
                if (pipWindows.has(targetTabId)) {
                    const r = await unPiP(targetTabId, options);
                    return sendResponse({ ...r, isNowPip: false });
                } else {
                    const r = await makePiP(targetTabId);
                    return sendResponse({ ...r, isNowPip: true });
                }
            } finally {
                pendingTabs.delete(targetTabId);
            }
        })();
        return true;
    }

    if (msg.action === "IS_PIP" || msg.type === "IS_PIP") {
        const targetTabId = msg.tabId || tabId;
        if (!targetTabId) return sendResponse({ isPip: false });
        sendResponse({ isPip: pipWindows.has(targetTabId) });
        return true;
    }

    if (msg.action === "RESIZE_PIP") {
        (async () => {
            const targetTabId = msg.tabId || tabId;
            const wDelta = msg.widthDelta || 0;
            const hDelta = msg.heightDelta || 0;

            if (!targetTabId || !pipWindows.has(targetTabId)) {
                return sendResponse({ ok: false, error: "Not in PiP mode" });
            }

            const { pipWinId } = pipWindows.get(targetTabId);
            try {
                const win = await chrome.windows.get(pipWinId);
                const nextW = Math.max(250, Math.min(1400, (win.width || 300) + wDelta));
                const nextH = Math.max(150, Math.min(1000, (win.height || 200) + hDelta));

                await chrome.windows.update(pipWinId, { 
                    width: Math.round(nextW), 
                    height: Math.round(nextH) 
                });
                sendResponse({ ok: true, width: nextW, height: nextH });
            } catch (e) {
                sendResponse({ ok: false, error: String(e) });
            }
        })();
        return true;
    }

    if (msg.action === "IS_PIP_WINDOW" || msg.type === "IS_PIP_WINDOW") {
        const winId = sender?.tab?.windowId;
        if (!winId) return sendResponse({ ok: true, isPipWin: false });

        // 1. Check RAM Map first
        const isPipWinRam = [...pipWindows.values()].some((v) => (v?.pipWinId ?? v) === winId);
        if (isPipWinRam) {
            sendResponse({ ok: true, isPipWin: true });
            return true;
        }

        // 2. Fallback to storage (survives SW reset)
        chrome.storage.local.get(["pipWinIds"], (d) => {
            const arr = d.pipWinIds || [];
            sendResponse({ ok: true, isPipWin: arr.includes(winId) });
        });
        return true;
    }

    if (msg.action === "LIST_PIPS" || msg.type === "LIST_PIPS") {
        const items = [...pipWindows.entries()].map(([tabId, data]) => ({
            tabId,
            windowId: data.pipWinId
        }));
        sendResponse({ ok: true, items });
        return true;
    }

    if (msg.action === "FOCUS_PIP" || msg.type === "FOCUS_PIP") {
        chrome.windows.update(msg.windowId, { focused: true });
        sendResponse({ ok: true });
        return true;
    }

    if (msg.action === "UNPIP_BY_WINDOW" || msg.type === "UNPIP_BY_WINDOW") {
        const entry = [...pipWindows.entries()].find(([, data]) => data.pipWinId === msg.windowId);
        if (!entry) {
            sendResponse({ ok: true });
            return true;
        }
        const [targetTabId] = entry;
        unPiP(targetTabId, { noFocus: false }).then(sendResponse); // Default behavior for window button
        return true;
    }
});

async function pinPipWindowOnOS(pipWinId) {
    try {
        // Wait a bit for window to be fully ready (OS level)
        await new Promise(r => setTimeout(r, 200));

        // Get actual bounds from Chrome
        const win = await chrome.windows.get(pipWinId);

        // Payload for backend to find and pin window
        // Backend matches by bounds (left, top, width, height)
        const payload = {
            chrome_window_id: pipWinId,
            bounds: {
                left: win.left ?? 0,
                top: win.top ?? 0,
                width: win.width ?? 0,
                height: win.height ?? 0
            }
        };

        if (GLOBAL_TOKEN) {
            const controllerUrl = await getControllerUrl();
            fetch(`${controllerUrl}/ui/pin_window`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "Authorization": `Bearer ${GLOBAL_TOKEN}`,
                },
                body: JSON.stringify(payload),
            }).then(res => {
                if (!res.ok) console.warn("[PiP] Pin request failed:", res.status);
            }).catch(e => console.warn("[PiP] Pin request/network failed:", e));
        }
    } catch (e) {
        console.warn("[PiP] pinPipWindowOnOS failed:", e);
    }
}

// ========================================
// PIP AUTO-LAYOUT & TILING
// ========================================

async function getOpenPiPWindows() {
    const windows = [];
    // Filter out stale entries from map
    for (const [tabId, data] of pipWindows.entries()) {
        try {
            const win = await chrome.windows.get(data.pipWinId);
            windows.push(win);
        } catch (e) {
            // Window likely closed
            pipWindows.delete(tabId);
            syncStorageRemove(data.pipWinId);
        }
    }
    return windows;
}

// Calculate next available position (Tiling: Bottom-Left -> Up -> Right)
async function calculateNextPosition(width, height) {
    const OFFSET = 0;         // Set to 0 for exact stacking (user requested)
    const SCREEN_PADDING = 10;  // Padding from edge

    let workArea;
    try {
        const displays = await chrome.system.display.getInfo();
        const primary = displays.find(d => d.isPrimary) || displays[0];
        workArea = primary.workArea;
    } catch (e) {
        workArea = { left: 0, top: 0, width: 1920, height: 1080 };
    }

    const existingWins = await getOpenPiPWindows();
    const count = existingWins.length;

    // Stacking Strategy:
    // Start at bottom-right, then move UP and LEFT for each new window
    // This creates a "chồng lên nhau" effect where the newest window is most visible.

    const baseLeft = (workArea.left + workArea.width) - width - SCREEN_PADDING;
    const baseTop = (workArea.top + workArea.height) - height - SCREEN_PADDING;

    // Apply cumulative offset
    let left = baseLeft - (count * OFFSET);
    let top = baseTop - (count * OFFSET);

    // Boundary check: If the stack goes too far top/left, wrap it back or cap it
    if (left < workArea.left + SCREEN_PADDING) left = baseLeft;
    if (top < workArea.top + SCREEN_PADDING) top = baseTop;

    return { left, top };
}

async function makePiP(tabId) {
    try {
        const tab = await chrome.tabs.get(tabId);
        const originWinId = tab.windowId;

        await chrome.tabs.update(tabId, { autoDiscardable: false });

        // Calculate Position (Auto-Layout)
        let left, top;
        try {
            const pos = await calculateNextPosition(PIP_DEFAULT_W, PIP_DEFAULT_H);
            left = pos.left;
            top = pos.top;
        } catch (e) {
            console.warn("[PiP] Auto-layout failed, using default:", e);
        }

        // Capture current zoom level before PiP
        const oldZoom = await chrome.tabs.getZoom(tabId);

        // Apply 80% zoom for PiP focus
        await chrome.tabs.setZoom(tabId, 0.8);

        const createData = {
            tabId: tabId,
            type: "popup",
            width: PIP_DEFAULT_W,
            height: PIP_DEFAULT_H,
            focused: true
        };

        if (left !== undefined && top !== undefined) {
            createData.left = Math.round(left);
            createData.top = Math.round(top);
        }

        const win = await chrome.windows.create(createData);

        pipWindows.set(tabId, {
            pipWinId: win.id,
            originWinId,
            originIndex: tab.index,
            oldZoom: oldZoom // Save for restoration
        });
        syncStorageAdd(win.id);

        // PIN ON OS (Always on Top)
        // No await here - let it run in background to not block UI
        pinPipWindowOnOS(win.id);

        broadcastPipChanged();
        startKeepAlive();


        console.log(`[PiP] Tab ${tabId} entered PiP mode (window ${win.id})`);
        return { ok: true, windowId: win.id };
    } catch (err) {
        console.error(`[PiP] makePiP failed for tab ${tabId}:`, err);
        return { ok: false, error: String(err) };
    }
}

async function unPiP(tabId, options = {}) {
    try {
        const data = pipWindows.get(tabId);
        if (!data) return { ok: true, message: "Not in PiP." };

        const { pipWinId, originWinId, originIndex, oldZoom } = data;

        // Restore original zoom level (default 1.0 if missing)
        await chrome.tabs.setZoom(tabId, oldZoom || 1.0);

        let targetWinId = originWinId;
        let didCreateNewWindow = false;

        try {
            await chrome.windows.get(originWinId);
        } catch {
            // Origin window lost, create NEW normal window with this tab directly
            // This prevents "New Tab" creation
            const newWin = await chrome.windows.create({
                type: "normal",
                focused: true,
                tabId: tabId
            });
            targetWinId = newWin.id;
            didCreateNewWindow = true;
        }

        // Only move if we didn't just create a new window with the tab
        if (!didCreateNewWindow) {
            // Restore to original index if possible, otherwise end (-1)
            const moveIndex = (typeof originIndex === 'number') ? originIndex : -1;
            await chrome.tabs.move(tabId, { windowId: targetWinId, index: moveIndex });
        }

        // FOCUS LOGIC
        if (!options.noFocus) {
            await chrome.windows.update(targetWinId, { focused: true });
            await chrome.tabs.update(tabId, { active: true });
        }
        // If noFocus is true, we ONLY move the tab.
        // We DO NOT make it active, so the current active tab (Dashboard) stays active.

        pipWindows.delete(tabId);
        syncStorageRemove(pipWinId);
        broadcastPipChanged();
        await chrome.tabs.update(tabId, { autoDiscardable: true });

        try { await chrome.windows.remove(pipWinId); } catch { }

        if (pipWindows.size === 0) {
            chrome.power.releaseKeepAwake();
        }

        console.log(`[PiP] Tab ${tabId} exited PiP mode (noFocus: ${!!options.noFocus})`);
        return { ok: true };
    } catch (err) {
        console.error(`[PiP] unPiP failed for tab ${tabId}:`, err);
        return { ok: false, error: String(err) };
    }
}


// Window snapping on bounds change
// Window snapping on bounds change (DISABLED PER USER REQUEST)
/*
chrome.windows.onBoundsChanged.addListener((window) => {
    const isManagedPip = [...pipWindows.values()].some(data => data.pipWinId === window.id);
    if (!isManagedPip || window.type !== "popup") return;
 
    clearTimeout(snapTimers.get(window.id));
    snapTimers.set(window.id, setTimeout(() => snapWindow(window.id), 120));
});
 
async function snapWindow(windowId) {
   // ... code removed to disable auto-snapping / auto-resize effect ...
}
 
function computeSnap(bounds, displayWorkArea) {
   // ... code removed ...
}
*/

// Cleanup on window removal
chrome.windows.onRemoved.addListener(async (windowId) => {
    syncStorageRemove(windowId);

    for (const [tabId, data] of pipWindows.entries()) {
        if (data.pipWinId === windowId) {
            pipWindows.delete(tabId);
            broadcastPipChanged();
            try { await chrome.tabs.update(tabId, { autoDiscardable: true }); } catch { }
            console.log(`[PiP] Window ${windowId} closed, cleaned up tab ${tabId}`);
            break;
        }
    }

    if (pipWindows.size === 0) {
        chrome.power.releaseKeepAwake();
        stopRotationLoop();
    }
});


// ========================================
// PROVISIONING SSE CONNECTION (RPA API)
// ========================================
let provisionEventSource = null;

async function connectToProvisioning() {
    if (provisionEventSource) {
        provisionEventSource.close();
    }

    // Ensure we have a token
    if (!GLOBAL_TOKEN) {
        await fetchLocalToken();
    }
    if (!GLOBAL_TOKEN) {
        log("[Swarm SSE] No token yet, retrying SSE connection in 5s");
        setTimeout(connectToProvisioning, 5000);
        return;
    }

    const controllerUrl = await getControllerUrl();
    const sseUrl = `${controllerUrl}/sse/events?token=${GLOBAL_TOKEN}`;

    log(`[Swarm SSE] Connecting to ${sseUrl}`);
    provisionEventSource = new EventSource(sseUrl);

    provisionEventSource.onopen = () => {
        log("[Swarm SSE] Connected to Provisioning Stream.");
    };

    provisionEventSource.addEventListener("INIT", (e) => {
        const data = JSON.parse(e.data);
        GLOBAL_CONNECTION_ID = data.connection_id;
        console.log(`[Swarm] SSE Connected. Connection ID: ${GLOBAL_CONNECTION_ID}`);
    });

    provisionEventSource.addEventListener("PROVISION", async (e) => {
        try {
            const data = JSON.parse(e.data);
            log(`[Swarm SSE] Received PROVISION event:`, data);

            const role = data.role || "deepseek-coder"; // default fallback
            const enable_stream_sync = data.enable_stream_sync || false;

            const provider = data.provider || null;
            let targetUrl = "https://chat.deepseek.com";

            if (provider) {
                if (provider === "chatgpt" || provider === "openai") targetUrl = "https://chatgpt.com";
                else if (provider === "gemini") targetUrl = "https://gemini.google.com";
                else if (provider === "deepseek") targetUrl = "https://chat.deepseek.com";
            } else {
                // Fallback to legacy role-based detection
                if (role.toLowerCase().includes("chatgpt")) targetUrl = "https://chatgpt.com";
                if (role.toLowerCase().includes("openai")) targetUrl = "https://chatgpt.com";
                if (role.toLowerCase().includes("gemini")) targetUrl = "https://gemini.google.com";
            }

            // 1. Open the Tab
            chrome.tabs.create({ url: targetUrl, active: false }, async (tab) => {
                log(`[Swarm SSE] Created tab ${tab.id} for role ${role}`);

                // 2. Report ID back to Python Backend
                try {
                    await fetch(`${controllerUrl}/tabs/provision_callback`, {
                        method: 'POST',
                        headers: {
                            'Authorization': `Bearer ${GLOBAL_TOKEN}`,
                            'Content-Type': 'application/json'
                        },
                        body: JSON.stringify({
                            provision_id: data.provision_id,
                            tab_id: tab.id
                        })
                    });
                    log(`[Swarm SSE] Provision callback sent for Tab ${tab.id}`);
                } catch (err) {
                    console.error("[Swarm SSE] Failed to send provision callback:", err);
                }

                // 3. Auto-register Tab into Swarm AFTER full load (approx wait)
                setTimeout(() => {
                    log(`[Swarm SSE] Auto-registering Tab ${tab.id} as ${role}`);

                    // Save configurations BEFORE registering, because registerWorker reads from swarmRegistry
                    chrome.storage.local.get(["swarmRegistry"], (items) => {
                        const registry = items.swarmRegistry || {};
                        if (!registry[tab.id]) registry[tab.id] = {};

                        if (enable_stream_sync) registry[tab.id].stream_external_enabled = true;
                        if (data.stream_external_alias) registry[tab.id].stream_external_alias = data.stream_external_alias;
                        if (data.external_webhook) {
                            registry[tab.id].webhook = data.external_webhook;
                            registry[tab.id].external = true; // Auto-enable External mode UX
                        }
                        if (data.webhook_secret) registry[tab.id].webhook_secret = data.webhook_secret;

                        chrome.storage.local.set({ swarmRegistry: registry }, () => {
                            // Update active state
                            const state = initTabState(tab.id);
                            if (state) {
                                if (enable_stream_sync) state.stream_external_enabled = true;
                                if (data.stream_external_alias) state.stream_external_alias = data.stream_external_alias;
                            }

                            // Now safe to register
                            registerWorker(role, GLOBAL_TOKEN, tab.id, data.provision_id);
                        });
                    });

                    setTimeout(() => {
                        makePiP(tab.id).then(() => {
                            // Immediate focus for newly provisioned tabs to ensure load
                            focusPiP(tab.id);
                        }).catch(e => {
                            console.error("[Swarm SSE] Auto-PiP failed:", e);
                        });
                    }, 1000); // Wait 1s for tab stability
                }, 8000); // 8 seconds to let React/NextJS boot
            });

        } catch (err) {
            console.error("[Swarm SSE] Error parsing PROVISION event:", err);
        }
    });

    provisionEventSource.onerror = (err) => {
        console.error("[Swarm SSE] Connection error, reconnecting in 5s:", err);
        if (state.ssePingInterval) clearInterval(state.ssePingInterval);
        provisionEventSource.close();
        setTimeout(connectToProvisioning, 5000);
    };
}

// Start connection slightly after startup
setTimeout(connectToProvisioning, 2000);

// DEBUG HEARTBEAT: Ping Backend OS every 15s to confirm extension is alive
setInterval(async () => {
    try {
        const controllerUrl = await getControllerUrl();
        await fetch(`${controllerUrl}/ping`);
        console.log("[Swarm SSE] Heartbeat Ping Sent");
    } catch (e) {
        // Silent
    }
}, 15000);
