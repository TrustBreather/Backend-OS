// ===========================================
// NAVIGATION & AUTO-REFRESH
// ===========================================
const navItems = document.querySelectorAll('.nav-item');
const pages = document.querySelectorAll('.page');

// Track previous tabs for highlighting new ones
let previousTabIds = new Set();
// Store selected tab IDs to persist across re-renders
let SELECTED_TAB_IDS = new Set();

// Dashboard Logging Config
const DASH_LOG_CONFIG = {
    ENABLED: false, // Default to OFF
    PREFIX: "[Dashboard]"
};

const DEFAULT_CONTROLLER_HOST = "127.0.0.1";
const DEFAULT_CONTROLLER_PORT = 3210;

async function getControllerUrl() {
    const { controllerHost, controllerPort } = await chrome.storage.local.get([
        "controllerHost",
        "controllerPort",
    ]);

    const host = (controllerHost || DEFAULT_CONTROLLER_HOST).trim();
    const portNum = Number(controllerPort || DEFAULT_CONTROLLER_PORT);
    const port = Number.isFinite(portNum) ? portNum : DEFAULT_CONTROLLER_PORT;
    return `http://${host}:${port}`;
}

function dashLog(...args) {
    if (DASH_LOG_CONFIG.ENABLED) {
        console.log(DASH_LOG_CONFIG.PREFIX, ...args);
    }
}

// Global Control for DevTools
window.swarmDashboard = {
    verbose: () => { DASH_LOG_CONFIG.ENABLED = true; console.log("📢 Dashboard Logging: ON"); },
    quiet: () => { DASH_LOG_CONFIG.ENABLED = false; console.log("🤫 Dashboard Logging: OFF"); }
};

navItems.forEach(item => {
    item.addEventListener('click', () => {
        // Remove active class
        navItems.forEach(n => n.classList.remove('active'));
        pages.forEach(p => p.classList.remove('active'));

        // Add active class
        item.classList.add('active');
        const pageId = item.dataset.page + 'Page';
        document.getElementById(pageId).classList.add('active');

        // Refresh data on switch
        if (item.dataset.page === 'hub') renderHubPage();
        if (item.dataset.page === 'registry') renderRegistry();
        if (item.dataset.page === 'monitor') renderMonitor();
        if (item.dataset.page === 'gateway') renderGatewayPage();
    });
});

// ===========================================
// DATA STORE
// ===========================================
// swarmRegistry structure: { tabId: { label: "Worker 1", skill: "...", role: "agent-id" } }
// Retrieved from chrome.storage.local

async function getRegistry() {
    const data = await chrome.storage.local.get('swarmRegistry');
    return data.swarmRegistry || {};
}

async function saveRegistry(registry) {
    await chrome.storage.local.set({ swarmRegistry: registry });
}

// ===========================================
// PRESET STORE
// ===========================================
async function getPresets() {
    const data = await chrome.storage.local.get('swarmPresets');
    let presets = data.swarmPresets;

    // Initialize with empty object if none exist
    if (!presets) {
        presets = {};
        await savePresets(presets);
    }
    return presets;
}

async function savePresets(presets) {
    await chrome.storage.local.set({ swarmPresets: presets });
}

/**
 * Modern Custom Dialog for Swarm OS
 * Replaces native alert(), confirm(), prompt()
 */
function swarmDialog({ title = 'Swarm OS', message = '', type = 'confirm', placeholder = '', confirmText = 'Confirm', cancelText = 'Cancel', defaultValue = '' }) {
    return new Promise((resolve) => {
        const backdrop = document.getElementById('swarmDialogBackdrop');
        const head = document.getElementById('swarmDialogHead');
        const msg = document.getElementById('swarmDialogMsg');
        const input = document.getElementById('swarmDialogInput');
        const btnConfirm = document.getElementById('swarmDialogConfirm');
        const btnCancel = document.getElementById('swarmDialogCancel');

        // Setup UI
        head.textContent = title;
        msg.textContent = message;
        input.style.display = type === 'prompt' ? 'block' : 'none';
        input.value = defaultValue;
        input.placeholder = placeholder;
        btnConfirm.textContent = confirmText;
        btnCancel.textContent = cancelText;

        // Show modal
        backdrop.classList.add('show');
        if (type === 'prompt') {
            setTimeout(() => {
                input.focus();
                input.select();
            }, 100);
        }

        const cleanup = (value) => {
            backdrop.classList.remove('show');
            // Remove event listeners to prevent memory leaks or dual-triggering? 
            // In simple DOM like this, overwriting onclick is fine.
            resolve(value);
        };

        btnConfirm.onclick = () => {
            if (type === 'prompt') cleanup(input.value);
            else cleanup(true);
        };

        btnCancel.onclick = () => {
            cleanup(null);
        };

        // Enter key for prompt
        input.onkeydown = (e) => {
            if (e.key === 'Enter') btnConfirm.click();
            if (e.key === 'Escape') btnCancel.click();
        };

        // Click backdrop to cancel (don't propagate to button clicks)
        backdrop.onclick = (e) => {
            if (e.target === backdrop) btnCancel.click();
        };
    });
}

function logHub(msg) {
    const el = document.getElementById('hubLog');
    el.innerText = `[${new Date().toLocaleTimeString()}] ${msg}\n` + el.innerText;
}

// ===========================================
// CORE HELPER FUNCTIONS (UX Upgrade)
// ===========================================

// ===========================================
// STATE MACHINE CLASSIFIER
// ===========================================

const HEARTBEAT_TTL_MS = 15000; // 15 seconds

function getTabState(state, registry, now) {
    const configured = !!registry;
    const registered = !!state?.role;
    const alive = !!(state?.lastSeenTs && (now - state.lastSeenTs < HEARTBEAT_TTL_MS));
    const busy = !!state?.busy;

    if (!configured && !registered) return 'S1_DETECTED_UNCONFIGURED';
    if (configured && !registered) return 'S2_CONFIGURED_DISCONNECTED';
    if (registered && alive && !busy) return 'S3_REGISTERED_ALIVE_IDLE';
    if (registered && alive && busy) return 'S4_REGISTERED_ALIVE_BUSY';
    if (registered && !alive) return 'S5_REGISTERED_STALE';

    return 'S1_DETECTED_UNCONFIGURED'; // Fallback
}

// ===========================================
// VIEW MODEL LOADER
// ===========================================

async function loadViewModel() {
    // Query AI tabs
    const tabs = await chrome.tabs.query({
        url: [
            "*://chatgpt.com/*",
            "*://chat.openai.com/*",
            "*://gemini.google.com/*",
            "*://chat.deepseek.com/*"
        ]
    });

    // Load storage
    const { swarmTabStates = {}, swarmRegistry = {} } =
        await chrome.storage.local.get(["swarmTabStates", "swarmRegistry"]);

    const now = Date.now();

    // Query PiP state for all tabs
    const pipChecks = await Promise.all(
        tabs.map(tab =>
            new Promise(resolve => {
                chrome.runtime.sendMessage({ action: "IS_PIP", tabId: tab.id }, res => {
                    resolve({ tabId: tab.id, isPip: res?.isPip || false });
                });
            })
        )
    );
    const pipMap = new Map(pipChecks.map(p => [p.tabId, p.isPip]));

    // [STABILITY WARNING] Logic b30 Revert: Pruning MUST be immediate.
    // DO NOT re-introduce grace periods or age checks for ghost entries.
    let registryDirty = false;
    const currentTabIds = new Set(tabs.map(t => t.id));

    Object.keys(swarmRegistry).forEach(key => {
        const tid = Number(key);
        if (!isNaN(tid) && !currentTabIds.has(tid)) {
            console.warn(`[Dashboard] Pruning stale ghost registry entry: ${tid} (Immediate)`);
            delete swarmRegistry[key];
            registryDirty = true;
        }
    });

    if (registryDirty) {
        // Save cleaned registry silently
        chrome.storage.local.set({ swarmRegistry: swarmRegistry });
    }

    // Build rows with 4-signal state derivation
    const rows = tabs.map(tab => {
        const sTabId = String(tab.id);
        const state = swarmTabStates[sTabId];
        const registry = swarmRegistry[sTabId];

        return {
            tabId: tab.id,
            title: tab.title,
            url: tab.url,
            domain: new URL(tab.url).hostname,
            provider: tab.url.includes('chatgpt.com') || tab.url.includes('openai.com') ? 'chatgpt' :
                tab.url.includes('gemini.google.com') ? 'gemini' :
                    tab.url.includes('deepseek.com') ? 'deepseek' : 'unknown',

            // Runtime state
            state: state || null,
            role: state?.role || null,
            isRegistered: state?.isRegistered || false,
            busy: state?.busy || false,
            lastSeenTs: state?.lastSeenTs || null,

            // Metadata
            meta: registry || null,
            metaRole: registry?.role || null,
            label: registry?.label || null,
            skill: registry?.skill || null,

            // Derived (4 signals)
            configured: !!registry,
            registered: !!state?.role,  // Based on role, not isRegistered
            alive: !!(state?.role && state?.lastSeenTs && (now - state.lastSeenTs < HEARTBEAT_TTL_MS)),
            connected: !!(state?.role && state?.lastSeenTs && (now - state.lastSeenTs < HEARTBEAT_TTL_MS)), // Alias for alive

            // PiP state (NEW)
            isPip: pipMap.get(tab.id) || false,

            // State classification
            tabState: getTabState(state, registry, now)
        };
    });

    return { rows, states: swarmTabStates, registry: swarmRegistry };
}

function showToast(message, type = 'info') {
    let container = document.getElementById('toast-container');
    if (!container) {
        container = document.createElement('div');
        container.id = 'toast-container';
        document.body.appendChild(container);
    }

    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;

    // SVG Icons Map
    const icons = {
        success: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>',
        error: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><line x1="15" y1="9" x2="9" y2="15"></line><line x1="9" y1="9" x2="15" y2="15"></line></svg>',
        info: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="16" x2="12" y2="12"></line><line x1="12" y1="8" x2="12.01" y2="8"></line></svg>',
        hub: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2L2 7l10 5 10-5-10-5z"></path><path d="M2 17l10 5 10-5"></path><path d="M2 12l10 5 10-5"></path></svg>'
    };

    toast.innerHTML = `
        <div class="toast-icon">${icons[type] || icons.info}</div>
        <div class="toast-message">${message}</div>
    `;

    container.appendChild(toast);

    // Initial state set in CSS, trigger animation
    requestAnimationFrame(() => {
        toast.classList.add('show');
    });

    // Auto-dismiss
    setTimeout(() => {
        toast.classList.remove('show');
        setTimeout(() => toast.remove(), 400);
    }, 4000); // Slightly longer for easier reading
}

async function scanChatGPTTabs() {
    const tabs = await chrome.tabs.query({
        url: [
            "*://chatgpt.com/*",
            "*://chat.openai.com/*",
            "*://gemini.google.com/*",
            "*://chat.deepseek.com/*"
        ]
    });
    const currentTabIds = new Set(tabs.map(t => t.id));

    // Detect new tabs
    const newTabIds = [...currentTabIds].filter(id => !previousTabIds.has(id));

    // Update previous tabs
    previousTabIds = currentTabIds;

    if (newTabIds.length > 0) {
        showToast(`Detected ${tabs.length} tabs (${newTabIds.length} new)`, 'success');

        // Highlight new tabs after render
        setTimeout(() => {
            newTabIds.forEach(tabId => {
                const row = document.querySelector(`.tab-row[data-tab-id="${tabId}"]`);
                if (row) {
                    row.classList.add('highlight-new');
                    setTimeout(() => row.classList.remove('highlight-new'), 2000);
                }
            });
        }, 100);
    }
    // No toast if no new tabs (avoid spam)


    return tabs;
}


// HUB PAGE LOGIC (UX Upgrade)
// ===========================================

// Keep existing buildSnapshotText and getHubTabId functions
// Keep existing buildSnapshotText and getHubTabId functions
function buildSnapshotText(states, registry) {
    const hubEntry = Object.entries(states || {}).find(([, s]) => s?.role === 'hub' || s?.role === 'swarm_hub');
    const hubTabId = hubEntry ? Number(hubEntry[0]) : null;

    const lines = [];
    lines.push("--- SWARM CONTEXT (SYSTEM DECLARATION) START ---");
    lines.push("# SWARM REGISTRY SNAPSHOT");
    lines.push(`generated_at: ${new Date().toISOString()}`);
    lines.push(`hub_tab_id: ${hubTabId || "UNKNOWN"}`);
    lines.push("");
    // [USER REQUEST] Hide Rules for cleaner context (Preserved as comment)
    /*
    lines.push("## RULES");
    lines.push("- This is context/manifest. Do not auto-dispatch.");
    lines.push("- Tabs are independent sessions. tab_id is the current address.");
    lines.push("- STATUS: [IDLE] = Ready, [BUSY] = Working, [STALE] = Offline/Slow, [OFFLINE] = Disconnected.");
    lines.push("");
    */
    lines.push("## WORKERS");

    const now = Date.now();
    const roleSkills = {}; // Collect unique skills by role

    for (const [tabId, meta] of Object.entries(registry || {})) {
        const tId = Number(tabId);

        // [USER REQUEST] Hide Hub Controller from Worker List to avoid confusion
        if (meta.role === 'hub' || meta.role === 'swarm_hub' || meta.label === 'Hub Controller') {
            continue;
        }

        // [EXTERNAL MODE] Hide workers in External Mode from Hub snapshot
        if (meta.external) {
            continue;
        }

        const state = states?.[tId];
        const label = meta?.label ? ` (${meta.label})` : "";
        let roleStr = "";
        let statusTag = "[OFFLINE]";

        // Logic mirrors getTabState
        const registered = !!state?.role;
        const alive = !!(state?.lastSeenTs && (now - state.lastSeenTs < 15000)); // 15s TTL
        const busy = !!state?.busy;

        if (registered && alive && !busy) {
            statusTag = "[IDLE]";
            roleStr = ` role=${state.role}`;
        } else if (registered && alive && busy) {
            statusTag = "[BUSY]";
            roleStr = ` role=${state.role}`;
        } else if (registered && !alive) {
            statusTag = "[STALE]";
            roleStr = ` role=${state.role}`;
        } else {
            statusTag = "[OFFLINE]";
            // If offline, we typically don't show the runtime role unless we want to hint what it WAS.
            // But for safety, let's omit role so Hub doesn't try to dispatch.
            if (meta.role) roleStr = ` role=${meta.role} (last known)`;
        }

        // [USER REQUEST] Hide Offline Workers from Snapshot
        if (statusTag === "[OFFLINE]") {
            continue;
        }

        lines.push(`- tab_id: ${tabId}${label} ${statusTag}${roleStr}`);

        // Collect skill if present
        if (meta?.role && meta?.skill && meta.skill.trim().length > 0) {
            // Only add if not already present (first one wins, or we assume they are identical for same role)
            if (!roleSkills[meta.role]) {
                roleSkills[meta.role] = meta.skill;
            }
        }
    }

    // Append Deduplicated Skills
    if (Object.keys(roleSkills).length > 0) {
        lines.push("");
        lines.push("## ROLES / SKILLS");
        for (const [role, skill] of Object.entries(roleSkills)) {
            lines.push(`### ${role}`);
            // Indent or just print raw? Raw is better for GPT to read as markdown.
            // But let's keep it clean.
            lines.push(skill.trim());
            lines.push(""); // Spacing
        }
    }

    lines.push("");
    lines.push("--- SWARM CONTEXT (SYSTEM DECLARATION) END ---");
    return lines.join("\n") + "\n";
}

async function getHubTabId() {
    const data = await chrome.storage.local.get('swarmTabStates');
    const states = data.swarmTabStates || {};
    const hub = Object.entries(states).find(([, s]) => s?.role === "hub" || s?.role === "swarm_hub");
    return hub ? Number(hub[0]) : null;
}

async function renderHubPage() {
    const vm = await loadViewModel();

    // Update Hub Status
    const hubId = await getHubTabId();
    const hubState = hubId ? vm.states[hubId] : null;

    document.getElementById('hubTabIdDisplay').textContent = hubId || 'NONE';
    document.getElementById('hubRoleDisplay').textContent = hubState?.role || '—';
    document.getElementById('hubConnectedDisplay').textContent =
        hubState?.isRegistered ? 'YES' : 'NO';

    // Update Active Badge
    const badge = document.getElementById('hubActiveIndicator');
    if (badge) {
        if (hubState?.isRegistered) {
            badge.textContent = "RUNNING";
            badge.className = "status-badge running";
        } else {
            badge.textContent = "STOPPED";
            badge.className = "status-badge stopped";
        }
    }

    // [AUDIO TOGGLE] Update UI from storage
    chrome.storage.local.get(["audioKeepAliveEnabled"], (res) => {
        const enabled = res.audioKeepAliveEnabled !== false; // Default to true
        const toggle = document.getElementById('audioKeepAliveToggle');
        const audioBadge = document.getElementById('audioStatusBadge');

        // GUARD: Only update if different to avoid re-triggering events (sanity check)
        if (toggle && toggle.checked !== enabled) {
            toggle.checked = enabled;
        }

        if (audioBadge) {
            const currentBadgeText = enabled ? "ON" : "OFF";
            if (audioBadge.textContent !== currentBadgeText) {
                audioBadge.textContent = currentBadgeText;
                audioBadge.className = enabled ? "status-badge running" : "status-badge stopped";
            }
        }
    });

    const configuredCount = Object.keys(vm.registry).length;
    const connectedCount = Object.values(vm.states)
        .filter(s => s.role && s.isRegistered).length;

    document.getElementById('configuredCountDisplay').textContent = configuredCount;
    document.getElementById('connectedCountDisplay').textContent = connectedCount;

    // Disable buttons if no hub
    document.getElementById('focusHubBtn').disabled = !hubId;
    document.getElementById('disconnectHubBtn').disabled = !hubId;
    document.getElementById('injectSnapshotBtn').disabled = !hubId;

    // Render hub selection list
    renderHubTabsList(vm);

    // Render worker management list (NEW - full feature parity with Registry)
    renderHubWorkersList(vm);

    // Generate initial snapshot
    regenerateSnapshot();
}

function renderHubTabsList(vm) {
    const list = document.getElementById('hubTabsList');
    list.innerHTML = '';

    if (vm.rows.length === 0) {
        list.innerHTML = `
            <div class="empty-state">
                No AI tabs detected. Open ChatGPT / Gemini / DeepSeek to set a Hub.
            </div>
        `;
        return;
    }

    // Check if ANY Hub exists
    const existingHubEntry = Object.entries(vm.registry || {}).find(([, meta]) => meta.role === 'hub');
    const hasExistingHub = !!existingHubEntry;
    const existingHubId = existingHubEntry ? Number(existingHubEntry[0]) : null;

    // Check if that Hub is actually RUNNING (Connected)
    const isHubRunning = existingHubId && vm.states[existingHubId]?.isRegistered;

    vm.rows.forEach(row => {
        const isCurrentHub = (row.tabId === existingHubId);
        const div = document.createElement('div');
        div.className = 'hub-tab-row';
        div.innerHTML = `
            <div>
                <strong>${row.title}</strong>
                <span class="tab-id-small">Tab ${row.tabId}</span>
            </div>
            <div class="hub-tab-actions">
                <button class="btn-set-hub" data-id="${row.tabId}">Set as HUB</button>
                <button class="secondary btn-focus-hub" data-id="${row.tabId}">Focus</button>
            </div>
        `;

        const setBtn = div.querySelector('.btn-set-hub');

        // LOCK: Multi-Hub Logic (Final Refined)
        if (isCurrentHub) {
            if (isHubRunning) {
                // Case 1: Hub is Active & Running -> Disabled
                setBtn.textContent = "Active Hub ✅";
                setBtn.disabled = true;
                setBtn.style.background = "#2e7d32";
                setBtn.style.cursor = "default";
                setBtn.style.boxShadow = "none";
            } else {
                // Case 2: Hub is Configured but Offline -> ALLOW RE-ENABLE
                setBtn.textContent = "Re-enable Hub 🔄";
                setBtn.title = "Hub is configured but disconnected. Click to re-connect.";
                setBtn.style.background = "#1976d2"; // Blue for action
                setBtn.style.cursor = "pointer";
                setBtn.disabled = false; // Enabled!
            }
        } else if (hasExistingHub && isHubRunning) {
            // Case 3: Another Hub is Running -> Strict Lock
            setBtn.textContent = "Hub Running 🔒";
            setBtn.disabled = true;
            setBtn.title = "Current Hub is active. Disconnect it first to switch.";
            setBtn.style.opacity = "0.5";
            setBtn.style.cursor = "not-allowed";
        } else if (hasExistingHub && !isHubRunning) {
            // Case 4: Another Hub exists but Offline -> Allow Switch
            setBtn.textContent = "Switch Hub ⚠️";
            setBtn.title = "Existing Hub is offline. Click to takeover role.";
            setBtn.style.background = "#ff9800";
            setBtn.style.border = "1px solid #e65100";
        }

        // Set as Hub Logic
        setBtn.addEventListener('click', async () => {
            // ... existing logic ...
            // (Though button is disabled above, we keep logic for safety/future re-enabling)
            const tabId = Number(row.tabId);

            // Step 1: Add metadata FIRST
            const registry = await getRegistry();

            // CLEANUP: Remove "hub" role from any other tabs (Enforce Uniqueness)
            for (const [tId, meta] of Object.entries(registry)) {
                if (meta.role === 'hub') {
                    // removing the role/label so it stops being a "Hub Controller"
                    // If re-enabling on same tab, we must also clear it first to trigger fresh update
                    delete registry[tId];
                }
            }

            registry[tabId] = {
                label: "Hub Controller",
                role: "hub",
                // skill: "Central coordinator for swarm operations" 
                // Changed to empty string per user request (placeholder logic in modal)
                skill: ""
            };
            await saveRegistry(registry);

            // Step 2: Then register as hub
            chrome.runtime.sendMessage({
                action: "CONNECT_WORKER",
                role: "hub",
                tabId: tabId
            }, (res) => {
                if (res?.success) {
                    showToast(`Hub set to Tab ${tabId}`, 'hub');
                    logHub(`Hub set to Tab ${tabId}`);
                    // Storage listener will auto-refresh
                } else {
                    showToast(`Set Hub failed: ${res?.error}`, 'error');
                }
            });
        });

        // Focus
        div.querySelector('.btn-focus-hub').addEventListener('click', () => {
            chrome.runtime.sendMessage({
                action: "FOCUS_TAB",
                tabId: Number(row.tabId)
            });
        });

        list.appendChild(div);
    });
}

let lastHubWorkerFingerprint = "";

function renderHubWorkersList(vm) {
    const list = document.getElementById('hubWorkersList');

    // Search Filter
    const searchInput = document.getElementById('hubWorkerSearch');
    const filter = searchInput ? searchInput.value.toLowerCase().trim() : '';

    // DIFF CHECK
    // Must include 'filter' in fingerprint so typing triggers re-render
    const fingerprint = JSON.stringify({
        rows: vm.rows.map(r => ({
            id: r.tabId,
            state: r.tabState,
            role: r.role,
            pip: r.isPip,
            title: r.title,
            busy: r.busy
        })),
        filter: filter,
        tick: Math.floor(Date.now() / 60000) // Force refresh every 60s
    });

    if (fingerprint === lastHubWorkerFingerprint) return;
    lastHubWorkerFingerprint = fingerprint;

    list.innerHTML = ''; // Start clean

    let rows = vm.rows;
    if (filter) {
        rows = rows.filter(row => {
            const content = `${row.tabId} ${row.title} ${row.role || ''} ${row.url || ''} ${row.label || ''} ${row.skill || ''}`.toLowerCase();
            return content.includes(filter);
        });
    }

    if (rows.length === 0) {
        if (vm.rows.length === 0) {
            list.innerHTML = '<div class="empty-state">No AI tabs detected. Open ChatGPT / Gemini / DeepSeek to add workers.</div>';
        } else {
            list.innerHTML = '<div class="empty-state">No workers match your search.</div>';
        }
        return;
    }

    // Reuse createTabRow from Registry for full feature parity
    rows.forEach(row => {
        const tabRow = createTabRow(row);
        list.appendChild(tabRow);
    });
}

function autoGrow(el) {
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight + 4, 900) + 'px';
}

let lastSnapshotFingerprint = "";

async function regenerateSnapshot() {
    const { swarmTabStates = {}, swarmRegistry = {} } =
        await chrome.storage.local.get(["swarmTabStates", "swarmRegistry"]);

    // STABILITY FIX: Fingerprint unique data to prevent re-renders when only time changes
    // We ignore lastSeenTs in states to avoid ticking updates, similar to renderRegistry
    const cleanStates = {};
    for (const [k, v] of Object.entries(swarmTabStates)) {
        cleanStates[k] = { ...v, lastSeenTs: 0 }; // normalization
    }

    const fingerprint = JSON.stringify({
        states: cleanStates,
        registry: swarmRegistry
    });

    // DEBUG: Disable fingerprinting to ensure UI updates
    // if (fingerprint === lastSnapshotFingerprint) return;
    lastSnapshotFingerprint = fingerprint;

    const snapshot = buildSnapshotText(swarmTabStates, swarmRegistry);
    const preview = document.getElementById('snapshotPreview');

    if (preview) {
        // Even with fingerprint, checking value safety is good practice
        if (preview.value !== snapshot) {
            preview.value = snapshot;
            autoGrow(preview);
        }
    }

    document.getElementById('lastSnapshotDisplay').textContent =
        new Date().toLocaleTimeString('en-US', { hour12: true, hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

// Event Listeners
document.getElementById('regenerateSnapshotBtn')?.addEventListener('click', () => {
    regenerateSnapshot();
    showToast('Snapshot regenerated', 'success');
});

document.getElementById('editableToggle')?.addEventListener('change', (e) => {
    document.getElementById('snapshotPreview').readOnly = !e.target.checked;
});

document.getElementById('copySnapshotBtn')?.addEventListener('click', async () => {
    const snapshot = document.getElementById('snapshotPreview').value;
    try {
        await navigator.clipboard.writeText(snapshot);
        showToast('Snapshot copied to clipboard', 'success');
        logHub("✅ Snapshot copied to clipboard.");
    } catch (err) {
        showToast('Copy failed: ' + err, 'error');
        logHub("❌ Copy failed: " + err);
    }
});

document.getElementById('focusHubBtn')?.addEventListener('click', async () => {
    const hubId = await getHubTabId();
    if (hubId) {
        chrome.runtime.sendMessage({ action: "FOCUS_TAB", tabId: hubId }, (res) => {
            if (!res?.success) {
                showToast('Focus failed: ' + res?.error, 'error');
                logHub("❌ Focus failed: " + res?.error);
            }
        });
    } else {
        showToast('No Hub Tab found', 'error');
        logHub("❌ No Hub Tab found.");
    }
});

document.getElementById('disconnectHubBtn')?.addEventListener('click', async () => {
    const hubId = await getHubTabId();
    if (!hubId) return;

    // PATCH 1: Liveness check - hub tab có còn tồn tại không?
    try {
        await chrome.tabs.get(hubId);
    } catch (e) {
        // Hub stale -> dọn state trong storage để tránh mis-sync
        const data = await chrome.storage.local.get('swarmTabStates');
        const states = data.swarmTabStates || {};
        const key = String(hubId);
        delete states[key];
        await chrome.storage.local.set({ swarmTabStates: states });

        showToast(`Hub tab ${hubId} not found. Cleaned stale state.`, 'info');
        logHub(`⚠️ Hub stale: ${hubId}. State cleaned.`);
        setTimeout(renderHubPage, 200);
        return;
    }

    // Tab còn sống -> UNREGISTER bình thường
    chrome.runtime.sendMessage({
        action: "UNREGISTER",
        tabId: hubId
    }, (res) => {
        if (res?.success) {
            showToast('Hub disconnected', 'hub');
            logHub('Hub disconnected');
            setTimeout(renderHubPage, 500);
        } else {
            showToast('Disconnect failed: ' + (res?.error || 'unknown'), 'error');
            logHub('❌ Disconnect failed: ' + (res?.error || 'unknown'));
        }
    });
});

document.getElementById('injectSnapshotBtn')?.addEventListener('click', async () => {
    const hubId = await getHubTabId();
    if (!hubId) {
        showToast('No Hub Tab found', 'error');
        logHub("❌ No Hub Tab found! Please register a Hub first.");
        return;
    }

    const snapshot = document.getElementById('snapshotPreview').value;
    logHub(`Injecting Draft Snapshot to Hub (Tab ${hubId})...`);

    chrome.tabs.sendMessage(hubId, { action: "INJECT_DRAFT", text: snapshot }, (res) => {
        if (chrome.runtime.lastError) {
            logHub("⚠️ First attempt failed. Accessing tab directly...");

            // Fallback: Inject content script if missing, then retry
            chrome.scripting.executeScript({
                target: { tabId: hubId },
                files: ['content.js']
            }, () => {
                if (chrome.runtime.lastError) {
                    logHub("❌ Critical Fallback Error: " + chrome.runtime.lastError.message);
                    showToast('Inject failed', 'error');
                } else {
                    // Retry message after injection
                    setTimeout(() => {
                        chrome.tabs.sendMessage(hubId, { action: "INJECT_DRAFT", text: snapshot }, (r2) => {
                            if (r2?.success) {
                                logHub("✅ Recovered & Injected Draft!");
                                showToast('Draft injected to Hub (not sent)', 'success');
                            } else {
                                logHub("❌ Failed after recovery attempt.");
                                showToast('Inject failed after recovery', 'error');
                            }
                        });
                    }, 500);
                }
            });
        } else {
            logHub("✅ Draft Injected into Hub input (NOT SENT).");
            showToast('Draft injected to Hub (not sent)', 'success');
        }
    });
});

// [AUDIO TOGGLE] Event Listener
let audioToggleDebounceTimer = null;
document.getElementById('audioKeepAliveToggle')?.addEventListener('change', async (e) => {
    // GUARD: Only react to intentional user interaction to avoid toast spam during auto-refresh
    if (!e.isTrusted) return;

    const enabled = e.target.checked;

    // Update badge immediately for responsive UI
    const badge = document.getElementById('audioStatusBadge');
    if (badge) {
        badge.textContent = enabled ? "ON" : "OFF";
        badge.className = enabled ? "status-badge running" : "status-badge stopped";
    }

    // Debounce both Storage and Toast
    clearTimeout(audioToggleDebounceTimer);
    audioToggleDebounceTimer = setTimeout(async () => {
        await chrome.storage.local.set({ audioKeepAliveEnabled: enabled });
        showToast(`Audio Keep-Alive ${enabled ? 'Enabled' : 'Disabled'}`, 'info');
        logHub(`Audio Keep-Alive set to: ${enabled ? 'ON' : 'OFF'}`);
    }, 400); // 400ms cooldown for spam protection
});

// Initialize Hub page on load
renderHubPage();


// [NEW FEATURE] Inject Draft + Focus
document.getElementById('injectFocusBtn')?.addEventListener('click', async () => {
    const hubId = await getHubTabId();
    if (!hubId) {
        showToast('No Hub Tab found', 'error');
        logHub("❌ No Hub Tab found! Please register a Hub first.");
        return;
    }

    const snapshot = document.getElementById('snapshotPreview').value;
    logHub(`Injecting Draft + Focusing Hub (Tab ${hubId})...`);

    // 1. Inject Draft
    chrome.tabs.sendMessage(hubId, { action: "INJECT_DRAFT", text: snapshot }, (res) => {
        const handleFocus = () => {
            // 2. Focus on Success
            chrome.runtime.sendMessage({ action: "FOCUS_TAB", tabId: hubId }, (fRes) => {
                if (fRes?.success) {
                    logHub("✅ Focused Hub Tab.");
                } else {
                    logHub("⚠️ Focus failed: " + fRes?.error);
                }
            });
        };

        if (chrome.runtime.lastError) {
            // Fallback logic specific to injection failure (reuse existing retry logic)
            logHub("⚠️ First attempt failed. Accessing tab directly...");
            chrome.scripting.executeScript({
                target: { tabId: hubId },
                files: ['content.js']
            }, () => {
                if (chrome.runtime.lastError) {
                    logHub("❌ Critical Fallback Error: " + chrome.runtime.lastError.message);
                    showToast('Inject failed', 'error');
                } else {
                    setTimeout(() => {
                        chrome.tabs.sendMessage(hubId, { action: "INJECT_DRAFT", text: snapshot }, (r2) => {
                            if (r2?.success) {
                                logHub("✅ Recovered & Injected Draft!");
                                showToast('Draft injected + Focused', 'success');
                                handleFocus();
                            } else {
                                logHub("❌ Failed after recovery attempt.");
                                showToast('Inject failed after recovery', 'error');
                            }
                        });
                    }, 500);
                }
            });
        } else {
            logHub("✅ Draft Injected into Hub input.");
            showToast('Draft injected + Focused', 'success');
            handleFocus();
        }
    });
});


// ===========================================
// REGISTRY PAGE LOGIC (UX Upgrade)
// ===========================================

let lastRenderFingerprint = "";

async function renderRegistry() {
    // Auto-scan tabs on every render (happens on page load and every 5s)
    await scanChatGPTTabs();

    const vm = await loadViewModel();

    // DIFF CHECK
    // Create a fingerprint of the data that affects structure/buttons.
    // We intentionally ignore 'lastSeenTs' precise values so we don't re-render just for timestamp ticks.
    const fingerprint = JSON.stringify({
        rows: vm.rows.map(r => ({
            id: r.tabId,
            state: r.tabState,
            role: r.role,
            pip: r.isPip,
            title: r.title,
            url: r.url
        })),
        // Force refresh every 60s to update "Last seen Xm ago" roughly
        tick: Math.floor(Date.now() / 60000)
    });

    // If data is identical to last render, skip DOM update (preserves click events/focus)
    if (fingerprint === lastRenderFingerprint) {
        return;
    }
    lastRenderFingerprint = fingerprint;

    const list = document.getElementById('chatgptTabsList');
    list.innerHTML = '';

    if (vm.rows.length === 0) {
        list.innerHTML = '<div class="empty-state">No AI tabs detected. Open ChatGPT / Gemini / DeepSeek in a new tab.</div>';
        updateBulkActionButtons();
        return;
    }

    vm.rows.forEach(row => {
        const rowDiv = createTabRow(row);
        list.appendChild(rowDiv);
    });

    // Show bulk actions bar if tabs exist
    document.getElementById('bulkActionsBar').style.display = 'flex';
    syncSelectAllCheckbox();
    updateBulkButtons();
}

function createTabRow(row) {
    const div = document.createElement('div');
    div.className = 'tab-row';
    div.dataset.tabId = row.tabId;

    // Build badges
    const badges = [];

    // Provider Badge
    const providerMap = {
        'chatgpt': { label: '🟢 ChatGPT', class: 'badge provider chatgpt' },
        'gemini': { label: '🔵 Gemini', class: 'badge provider gemini' },
        'deepseek': { label: '🟣 DeepSeek', class: 'badge provider deepseek' },
        'unknown': { label: '❓ Unknown', class: 'badge provider unknown' }
    };
    const pInfo = providerMap[row.provider] || providerMap.unknown;
    badges.push(`<span class="${pInfo.class}">${pInfo.label}</span>`);

    // PiP Badge (NEW)
    if (row.isPip) {
        badges.push(`<span class="badge pip">📌 PiP</span>`);
    }

    // State-specific badges
    const state = row.tabState;

    if (state === 'S3_REGISTERED_ALIVE_IDLE' || state === 'S4_REGISTERED_ALIVE_BUSY') {
        badges.push(`<span class="badge connected">CONNECTED</span>`);
        const roleClass = (row.role === 'hub') ? 'badge role hub' : 'badge role';
        badges.push(`<span class="${roleClass}">ROLE: ${row.role}</span>`);
    } else if (state === 'S5_REGISTERED_STALE') {
        badges.push(`<span class="badge stale">STALE</span>`);
        const roleClass = (row.role === 'hub') ? 'badge role hub' : 'badge role';
        badges.push(`<span class="${roleClass}">ROLE: ${row.role}</span>`);
        if (row.lastSeenTs) {
            const ago = Math.floor((Date.now() - row.lastSeenTs) / 1000);
            badges.push(`<span class="badge">Last seen: ${ago}s ago</span>`);
        }
    } else {
        badges.push(`<span class="badge disconnected">DISCONNECTED</span>`);
    }

    if (row.meta?.external) {
        badges.push(`<span class="badge external" title="Reserved for external tools">EXTERNAL</span>`);
    }

    if (state === 'S4_REGISTERED_ALIVE_BUSY') {
        badges.push(`<span class="badge busy">BUSY</span>`);

        // UX Enhancement: Detect fast re-locks (less than 3 seconds since manual unlock)
        if (row.lastManualUnlockTs && (Date.now() - row.lastManualUnlockTs < 3000)) {
            badges.push(`<span class="badge stale" style="background:#ff9800;">Task Still Pending</span>`);
        }
    }

    if (row.configured) {
        badges.push(`<span class="badge configured">CONFIGURED</span>`);
    } else if (state !== 'S3_REGISTERED_ALIVE_IDLE' && state !== 'S4_REGISTERED_ALIVE_BUSY' && state !== 'S5_REGISTERED_STALE') {
        badges.push(`<span class="badge not-configured">NOT CONFIGURED</span>`);
    }

    // Build actions based on state machine
    const actions = [];

    // Always available
    actions.push(`<button class="secondary btn-focus" data-id="${row.tabId}">Focus</button>`);

    // PiP Toggle Button (NEW - always available)
    if (row.isPip) {
        actions.push(`<button class="btn-pip secondary" data-id="${row.tabId}" title="Exit PiP">📤 UnPiP</button>`);
    } else {
        actions.push(`<button class="btn-pip" data-id="${row.tabId}" title="Open in Picture-in-Picture">📌 PiP</button>`);
    }

    // State-specific actions
    switch (state) {
        case 'S1_DETECTED_UNCONFIGURED':
            actions.push(`<button class="btn-connect-s1" data-id="${row.tabId}">Connect</button>`);
            actions.push(`<button class="secondary btn-add-meta" data-id="${row.tabId}">Edit</button>`);
            break;

        case 'S2_CONFIGURED_DISCONNECTED':
            actions.push(`<button class="secondary btn-edit-meta" data-id="${row.tabId}">Edit</button>`);
            if (row.metaRole) {
                actions.push(`<button class="btn-connect" data-id="${row.tabId}">Connect</button>`);
            } else {
                actions.push(`<button class="btn-connect" data-id="${row.tabId}" disabled title="Set role first">Connect</button>`);
            }
            actions.push(`<button class="secondary danger btn-remove" data-id="${row.tabId}">Remove</button>`);
            break;

        case 'S3_REGISTERED_ALIVE_IDLE':
            actions.push(`<button class="secondary btn-edit-meta" data-id="${row.tabId}">Edit</button>`);
            actions.push(`<button class="danger btn-disconnect" data-id="${row.tabId}">Disconnect</button>`);
            if (row.configured) {
                actions.push(`<button class="secondary danger btn-disconnect-remove" data-id="${row.tabId}" title="Disconnect and Remove Configuration">Destroy</button>`);
            }
            break;

        case 'S4_REGISTERED_ALIVE_BUSY':
            actions.push(`<button class="secondary btn-edit-meta" data-id="${row.tabId}">Edit</button>`);

            actions.push(`<button class="secondary btn-unlock" data-id="${row.tabId}" title="Force reset local busy state">Unlock Tab</button>`);
            actions.push(`<button class="btn-recover" style="background:#f44336; color:#fff;" data-id="${row.tabId}" title="Force server to cancel this pending task">Cancel Task</button>`);




            actions.push(`<button class="danger btn-disconnect" data-id="${row.tabId}" data-confirm="Worker is BUSY, disconnect anyway?">Disconnect</button>`);
            break;

        case 'S5_REGISTERED_STALE':
            actions.push(`<button class="secondary btn-edit-meta" data-id="${row.tabId}">Edit</button>`);
            actions.push(`<button class="btn-reconnect" data-id="${row.tabId}">Reconnect</button>`);
            actions.push(`<button class="secondary danger btn-disconnect" data-id="${row.tabId}">Disconnect</button>`);
            break;
    }



    div.innerHTML = `
        <div class="tab-row-left">
            <div class="tab-title">${row.title}</div>
            <div class="tab-url">${row.url}</div>
            <div class="tab-id">
                <code>tab_id: ${row.tabId}</code>
                <button class="icon-btn btn-copy-id" data-id="${row.tabId}">📋</button>
            </div>
        </div>
        <div class="tab-row-mid">
            ${badges.join('')}
        </div>
        <div class="tab-row-right">
            <label class="select-checkbox">
                <input type="checkbox" class="tab-select" data-id="${row.tabId}">
            </label>
            ${actions.join('')}
        </div>
        <div class="inline-editor" id="editor-${row.tabId}" style="display:none;">
            <!-- Inline metadata editor will be injected here -->
        </div>
    `;

    // Attach handlers after DOM is ready (next tick)
    // Restore selection state (Synchronous to avoid race with updateBulkButtons)
    const cb = div.querySelector('.tab-select');
    if (cb) {
        cb.checked = SELECTED_TAB_IDS.has(Number(row.tabId));

        // Update store on change
        cb.addEventListener('change', () => {
            const id = Number(cb.dataset.id);
            if (cb.checked) SELECTED_TAB_IDS.add(id);
            else SELECTED_TAB_IDS.delete(id);

            syncSelectAllCheckbox();
            updateBulkButtons();
        });
    }

    // Attach handlers after DOM is ready (next tick)
    setTimeout(() => {
        attachTabRowHandlers(div, row);

        // Attach S1 Connect handler
        div.querySelector('.btn-connect-s1')?.addEventListener('click', () => {
            // Open modal with auto-connect flag
            toggleInlineEditor(row.tabId, row, true);
        });
    }, 0);
    return div;
}

function attachTabRowHandlers(div, row) {
    const tabId = row.tabId;

    // Focus
    div.querySelector('.btn-focus')?.addEventListener('click', () => {
        chrome.runtime.sendMessage({ action: "FOCUS_TAB", tabId }, (res) => {
            if (res?.success) showToast(`Focused Tab ${tabId}`, 'success');
            else showToast(`Focus failed: ${res?.error}`, 'error');
        });
    });

    // PiP Toggle (NEW)
    div.querySelector('.btn-pip')?.addEventListener('click', () => {
        chrome.runtime.sendMessage({
            action: "TOGGLE_PIP",
            tabId: Number(tabId),
            options: { noFocus: true } // Don't auto-focus on UnPiP
        }, (res) => {
            if (res?.ok) {
                showToast(
                    res.isNowPip
                        ? `Tab ${tabId} entered PiP mode`
                        : `Tab ${tabId} exited PiP mode`,
                    'success'
                );
                // Refresh UI to update button/badge
                setTimeout(() => {
                    renderRegistry();
                    const vm = loadViewModel();
                    vm.then(data => {
                        if (document.querySelector('.page.active')?.id === 'hubPage') {
                            renderHubWorkersList(data);
                        }
                    });
                }, 300);
            } else {
                showToast(`PiP toggle failed: ${res?.error}`, 'error');
            }
        });
    });

    // Add/Edit Metadata
    div.querySelector('.btn-add-meta, .btn-edit-meta')?.addEventListener('click', () => {
        toggleInlineEditor(tabId, row);
    });

    // Connect
    div.querySelector('.btn-connect')?.addEventListener('click', async () => {
        const registry = await getRegistry();
        const role = (registry[tabId] || registry[String(tabId)])?.role;
        if (!role) {
            showToast('No role configured', 'error');
            return;
        }

        chrome.runtime.sendMessage({
            action: "CONNECT_WORKER",
            role,
            tabId: Number(tabId)
        }, (res) => {
            if (res?.success) {
                showToast(`Connected Tab ${tabId} as ${role}`, 'success');
                // Dual-layer refresh: storage listener (fast) + fallback (reliable)
                setTimeout(renderRegistry, 500);
            } else {
                showToast(`Connect failed: ${res?.error}`, 'error');
            }
        });
    });

    // Unlock (Local State + Backend Sync)
    div.querySelector('.btn-unlock')?.addEventListener('click', async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        btn.textContent = 'Unlocking...';

        // --- [CLEAN FIX: SYNC WITH BACKEND] ---
        try {
            const { swarmToken } = await chrome.storage.local.get('swarmToken');
            const controllerUrl = await getControllerUrl();
            console.log(`SWARM: Requesting backend unlock (requeue) for tab ${tabId}...`);
            await fetch(`${controllerUrl}/v1/swarm/tabs/${tabId}/recover?action=requeue`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${swarmToken}`
                }
            });
        } catch (err) {
            console.warn("SWARM: Backend unlock sync failed, proceeding with local unlock:", err);
        }

        chrome.runtime.sendMessage({
            action: "UNLOCK",
            tabId: Number(tabId)
        }, async (res) => {
            if (res?.success) {
                showToast(`Tab unlocked and requeued on host.`, 'success');
                // Persist the manual unlock timestamp into the registry to detect quick relocks
                const registry = await getRegistry();
                const sTabId = String(tabId);
                if (registry[sTabId]) {
                    registry[sTabId].lastManualUnlockTs = Date.now();
                    await saveRegistry(registry);
                }

                setTimeout(renderRegistry, 500);
            } else {
                showToast(`Unlock failed: ${res?.error}`, 'error');
                btn.disabled = false;
                btn.textContent = 'Unlock Tab';
            }
        });
    });

    // Cancel Task (Server State)
    div.querySelector('.btn-recover')?.addEventListener('click', async (e) => {
        const confirmed = await swarmDialog({
            title: 'Cancel Task',
            message: `Force the server to unassign and PERMANENTLY CANCEL the current stuck task from Tab ${tabId}?`,
            type: 'confirm',
            confirmText: 'Cancel Task',
            cancelText: 'Keep Waiting'
        });
        if (!confirmed) return;

        const btn = e.currentTarget;
        btn.disabled = true;
        btn.textContent = 'Canceling...';

        try {
            const { swarmToken } = await chrome.storage.local.get('swarmToken');
            const controllerUrl = await getControllerUrl();

            const res = await fetch(`${controllerUrl}/v1/swarm/tabs/${tabId}/recover?action=cancel`, {
                method: 'POST',
                headers: {
                    'Authorization': `Bearer ${swarmToken}`
                }
            });

            if (res.ok) {
                showToast(`Task canceled successfully. Tab is now permanently free.`, 'success');
                // Also unlock locally to clear the visual state instantly
                chrome.runtime.sendMessage({ action: "UNLOCK", tabId: Number(tabId) });

                const registry = await getRegistry();
                const sTabId = String(tabId);
                if (registry[sTabId]) {
                    delete registry[sTabId].lastManualUnlockTs;
                    await saveRegistry(registry);
                }

                setTimeout(renderRegistry, 500);
            } else {
                const errData = await res.json().catch(() => ({}));
                showToast(`Server Cancel Failed: ${errData.detail || res.status}`, 'error');
                btn.disabled = false;
                btn.textContent = 'Cancel Task';
            }
        } catch (err) {
            showToast(`Network error: ${err.message}`, 'error');
            btn.disabled = false;
            btn.textContent = 'Cancel Task';
        }
    });

    // Disconnect

    div.querySelector('.btn-disconnect')?.addEventListener('click', () => {
        chrome.runtime.sendMessage({
            action: "UNREGISTER",
            tabId: Number(tabId)
        }, (res) => {
            if (res?.success) {
                showToast(`Disconnected Tab ${tabId}`, 'success');
                // Dual-layer refresh: storage listener (fast) + fallback (reliable)
                setTimeout(renderRegistry, 500);
            } else {
                showToast(`Disconnect failed: ${res?.error}`, 'error');
            }
        });
    });

    // Disconnect & Remove (2-step action)
    div.querySelector('.btn-disconnect-remove')?.addEventListener('click', async () => {
        const confirmed = await swarmDialog({
            title: 'Disconnect & Remove',
            message: `Disconnect and remove metadata for Tab ${tabId}?`,
            type: 'confirm',
            confirmText: 'Yes, Disconnect',
            cancelText: 'Cancel'
        });
        if (!confirmed) return;

        // Step 1: Disconnect
        chrome.runtime.sendMessage({
            action: "UNREGISTER",
            tabId: Number(tabId)
        }, async (res) => {
            if (res?.success) {
                showToast(`Disconnected Tab ${tabId}`, 'success');

                // Step 2: Remove metadata
                const registry = await getRegistry();
                delete registry[String(tabId)];
                await saveRegistry(registry);
                showToast(`Removed metadata for Tab ${tabId}`, 'success');

                // Dual-layer refresh: storage listener (fast) + fallback (reliable)
                setTimeout(renderRegistry, 500);
            } else {
                showToast(`Disconnect failed: ${res?.error}`, 'error');
            }
        });
    });

    // Remove (only when not connected)
    div.querySelector('.btn-remove')?.addEventListener('click', async () => {
        const confirmed = await swarmDialog({
            title: 'Remove Metadata',
            message: `Remove metadata for Tab ${tabId}?`,
            type: 'confirm',
            confirmText: 'Remove',
            cancelText: 'Keep'
        });
        if (!confirmed) return;

        const registry = await getRegistry();
        delete registry[String(tabId)];
        await saveRegistry(registry);
        showToast(`Removed metadata for Tab ${tabId}`, 'success');
        // Dual-layer refresh: storage listener (fast) + fallback (reliable)
        setTimeout(renderRegistry, 500);
    });

    // Copy ID
    div.querySelector('.btn-copy-id')?.addEventListener('click', async () => {
        await navigator.clipboard.writeText(String(tabId));
        showToast(`Copied Tab ID: ${tabId}`, 'success');
    });

    // Checkbox change - handled in createTabRow now for state sync, 
    // but keeping updateBulkButtons here as backup or if attached strictly to DOM elsewhere won't hurt, 
    // though the createTabRow handler covers it. 
    // We can remove the duplicate listener if createTabRow handles it. 
    // div.querySelector('.tab-select')?.addEventListener('change', updateBulkButtons);
}

async function toggleInlineEditor(tabId, row, autoConnect = false) {
    const backdrop = document.getElementById('metaModalBackdrop');
    const body = document.getElementById('metaModalBody');
    const sub = document.getElementById('metaModalSub');
    const btnClose = document.getElementById('metaModalClose');
    const btnCancel = document.getElementById('metaModalCancel');
    const btnSave = document.getElementById('metaModalSave');

    const registry = await getRegistry();
    const { swarmToken } = await chrome.storage.local.get('swarmToken');
    const controllerUrl = await getControllerUrl();

    // P2 FIX: Strictly use String keys for storage consistency
    const sTabId = String(tabId);
    const meta = registry[sTabId] || { label: '', role: '', skill: '' };

    // Title/subtitle
    const titleText = row?.title ? row.title : 'Tab';
    sub.textContent = `Tab ${tabId} · ${titleText}`;

    // Dynamic placeholder for Hub
    const isHub = (meta.role === 'hub' || row?.role === 'hub');
    const skillPlaceholder = isHub
        ? "Central coordinator for swarm operations"
        : "Describe capabilities...";

    // Render form with 2-column grid
    body.innerHTML = `
        <div class="modal-grid" style="display: grid; grid-template-columns: 1.2fr 1fr; gap: 20px; align-items: start;">
            <!-- Left Column: Core Metadata -->
            <div class="modal-col-left">
                <div class="form-group">
                    <label>Label:</label>
                    <input type="text" class="inp-label" value="${meta.label || ''}">
                </div>
                <div class="form-group">
                    <label>Role (Agent ID):</label>
                    <input type="text" class="inp-role" value="${meta.role || row?.role || ''}" placeholder="agent-${tabId}">
                </div>
                
                <div class="preset-section">
                    <label>Presets / Quick Specs:</label>
                    <div class="preset-grid" id="presetGrid">
                        <!-- Presets loaded here -->
                    </div>
                    <div class="preset-actions">
                        <button class="btn-save-preset" id="saveAsPresetBtn">+ Save Current as Preset</button>
                    </div>
                </div>

                <div class="form-group">
                    <label>Skill / Spec (Markdown):</label>
                    <textarea class="inp-skill" style="height: 180px;" placeholder="${skillPlaceholder}">${meta.skill || ''}</textarea>
                </div>
            </div>

            <!-- Right Column: External & Integration -->
            <div class="modal-col-right" style="background: rgba(255,255,255,0.03); padding: 15px; border-radius: 8px; border: 1px solid #333;">
                <div class="form-group row-group" style="margin-bottom: 10px;">
                    <input type="checkbox" class="inp-external" id="chkExternal${tabId}" ${meta.external ? 'checked' : ''}>
                    <label for="chkExternal${tabId}"><strong style="color: #ff9800;">External Mode (API Only)</strong></label>
                </div>
                
                <div class="form-group row-group" style="margin-bottom: 10px;">
                    <input type="checkbox" class="inp-stream-sync" id="chkStreamSync${tabId}" ${meta.stream_external_enabled ? 'checked' : ''}>
                    <label for="chkStreamSync${tabId}"><strong style="color: #4CAF50;">Enable external stream sync</strong></label>
                </div>
                
                <div class="stream-alias-group" style="margin-bottom: 20px; border-bottom: 1px solid #444; padding-bottom: 15px; padding-left: 20px; display: ${meta.stream_external_enabled ? 'block' : 'none'};">
                    <div class="form-group" style="padding: 10px; background: rgba(76, 175, 80, 0.05); border-left: 3px solid #4CAF50; border-radius: 4px;">
                        <label style="color: #4CAF50;">External stream alias (Optional):</label>
                        <input type="text" class="inp-stream-alias" value="${meta.stream_external_alias || ''}" placeholder="e.g. customerA-order-agent" style="margin-top: 5px;">
                        <p style="font-size: 10px; color: #888; margin-top: 5px; margin-bottom: 0;">Leave blank to broadcast streams to all connected clients.</p>
                    </div>
                </div>


                <div class="external-settings" style="${meta.external ? '' : 'display:none'}">
                    <div class="form-group">
                        <label>External tool label (Optional):</label>
                        <input type="text" class="inp-external-label" value="${meta.external_label || ''}" placeholder="e.g. Code Interpreter">
                    </div>
                    <div class="form-group" style="position: relative;">
                        <label>Webhook Callback (Optional):</label>
                        <div style="display: flex; gap: 5px;">
                            <input type="text" class="inp-webhook" value="${meta.webhook || ''}" placeholder="https://api.tool.com/webhook" style="flex: 1;">
                            <button class="btn-test-webhook" style="padding: 0 10px; font-size: 11px; background: #333; color: #4CAF50; border: 1px solid #4CAF50; border-radius: 4px; cursor: pointer;">Test</button>
                        </div>
                    </div>
                    <div class="form-group">
                        <label>Webhook Secret (Optional):</label>
                        <input type="password" class="inp-webhook-secret" value="${meta.webhook_secret || ''}" placeholder="Enter a secret string">
                    </div>
                    <div class="form-group">
                        <label>Signature Header (Optional):</label>
                        <input type="text" class="inp-webhook-header" value="${meta.webhook_header || 'X-BackendOSSwarm-Signature'}" placeholder="X-BackendOSSwarm-Signature">
                    </div>



                    <div class="dev-guide" style="margin-top: 15px; background: #000; padding: 12px; border-radius: 4px; border: 1px solid #444; position: relative;">
                        <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px;">
                            <label style="color: #ff9800; font-size: 10px; text-transform: uppercase; letter-spacing: 1px; margin: 0;">Developer Integration (Raw)</label>
                            <button class="btn-copy-curl" style="padding: 2px 6px; font-size: 10px; background: #333; color: #fff; border: 1px solid #555; border-radius: 3px; cursor: pointer;">Copy</button>
                        </div>
                        <pre class="curl-box" style="font-size: 10px; color: #4CAF50; overflow-x: auto; white-space: pre-wrap; margin: 0; background: transparent; padding: 0;">curl -X POST "${controllerUrl}/v1/swarm/external/enqueue" \\
  -H "Authorization: Bearer ${swarmToken || '{TOKEN}'}" \\
  -H "Content-Type: application/json" \\
  -d '{"tab_id": ${tabId}, "text": "Hello AI!"}'</pre>
                    </div>
                </div>
                
                <div class="external-placeholder" style="${meta.external ? 'display:none' : 'color: #666; font-size: 11px; font-style: italic; text-align: center; padding: 25px 5px; opacity: 0.7;'}">
                    Enable External Mode (API Only) to view integration settings.
                </div>
            </div>
        </div>
    `;

    // Event Listeners for Modal
    body.onclick = async (e) => {
        // Copy cURL logic
        const btnCopy = e.target.closest('.btn-copy-curl');
        if (btnCopy) {
            const guide = btnCopy.closest('.dev-guide');
            const curlBox = guide.querySelector('.curl-box');
            if (curlBox) {
                await navigator.clipboard.writeText(curlBox.textContent);
                showToast('cURL command copied!', 'success');
            }
        }

        // Test Webhook logic
        const btnTest = e.target.closest('.btn-test-webhook');
        if (btnTest) {
            const url = body.querySelector('.inp-webhook').value.trim();
            const secret = body.querySelector('.inp-webhook-secret').value.trim();
            const header_name = body.querySelector('.inp-webhook-header').value.trim() || 'X-BackendOSSwarm-Signature';

            if (!url) {
                showToast('Please enter a Webhook URL first', 'error');
                return;
            }

            btnTest.disabled = true;
            btnTest.textContent = '...';
            showToast('Testing webhook...', 'info');

            try {
                const { swarmToken } = await chrome.storage.local.get('swarmToken');
                const controllerUrl = await getControllerUrl();

                const res = await fetch(`${controllerUrl}/v1/swarm/test_webhook`, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'Authorization': `Bearer ${swarmToken}`
                    },
                    body: JSON.stringify({ url, secret, header_name })
                });

                const data = await res.json();
                if (data.success) {
                    showToast(`Success! Status: ${data.status_code}`, 'success');
                } else {
                    showToast(`Failed: ${data.error || data.status_code}`, 'error');
                }
            } catch (err) {
                showToast(`Test error: ${err.message}`, 'error');
            } finally {
                btnTest.disabled = false;
                btnTest.textContent = 'Test';
            }
        }
    };

    // Toggle settings visibility
    const chkExternal = body.querySelector('.inp-external');
    const extSettings = body.querySelector('.external-settings');
    const extPlaceholder = body.querySelector('.external-placeholder');

    chkExternal.onchange = () => {
        const isEnabled = chkExternal.checked;
        extSettings.style.display = isEnabled ? '' : 'none';
        extPlaceholder.style.display = isEnabled ? 'none' : '';

        // Auto-change label if checked
        if (isEnabled && !body.querySelector('.inp-label').value) {
            body.querySelector('.inp-label').value = 'External Worker';
        }
    };

    const chkStreamSync = body.querySelector('.inp-stream-sync');
    const streamAliasGroup = body.querySelector('.stream-alias-group');
    if (chkStreamSync && streamAliasGroup) {
        chkStreamSync.onchange = () => {
            streamAliasGroup.style.display = chkStreamSync.checked ? 'block' : 'none';
        };
    }

    // Internal function to render presets
    const renderPresets = async () => {
        const presets = await getPresets();
        const grid = body.querySelector('#presetGrid');
        const textarea = body.querySelector('.inp-skill');
        grid.innerHTML = '';

        Object.entries(presets).forEach(([name, content]) => {
            const chip = document.createElement('div');
            chip.className = 'preset-chip';
            chip.innerHTML = `
                <span class="chip-label">⚡ ${name}</span>
                <div class="preset-chip-actions">
                    <div class="chip-btn rename" title="Rename">✎</div>
                    <div class="chip-btn delete" title="Delete">✕</div>
                </div>
            `;

            // Apply content on clicking the label area
            chip.querySelector('.chip-label').onclick = (e) => {
                textarea.value = content;
                body.querySelectorAll('.preset-chip').forEach(c => c.classList.remove('active'));
                chip.classList.add('active');
                showToast(`Applied preset: ${name}`, 'info');
            };

            // Rename logic
            chip.querySelector('.rename').onclick = async (e) => {
                e.stopPropagation();
                const newName = await swarmDialog({
                    title: 'Rename Preset',
                    message: `Enter new name for "${name}":`,
                    type: 'prompt',
                    defaultValue: name,
                    confirmText: 'Rename'
                });
                if (!newName || newName === name) return;

                const currentPresets = await getPresets();
                const currentContent = currentPresets[name];
                delete currentPresets[name];
                currentPresets[newName] = currentContent;
                await savePresets(currentPresets);
                showToast(`Renamed to: ${newName}`, 'success');
                renderPresets();
            };

            // Delete logic
            chip.querySelector('.delete').onclick = async (e) => {
                e.stopPropagation();
                const confirmed = await swarmDialog({
                    title: 'Delete Preset',
                    message: `Are you sure you want to delete "${name}"?`,
                    type: 'confirm',
                    confirmText: 'Delete',
                    cancelText: 'Keep'
                });
                if (!confirmed) return;

                const currentPresets = await getPresets();
                delete currentPresets[name];
                await savePresets(currentPresets);
                showToast(`Deleted preset: ${name}`, 'success');
                renderPresets();
            };

            grid.appendChild(chip);
        });
    };

    renderPresets();

    // Save as preset logic (with overwrite check)
    body.querySelector('#saveAsPresetBtn').onclick = async () => {
        const content = body.querySelector('.inp-skill').value;
        if (!content) return showToast('Skill cannot be empty to save', 'error');

        const name = await swarmDialog({
            title: 'Save Preset',
            message: 'Enter a name for this preset:',
            type: 'prompt',
            placeholder: 'e.g. Research Specialist'
        });
        if (!name) return;

        const presets = await getPresets();
        if (presets[name]) {
            const overwrite = await swarmDialog({
                title: 'Overwrite Preset',
                message: `Preset "${name}" already exists. Overwrite?`,
                type: 'confirm',
                confirmText: 'Overwrite'
            });
            if (!overwrite) return;
        }

        presets[name] = content;
        await savePresets(presets);
        showToast(`Saved preset: ${name}`, 'success');
        renderPresets();
    };

    // Open modal
    backdrop.style.display = 'flex';

    // Focus first input
    setTimeout(() => body.querySelector('.inp-label')?.focus(), 100);

    // Close helper
    const close = () => { backdrop.style.display = 'none'; };

    // Click outside to close
    backdrop.onclick = (e) => { if (e.target === backdrop) close(); };

    // Buttons
    btnClose.onclick = close;
    btnCancel.onclick = close;

    // Show specialized Save button label
    btnSave.textContent = autoConnect ? 'Save & Connect' : 'Save';
    if (autoConnect) btnSave.classList.add('btn-connect');

    // Save (overwrite handler each time)
    btnSave.onclick = async () => {
        const label = body.querySelector('.inp-label').value;
        const role = body.querySelector('.inp-role').value;
        const skill = body.querySelector('.inp-skill').value;
        const external = body.querySelector('.inp-external').checked;
        const stream_external_enabled = body.querySelector('.inp-stream-sync').checked;
        const stream_external_alias = body.querySelector('.inp-stream-alias') ? body.querySelector('.inp-stream-alias').value.trim() : '';
        const external_label = body.querySelector('.inp-external-label').value;
        const webhook = body.querySelector('.inp-webhook').value;
        const webhook_secret = body.querySelector('.inp-webhook-secret').value;
        const webhook_header = body.querySelector('.inp-webhook-header').value;

        const registry2 = await getRegistry();
        const sTabIdSave = String(tabId);
        const metaToSave = {
            ...(registry2[sTabIdSave] || {}), // P4 FIX: Deep Merge to preserve fields like autoPip
            label,
            role,
            skill,
            external,
            stream_external_enabled,
            stream_external_alias,
            external_label,
            webhook,
            webhook_secret,
            webhook_header,
            updatedTs: Date.now()
        };
        registry2[sTabIdSave] = metaToSave;
        await saveRegistry(registry2);

        // Notify background to update its in-memory state (sync)
        chrome.runtime.sendMessage({
            action: "UPDATE_TAB_STATE",
            tabId: Number(tabId)
        });

        if (autoConnect) {
            if (!role) {
                showToast('Please set a Role to connect', 'error');
                return; // Don't close if role missing
            }
            chrome.runtime.sendMessage({
                action: "CONNECT_WORKER",
                role: role,
                tabId: Number(tabId)
            }, (res) => {
                if (res?.success) showToast(`Connected Tab ${tabId}`, 'success');
                else showToast(`Connection failed: ${res?.error}`, 'error');
            });
        } else {
            showToast(`Metadata saved for Tab ${tabId}`, 'success');
        }

        close();
        renderRegistry();
        // Also refresh hub page if it's active
        const activePage = document.querySelector('.page.active');
        if (activePage?.id === 'hubPage') renderHubPage();
    };

    // ESC to close (one-shot)
    const onKey = (ev) => {
        if (ev.key === 'Escape') {
            close();
            document.removeEventListener('keydown', onKey);
        }
    };
    document.addEventListener('keydown', onKey);
}

// Bulk Actions
function updateBulkButtons() {
    const count = SELECTED_TAB_IDS.size;

    document.getElementById('bulkAddBtn').disabled = count === 0;
    document.getElementById('bulkConnectBtn').disabled = count === 0;
    document.getElementById('bulkDisconnectBtn').disabled = count === 0;
}

// Event Listeners
document.getElementById('hubWorkerSearch')?.addEventListener('input', () => {
    // Debounce slightly or just render? 
    // Since renderHubPage fetches storage, it might be heavy, but local storage is fast.
    renderHubPage();
});

document.getElementById('refreshRegistryBtn')?.addEventListener('click', renderRegistry);
document.getElementById('scanTabsBtn')?.addEventListener('click', async () => {
    // Just trigger re-render, which will auto-scan
    renderRegistry();
});

document.getElementById('selectAllCheckbox')?.addEventListener('change', (e) => {
    const checked = e.target.checked;

    document.querySelectorAll('.tab-select').forEach(cb => {
        cb.checked = checked;
        const id = Number(cb.dataset.id);
        if (checked) SELECTED_TAB_IDS.add(id);
        else SELECTED_TAB_IDS.delete(id);
    });

    updateBulkButtons();
});

function syncSelectAllCheckbox() {
    const boxes = Array.from(document.querySelectorAll('.tab-select'));
    const allChecked = boxes.length > 0 && boxes.every(cb => cb.checked);
    const selectAll = document.getElementById('selectAllCheckbox');
    if (selectAll) selectAll.checked = allChecked;
}

document.getElementById('bulkAddBtn')?.addEventListener('click', async () => {
    const selected = Array.from(SELECTED_TAB_IDS);
    const registry = await getRegistry();
    let added = 0;

    for (const tabId of selected) {
        const meta = registry[tabId] || registry[String(tabId)];
        if (!meta || !meta.role) {
            // Auto-generate role if missing
            registry[tabId] = {
                label: `Worker ${tabId}`,
                role: `worker-${tabId}`,
                skill: ''
            };
            added++;
        }
    }

    if (added > 0) {
        await saveRegistry(registry);
        showToast(`Added ${added} workers to registry`, 'success');
        renderRegistry();
    } else {
        showToast('No new workers to add', 'info');
    }
});

document.getElementById('bulkConnectBtn')?.addEventListener('click', async () => {
    const selected = Array.from(SELECTED_TAB_IDS);
    const registry = await getRegistry();
    let connected = 0;

    const promises = selected.map(tabId => {
        return new Promise(resolve => {
            const role = (registry[tabId] || registry[String(tabId)])?.role;
            if (!role) return resolve();

            chrome.runtime.sendMessage({
                action: "CONNECT_WORKER",
                role,
                tabId
            }, (res) => {
                if (res?.success) connected++;
                resolve();
            });
        });
    });

    await Promise.all(promises);

    showToast(`Connected ${connected} workers`, 'success');
    renderRegistry();
});

document.getElementById('bulkDisconnectBtn')?.addEventListener('click', async () => {
    const selected = Array.from(SELECTED_TAB_IDS);
    let disconnected = 0;

    const promises = selected.map(tabId => {
        return new Promise(resolve => {
            chrome.runtime.sendMessage({
                action: "UNREGISTER",
                tabId
            }, (res) => {
                if (res?.success) disconnected++;
                resolve();
            });
        });
    });

    await Promise.all(promises);

    showToast(`Disconnected ${disconnected} workers`, 'success');
    renderRegistry();
});


// ===========================================
// MONITOR PAGE LOGIC (UX Upgrade)
// ===========================================
async function renderMonitor() {
    const vm = await loadViewModel();
    const list = document.getElementById('monitorList');
    const raw = document.getElementById('rawStateDisplay');

    raw.innerText = JSON.stringify(vm.states, null, 2);
    list.innerHTML = '';

    if (vm.rows.length === 0) {
        list.innerHTML = `
            <div class="empty-state">
                No runtime nodes. Connect a tab from Registry.
            </div>
        `;
        return;
    }

    vm.rows.forEach(row => {
        if (!row.state) return; // Skip tabs without runtime state

        const div = document.createElement('div');
        div.className = 'monitor-row';

        const badges = [];
        if (row.connected) {
            badges.push(`<span class="badge connected">CONNECTED</span>`);
        } else {
            badges.push(`<span class="badge disconnected">DISCONNECTED</span>`);
        }

        if (row.busy) {
            badges.push(`<span class="badge busy">BUSY</span>`);
        }

        div.innerHTML = `
            <div>
                <strong>${row.title}</strong>
                <span class="tab-id-small">Tab ${row.tabId}</span>
                <div>${badges.join('')}</div>
                <div class="role-text">Role: ${row.role || 'None'}</div>
            </div>
            <div class="monitor-actions">
                <button class="secondary btn-focus-monitor" data-id="${row.tabId}">Focus</button>
                ${row.connected ?
                `<button class="danger btn-disconnect-monitor" data-id="${row.tabId}">Disconnect</button>` :
                (row.metaRole ? `<button class="btn-connect-monitor" data-id="${row.tabId}">Connect</button>` : '')
            }
                ${row.configured ?
                (row.connected ?
                    `<button class="secondary danger btn-disconnect-remove-monitor" data-id="${row.tabId}">Disconnect & Remove</button>` :
                    `<button class="secondary danger btn-remove-monitor" data-id="${row.tabId}">Remove</button>`
                ) : ''
            }
            </div>
        `;

        // Focus
        div.querySelector('.btn-focus-monitor')?.addEventListener('click', () => {
            chrome.runtime.sendMessage({ action: "FOCUS_TAB", tabId: Number(row.tabId) });
        });

        // Disconnect
        div.querySelector('.btn-disconnect-monitor')?.addEventListener('click', () => {
            chrome.runtime.sendMessage({ action: "UNREGISTER", tabId: Number(row.tabId) }, (res) => {
                if (res?.success) {
                    showToast(`Disconnected Tab ${row.tabId}`, 'success');
                    setTimeout(renderMonitor, 500);
                }
            });
        });

        // Connect
        div.querySelector('.btn-connect-monitor')?.addEventListener('click', () => {
            chrome.runtime.sendMessage({
                action: "CONNECT_WORKER",
                role: row.metaRole,
                tabId: Number(row.tabId)
            }, (res) => {
                if (res?.success) {
                    showToast(`Connected Tab ${row.tabId}`, 'success');
                    setTimeout(renderMonitor, 500);
                }
            });
        });

        // Disconnect & Remove (Monitor)
        div.querySelector('.btn-disconnect-remove-monitor')?.addEventListener('click', async () => {
            const confirmed = await swarmDialog({
                title: 'Disconnect & Remove',
                message: `Disconnect and remove metadata for Tab ${row.tabId}?`,
                type: 'confirm',
                confirmText: 'Yes, Disconnect',
                cancelText: 'Cancel'
            });
            if (!confirmed) return;

            chrome.runtime.sendMessage({
                action: "UNREGISTER",
                tabId: Number(row.tabId)
            }, async (res) => {
                if (res?.success) {
                    showToast(`Disconnected Tab ${row.tabId}`, 'success');

                    const registry = await getRegistry();
                    delete registry[row.tabId];
                    delete registry[String(row.tabId)];
                    await saveRegistry(registry);
                    showToast(`Removed metadata for Tab ${row.tabId}`, 'success');

                    setTimeout(renderMonitor, 500);
                } else {
                    showToast(`Disconnect failed: ${res?.error}`, 'error');
                }
            });
        });

        // Remove (Monitor, only when not connected)
        div.querySelector('.btn-remove-monitor')?.addEventListener('click', async () => {
            const confirmed = await swarmDialog({
                title: 'Remove Metadata',
                message: `Remove metadata for Tab ${row.tabId}?`,
                type: 'confirm',
                confirmText: 'Remove',
                cancelText: 'Keep'
            });
            if (!confirmed) return;

            const registry = await getRegistry();
            delete registry[row.tabId];
            delete registry[String(row.tabId)];
            await saveRegistry(registry);
            showToast(`Removed metadata for Tab ${row.tabId}`, 'success');
            setTimeout(renderMonitor, 500);
        });

        list.appendChild(div);
    });
}

document.getElementById('refreshMonitorBtn').addEventListener('click', renderMonitor);

// Token/Controller Status Check
async function checkTokenStatus() {
    const data = await chrome.storage.local.get('swarmToken');
    const token = data.swarmToken;
    const statusEl = document.getElementById('tokenStatus');

    if (!statusEl) return;

    if (token && token.length > 20) {
        statusEl.innerHTML = '<span class="status-dot green"></span> Token: OK';
        statusEl.className = 'token-status ok';
    } else {
        statusEl.innerHTML = '<span class="status-dot red"></span> Token: Missing';
        statusEl.className = 'token-status error';
    }
}

// Auto-refresh active page every 5 seconds
// Auto-refresh active page every 5 seconds -> REMOVED to avoid race conditions with 2s poller
// setInterval(() => {
//     const activePage = document.querySelector('.page.active');
//     if (!activePage) return;
//
//     if (activePage.id === 'hubPage') renderHubPage();
//     if (activePage.id === 'registryPage') renderRegistry();
//     if (activePage.id === 'monitorPage') renderMonitor();
//
//     checkTokenStatus();
// }, 5000);


// Init (async to properly await renderRegistry)
(async function init() {
    await renderRegistry();  // Wait for async scan to complete
    checkTokenStatus();      // Then check token status
    initControllerPortUI();  // Init Port UI
    initQuickLaunch();      // Init Quick Worker Launch
})();

// ===========================================
// STORAGE CHANGE LISTENER (Instant Sync)
// ===========================================

chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== 'local') return;
    dashLog('Storage changed:', Object.keys(changes));
    const activePage = document.querySelector('.page.active');
    if (!activePage) return;

    // Auto-refresh when runtime states change
    if (changes.swarmTabStates) {
        dashLog('Runtime states changed, refreshing...');
        if (activePage.id === 'registryPage') renderRegistry();
        if (activePage.id === 'hubPage') renderHubPage();
        if (activePage.id === 'monitorPage') renderMonitor();
    }

    // Auto-refresh when registry (metadata) changes
    if (changes.swarmRegistry) {
        dashLog('Registry changed, refreshing...');
        if (activePage.id === 'registryPage') renderRegistry();
        if (activePage.id === 'hubPage') renderHubPage();
    }

    // Auto-refresh token status
    if (changes.swarmToken) {
        dashLog('Token changed, refreshing status...');
        checkTokenStatus();
    }
});

dashLog('Storage change listener installed ✅');

// ===========================================
// AUTO-POLLING (Fallback for missed events)
// ===========================================

// Poll every 2 seconds to catch changes that happened while dashboard was closed
let pollInterval = setInterval(() => {
    const activePage = document.querySelector('.page.active');
    if (!activePage) return;

    // Only poll on active pages
    if (activePage.id === 'registryPage') {
        renderRegistry();
    } else if (activePage.id === 'hubPage') {
        renderHubPage();
    } else if (activePage.id === 'monitorPage') {
        renderMonitor();
    }

    checkTokenStatus();
}, 2000);

dashLog('Auto-polling enabled (2s interval) ✅');

// Cleanup on unload
window.addEventListener('beforeunload', () => {
    if (pollInterval) clearInterval(pollInterval);
});

// ===========================================
// PIP STATE LISTENER
// ===========================================
chrome.runtime.onMessage.addListener((msg) => {
    if (msg?.type === "PIP_CHANGED") {
        dashLog('PiP state changed, refreshing UI...');
        const activePage = document.querySelector('.page.active');
        if (activePage?.id === 'registryPage') {
            renderRegistry();
        } else if (activePage?.id === 'hubPage') {
            loadViewModel().then(vm => renderHubWorkersList(vm));
        }
    }
});


// ===========================================
// CONTROLLER PORT UI
// ===========================================
async function initControllerPortUI() {
    const input = document.getElementById('portInput');
    const btn = document.getElementById('savePortBtn');

    if (!input || !btn) return;

    // Load saved port
    const { controllerPort } = await chrome.storage.local.get('controllerPort');
    input.value = controllerPort || 3210;

    // Save handler
    btn.addEventListener('click', async () => {
        const newPort = parseInt(input.value, 10);
        if (!newPort || newPort <= 0 || newPort > 65535) {
            showToast('Invalid Port Number', 'error');
            return;
        }

        await chrome.storage.local.set({ controllerPort: newPort });
        showToast(`Port saved: ${newPort}`, 'success');

        // Re-check token because URL changed
        setTimeout(checkTokenStatus, 500);
    });
}

// ===========================================
// API GATEWAY PAGE LOGIC
// ===========================================
let GATEWAY_INITIALIZED = false;

async function renderGatewayPage() {
    const regKeyInput = document.getElementById('gatewayRegKeyInput');
    const provisionBtn = document.getElementById('provisionGatewayWorkerBtn');
    const providerSelect = document.getElementById('gatewayProviderSelect');
    const credentialCard = document.getElementById('gatewayCredentialCard');
    const mdArea = document.getElementById('gatewayMarkdownArea');
    const saveKeyBtn = document.getElementById('saveRegKeyBtn');

    if (!regKeyInput || !provisionBtn) return;

    // Load saved key
    const { gatewayRegKey } = await chrome.storage.local.get('gatewayRegKey');
    if (gatewayRegKey) regKeyInput.value = gatewayRegKey;

    if (GATEWAY_INITIALIZED) return;
    GATEWAY_INITIALIZED = true;

    // Save Key handler
    saveKeyBtn.addEventListener('click', async () => {
        const key = regKeyInput.value.trim();
        if (!key) {
            showToast('Please enter a key', 'error');
            return;
        }
        await chrome.storage.local.set({ gatewayRegKey: key });
        showToast('Registration Key Saved!', 'success');
    });

    // Provision handler
    provisionBtn.addEventListener('click', async () => {
        const provider = providerSelect.value;
        const key = regKeyInput.value.trim();

        if (!key) {
            showToast('Missing Registration Key!', 'error');
            regKeyInput.focus();
            return;
        }

        provisionBtn.disabled = true;
        provisionBtn.textContent = 'Provisioning...';
        showToast(`Requesting ${provider.toUpperCase()} worker...`, 'info');

        try {
            const res = await fetch('https://access-zero-by-trust-breather-support-together--trustbee.replit.app/register-worker', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Authorization': `Bearer ${key}`
                },
                body: JSON.stringify({
                    provider: provider,
                    enable_stream_sync: true
                })
            });

            if (!res.ok) {
                if (res.status === 401 || res.status === 403) {
                    throw new Error(`Invalid Registration Key (Received ${res.status})`);
                }
                throw new Error(`Gateway Error: ${res.status}`);
            }

            const data = await res.json();
            if (data.status === "ok") {
                credentialCard.style.display = 'block';
                mdArea.value = data.message;

                // OpenClaw JSON generator
                const rawJson = {
                    [`backend-os-${provider}`]: {
                        "baseUrl": data.base_url,
                        "apiKey": data.access_token,
                        "api": "openai-completions",
                        "models": [{ "id": data.model_id, "name": `BackendOS (${provider})`, "contextWindow": 1000000 }]
                    }
                };

                document.getElementById('copyGatewayJsonBtn').setAttribute('data-raw-json', JSON.stringify(rawJson, null, 2));

                showToast('Worker Provisioned Successfully!', 'success');
                credentialCard.scrollIntoView({ behavior: 'smooth' });
            } else {
                throw new Error(data.error || "Unknown error");
            }
        } catch (err) {
            console.error("Provisioning Error:", err);
            showToast(err.message, 'error');
        } finally {
            provisionBtn.disabled = false;
            provisionBtn.textContent = 'Provision Worker';
        }
    });

    // Copy Content handlers
    document.getElementById('copyGatewayMdBtn').addEventListener('click', () => {
        navigator.clipboard.writeText(mdArea.value);
        showToast('Markdown Credentials Copied!', 'success');
    });

    document.getElementById('copyGatewayJsonBtn').addEventListener('click', (e) => {
        const json = e.target.getAttribute('data-raw-json');
        if (json) {
            navigator.clipboard.writeText(json);
            showToast('JSON Configuration Copied!', 'success');
        }
    });
}

// ===========================================
// QUICK LAUNCH WORKER LOGIC
// ===========================================
function initQuickLaunch() {
    const chatgptBtn = document.getElementById('dashLinkChatGPT');
    const geminiBtn = document.getElementById('dashLinkGemini');
    const deepseekBtn = document.getElementById('dashLinkDeepSeek');
    const agentIdInput = document.getElementById('dashQuickAgentId');
    const customPathInput = document.getElementById('dashCustomUrlPath');
    const connectBtn = document.getElementById('dashQuickConnectBtn');
    const customPathContainer = document.getElementById('dashCustomPathContainer');

    if (!chatgptBtn || !connectBtn) return;

    let selectedPlatformId = null;
    let selectedBaseUrl = '';

    const selectPlatform = (id, url) => {
        // Clear previous selection
        [chatgptBtn, geminiBtn, deepseekBtn].forEach(btn => btn.classList.remove('selected'));

        selectedPlatformId = id;
        selectedBaseUrl = url;
        document.getElementById(id).classList.add('selected');

        // Show custom path container if platform is selected
        if (customPathContainer) {
            customPathContainer.style.display = 'flex';
        }

        updateConnectButton();
    };

    const updateConnectButton = () => {
        connectBtn.disabled = !selectedPlatformId || !agentIdInput.value.trim();
    };

    chatgptBtn.onclick = () => selectPlatform('dashLinkChatGPT', 'https://chatgpt.com');
    geminiBtn.onclick = () => selectPlatform('dashLinkGemini', 'https://gemini.google.com');
    deepseekBtn.onclick = () => selectPlatform('dashLinkDeepSeek', 'https://chat.deepseek.com');

    agentIdInput.addEventListener('input', updateConnectButton);

    connectBtn.onclick = async () => {
        const role = agentIdInput.value.trim();
        const customPath = customPathInput.value.trim();

        if (!selectedBaseUrl || !role) return;

        let finalUrl = selectedBaseUrl;
        if (customPath) {
            const sanitizedPath = customPath.startsWith('/') ? customPath : '/' + customPath;
            // Handle base URL trailing slash and path leading slash
            const baseUrlClean = selectedBaseUrl.endsWith('/') ? selectedBaseUrl.slice(0, -1) : selectedBaseUrl;
            finalUrl = baseUrlClean + sanitizedPath;
        }

        showToast(`Launching ${role} on ${new URL(finalUrl).hostname}...`, 'info');

        // Logic mirrors popup.js connect button - Standardized on pendingRegistration (singular)
        await chrome.storage.local.set({
            pendingRegistration: {
                url: finalUrl,
                role: role,
                label: role || "Worker",
                skill: "",
                external: false,
                stream_external_enabled: false,
                autoPip: false // Default off for dash launch
            }
        });

        chrome.tabs.create({ url: finalUrl });
    };
}
