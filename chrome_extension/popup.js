// Basic UI Logic
const modeWorkerRadio = document.getElementById("modeWorker");
const modeHubRadio = document.getElementById("modeHub");
const btnModeWorker = document.getElementById("btnModeWorker");
const btnModeHub = document.getElementById("btnModeHub");

const workerInputGroup = document.getElementById("workerInputGroup");
const agentIdInput = document.getElementById("agentId");
const connectBtn = document.getElementById("connectBtn");
const disconnectBtn = document.getElementById("disconnectBtn");
const statusEl = document.getElementById("status");
const agentLabelInput = document.getElementById("agentLabel");
const agentSkillInput = document.getElementById("agentSkill");
const externalModeCheck = document.getElementById("externalModeCheck");
const streamSyncCheck = document.getElementById("streamSyncCheck");
const quickPipToggle = document.getElementById("quickPipToggle");
const openSettingsBtn = document.getElementById("openSettingsBtn");
const settingsModal = document.getElementById("settingsModal");
const closeModalBtn = document.getElementById("closeModalBtn");
const saveModalBtn = document.getElementById("saveModalBtn");
const customPathContainer = document.getElementById("customPathContainer");
const customUrlPathInput = document.getElementById("customUrlPath");
const lightningToggle = document.getElementById("lightningToggle");

let isAutoPipEnabled = false;
let isLightningModeEnabled = false;
let selectedPlatformUrl = null;

// Auto-PiP Toggle Logic
quickPipToggle?.addEventListener("click", () => {
    isAutoPipEnabled = !isAutoPipEnabled;
    quickPipToggle.classList.toggle("active", isAutoPipEnabled);
    chrome.storage.local.set({ isAutoPipEnabled });
});

// Lightning Mode Toggle Logic
lightningToggle?.addEventListener("click", () => {
    isLightningModeEnabled = !isLightningModeEnabled;
    lightningToggle.classList.toggle("active", isLightningModeEnabled);
    chrome.storage.local.set({ isLightningModeEnabled });
    // updateUIState will be called by storage listener or manually if needed
    updateUIState();
});

function generateRandomAgentId() {
    const chars = 'abcdefghijklmnopqrstuvwxyz0123456789';
    let result = 'w-';
    for (let i = 0; i < 4; i++) {
        result += chars.charAt(Math.floor(Math.random() * chars.length));
    }
    return result;
}

// Modal Toggle Logic
openSettingsBtn?.addEventListener("click", () => {
    settingsModal.classList.add("visible");
});

closeModalBtn?.addEventListener("click", () => {
    settingsModal.classList.remove("visible");
});

saveModalBtn?.addEventListener("click", async () => {
    const tabId = await getActiveSupportedTabId();
    if (tabId) {
        const items = await chrome.storage.local.get(['swarmRegistry']);
        const registry = items.swarmRegistry || {};

        // Update registry if it exists or if we want to pre-configure
        const isHub = modeHubRadio.checked;
        const agId = agentIdInput.value.trim();
        const role = isHub ? "hub" : agId;
        const label = agentLabelInput.value.trim();
        const skill = agentSkillInput.value.trim();

        registry[String(tabId)] = {
            ...(registry[String(tabId)] || {}),
            label: label || (isHub ? "Hub Controller" : (agId || `Worker ${tabId}`)),
            role: role || (isHub ? "hub" : ""),
            skill: isHub ? (skill || "") : skill,
            external: externalModeCheck.checked,
            stream_external_enabled: streamSyncCheck.checked,
            autoPip: isAutoPipEnabled,
            updatedTs: Date.now()
        };
        await chrome.storage.local.set({ swarmRegistry: registry });

        // Notify background
        chrome.runtime.sendMessage({ action: "UPDATE_TAB_STATE", tabId: Number(tabId) });
    }

    settingsModal.classList.remove("visible");
    statusEl.innerText = "✨ Metadata saved & synced";
    setTimeout(() => { if (statusEl.innerText.includes("saved")) statusEl.innerText = "Status updated"; }, 2000);
});

// Close modal on click outside content
settingsModal?.addEventListener("click", (e) => {
    if (e.target === settingsModal) settingsModal.classList.remove("visible");
});

// P2 FIX: Get active supported AI tab ID explicitly
async function getActiveSupportedTabId() {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab?.id || !tab?.url) return null;

    // Check if it's a supported AI tab
    const supportedDomains = ["chatgpt.com", "chat.openai.com", "gemini.google.com", "chat.deepseek.com"];
    const isSupported = supportedDomains.some(domain => tab.url.includes(domain));
    return isSupported ? tab.id : null;
}

function updateUIState(tabId = null) {
    // 1. Sync Radio -> Buttons
    const isHub = modeHubRadio.checked;

    // Toggle active class on buttons
    if (isHub) {
        btnModeHub.classList.add("active");
        btnModeWorker.classList.remove("active");

        // Hide Worker Input
        workerInputGroup.style.display = "none";

        // Hide Lightning Toggle in Hub Mode
        if (lightningToggle) lightningToggle.closest('div').parentElement.style.display = "none";

        // Update Connect Button
        connectBtn.innerText = "Connect Hub";
        connectBtn.classList.add("hub-mode");
        connectBtn.style.display = "block";
    } else {
        btnModeWorker.classList.add("active");
        btnModeHub.classList.remove("active");

        // Show Worker Input
        workerInputGroup.style.display = "block";

        // Show Lightning Toggle in Worker Mode
        if (lightningToggle) lightningToggle.closest('div').parentElement.style.display = "flex";

        // Update Connect Button & Lightning Exclusivity
        if (isLightningModeEnabled) {
            connectBtn.style.display = "none";
            if (customPathContainer) customPathContainer.classList.remove('show');
            document.querySelectorAll('.platform-icon').forEach(icon => icon.classList.remove('selected'));
        } else {
            connectBtn.classList.remove("hub-mode");

            // P4: Use pre-fetched tabId if available to reduce flicker
            if (!tabId && selectedPlatformUrl) {
                connectBtn.style.display = "block";
                connectBtn.innerText = "Quick Connect (New Tab)";
            } else if (tabId) {
                connectBtn.style.display = "block";
                connectBtn.innerText = "Connect Worker";
            } else {
                connectBtn.style.display = "block";
                connectBtn.innerText = "Connect Worker";
            }
        }
    }
}

// Button Click Handlers (Act as Radio Proxies)
btnModeWorker.addEventListener("click", () => {
    if (modeWorkerRadio.disabled) return; // Prevent switch if connected
    modeWorkerRadio.checked = true;
    updateUIState();
});

btnModeHub.addEventListener("click", () => {
    if (modeHubRadio.disabled) return;
    modeHubRadio.checked = true;
    updateUIState();
});

// Keep listener for programmatical changes
modeWorkerRadio.addEventListener("change", updateUIState);
modeHubRadio.addEventListener("change", updateUIState);

  // Dashboard Navigation
  document.getElementById('openDashboardBtn')?.addEventListener('click', () => {
    chrome.tabs.create({ url: chrome.runtime.getURL('dashboard.html') });
  });

  // Platform Links & Auto-Connect Selection

  function selectPlatform(id, url) {
    // If Lightning Mode is on, we don't "select", we just launch (handled in click listener)
    if (isLightningModeEnabled) return;

    // Deselect others
    document.querySelectorAll('.platform-icon').forEach(icon => icon.classList.remove('selected'));

    const icon = document.getElementById(id);
    if (selectedPlatformUrl === url) {
      // Toggle off if already selected
      selectedPlatformUrl = null;
      if (customPathContainer) customPathContainer.classList.remove('show');
      connectBtn.innerText = "Connect Worker";
    } else {
      selectedPlatformUrl = url;
      icon.classList.add('selected');

      // If NOT on a supported tab, enable the connect button to allow "Quick Connect"
      getActiveSupportedTabId().then(tabId => {
        if (!tabId && !modeHubRadio.checked) {
          connectBtn.disabled = false;
          connectBtn.style.display = "block";
          connectBtn.innerText = "Quick Connect (New Tab)";
          if (customPathContainer) {
            customPathContainer.classList.add('show');
          }
        } else {
          if (customPathContainer) customPathContainer.classList.remove('show');
        }
      });
    }
  }

  document.getElementById('linkChatGPT')?.addEventListener('click', () => {
    const url = 'https://chatgpt.com/';
    getActiveSupportedTabId().then(tabId => {
      if (tabId) {
        chrome.tabs.create({ url });
      } else if (isLightningModeEnabled) {
        performConnection(url);
      } else {
        selectPlatform('linkChatGPT', url);
      }
    });
  });

  document.getElementById('linkGemini')?.addEventListener('click', () => {
    const url = 'https://gemini.google.com/';
    getActiveSupportedTabId().then(tabId => {
      if (tabId) {
        chrome.tabs.create({ url });
      } else if (isLightningModeEnabled) {
        performConnection(url);
      } else {
        selectPlatform('linkGemini', url);
      }
    });
  });

  document.getElementById('linkDeepSeek')?.addEventListener('click', () => {
    const url = 'https://chat.deepseek.com/';
    getActiveSupportedTabId().then(tabId => {
      if (tabId) {
        chrome.tabs.create({ url });
      } else if (isLightningModeEnabled) {
        performConnection(url);
      } else {
        selectPlatform('linkDeepSeek', url);
      }
    });
  });

const pipBtn = document.getElementById("pipBtn");
pipBtn.addEventListener("click", async () => {
    const tabId = await getActiveSupportedTabId();
    if (!tabId) return;

    pipBtn.disabled = true;
    const response = await chrome.runtime.sendMessage({ action: "TOGGLE_PIP", tabId });
    pipBtn.disabled = false;

    if (response && response.ok) {
        pipBtn.innerText = response.isNowPip ? "🖼️ Un-PiP" : "🖼️ PiP";
    }
});

// Connect Logic
async function performConnection(platformUrlOverride = null) {
    // 1. Prevent Double Click
    connectBtn.disabled = true;
    const originalText = connectBtn.innerText;
    connectBtn.innerText = "Connecting...";

    const tabId = await getActiveSupportedTabId();
    const isHubMode = modeHubRadio.checked;

    // Auto-generate ID if empty and NOT in hub mode
    let agId = agentIdInput.value.trim();
    if (!agId && !isHubMode) {
        agId = generateRandomAgentId();
        agentIdInput.value = agId;
    }

    const role = isHubMode ? "hub" : agId;
    const targetUrl = platformUrlOverride || selectedPlatformUrl;
    const sTabId = String(tabId);

    // Registry metadata (Pre-load current inputs for merge)
    const { swarmRegistry = {} } = await chrome.storage.local.get('swarmRegistry');
    const existingMeta = swarmRegistry[sTabId] || {};
    const label = agentLabelInput.value.trim();
    const skill = agentSkillInput.value.trim();

    if (!tabId) {
        // QUICK CONNECT FLOW: If not on supported tab, but a platform is selected or overridden
        if (targetUrl && role) {
            statusEl.innerText = `🚀 Quick Connect (${role}): Opening tab...`;

            let finalUrl = targetUrl;
            if (customUrlPathInput && customUrlPathInput.value.trim()) {
                let extraPath = customUrlPathInput.value.trim();
                if (finalUrl.endsWith('/')) {
                    finalUrl = finalUrl.slice(0, -1);
                }
                if (!extraPath.startsWith('/')) {
                    extraPath = '/' + extraPath;
                }
                finalUrl += extraPath;
            }

            // Queue registration (Storage side)
            await chrome.storage.local.set({
                pendingRegistration: {
                    ...existingMeta,
                    url: finalUrl,
                    role: role,
                    label: label || existingMeta.label || (isHubMode ? "Hub Controller" : (agId || "Worker")),
                    skill: skill || existingMeta.skill || "",
                    external: externalModeCheck.checked,
                    stream_external_enabled: streamSyncCheck.checked,
                    autoPip: isAutoPipEnabled
                }
            });

            chrome.tabs.create({ url: finalUrl, active: false });

            // Minimal UI cleanup
            setTimeout(() => {
                connectBtn.disabled = false;
                connectBtn.innerText = originalText;
                statusEl.innerText = "🚀 Tab opening...";
            }, 1000);
            return;
        }

        statusEl.innerText = "❌ Chọn Platform hoặc mở tab AI trước!";
        connectBtn.disabled = false;
        connectBtn.innerText = isHubMode ? "Connect Hub" : "Connect Worker";
        return;
    }

    // For existing tab, ensure Worker has an ID
    if (!isHubMode && !agId) {
        statusEl.innerText = "❌ Agent ID is required!";
        connectBtn.disabled = false;
        connectBtn.innerText = "Connect Worker";
        return;
    }

    // [STABILITY WARNING] Logic b30 Revert: DO NOT skip storage save.
    // Metadata MUST be in storage BEFORE sending CONNECT_WORKER message.
    // (swarmRegistry already pre-loaded via line 297)
    const registry = swarmRegistry || {};
    registry[Number(tabId)] = {
        ...existingMeta,
        label: label || (isHubMode ? "Hub Controller" : (agId || `Worker ${tabId}`)),
        role: role,
        skill: isHubMode ? (skill || "") : skill,
        external: externalModeCheck.checked,
        stream_external_enabled: streamSyncCheck.checked,
        autoPip: isAutoPipEnabled,
        updatedTs: Date.now()
    };
    await chrome.storage.local.set({ swarmRegistry: registry });

    // Standard Connection to active tab
    const response = await chrome.runtime.sendMessage({
        action: "CONNECT_WORKER",
        tabId: Number(tabId),
        role: role
    });

    if (response && response.success) {
        statusEl.innerText = `✅ Connected as ${role}`;
        connectBtn.disabled = true;
        connectBtn.innerText = "CONNECTED";
        modeWorkerRadio.disabled = true;
        modeHubRadio.disabled = true;
        agentIdInput.disabled = true;
        disconnectBtn.disabled = false;

        // Notify common sync
        chrome.runtime.sendMessage({ action: "UPDATE_TAB_STATE", tabId: Number(tabId) });

        if (isAutoPipEnabled) {
            setTimeout(() => {
                chrome.runtime.sendMessage({ action: "TOGGLE_PIP", tabId: Number(tabId) });
            }, 500);
        }
    } else {
        statusEl.innerText = `❌ Error: ${response?.error || response?.msg || "Connection failed"}`;
        connectBtn.disabled = false;
        connectBtn.innerText = isHubMode ? "Connect Hub" : "Connect Worker";
    }
}

connectBtn.addEventListener("click", () => performConnection());

disconnectBtn.addEventListener("click", async () => {
    // P2 FIX: Get explicit tabId
    const tabId = await getActiveSupportedTabId();
    if (!tabId) {
        statusEl.innerText = "❌ Tab not found!";
        return;
    }

    // P2 FIX: Pass explicit tabId
    const response = await chrome.runtime.sendMessage({
        action: "UNREGISTER",
        tabId: tabId
    });

    if (response && response.success) {
        // UI updates via storage listener
    }
});

// Check status on load (Unified Async Pass)
(async () => {
    const tabId = await getActiveSupportedTabId();
    const sTabId = String(tabId);

    // BATCH READ: Get all config and registry data in one pass
    const data = await chrome.storage.local.get([
        'isAutoPipEnabled',
        'isLightningModeEnabled',
        'swarmRegistry',
        'swarmTabStates'
    ]);

    isAutoPipEnabled = !!data.isAutoPipEnabled;
    isLightningModeEnabled = !!data.isLightningModeEnabled;
    const swarmRegistry = data.swarmRegistry || {};
    const swarmTabStates = data.swarmTabStates || {};

    // Initial Badge/Toggle Rendering
    quickPipToggle?.classList.toggle("active", isAutoPipEnabled);
    lightningToggle?.classList.toggle("active", isLightningModeEnabled);

    if (!tabId) {
        statusEl.innerText = "❌ Tab không được hỗ trợ";
        connectBtn.disabled = true;
        document.getElementById("tabInfo").innerText = "Vui lòng mở popup này trên tab AI được hỗ trợ";
        updateUIState(null);
        return;
    }

    document.getElementById("tabInfo").innerText = `Tab ${tabId}`;

    // Initialize Modal inputs immediately to prevent overwriting with defaults
    const meta = swarmRegistry[sTabId] || {};
    if (meta) {
        agentLabelInput.value = meta.label || "";
        agentSkillInput.value = meta.skill || "";
        agentIdInput.value = meta.role || "";
        externalModeCheck.checked = !!meta.external;
        streamSyncCheck.checked = !!meta.stream_external_enabled;
        if (customPathContainer) customPathContainer.style.display = (meta.path) ? "block" : "none";
        if (meta.role === 'hub') {
            modeHubRadio.checked = true;
            modeWorkerRadio.checked = false;
        }
    }

    // Sync UI with current registration state
    chrome.runtime.sendMessage({ action: "GET_STATE", tabId }, (state) => {
        if (state && state.isRegistered) {
            const isHub = (state.role === 'hub');
            statusEl.innerText = isHub ? `👑 Hub Active` : `🛠️ Worker Active (${state.role})`;
            statusEl.className = `status connected ${isHub ? 'hub' : 'worker'}`;

            modeWorkerRadio.disabled = true;
            modeHubRadio.disabled = true;
            agentIdInput.disabled = true;
            btnModeWorker.style.opacity = "0.5";
            btnModeHub.style.opacity = "0.5";
            btnModeWorker.style.cursor = "not-allowed";
            btnModeHub.style.cursor = "not-allowed";
            connectBtn.style.display = "none";
            disconnectBtn.style.display = "block";
            pipBtn.style.display = "block";

            chrome.runtime.sendMessage({ action: "IS_PIP", tabId }, (res) => {
                pipBtn.innerText = (res && res.isPip) ? "🖼️ Un-PiP" : "🖼️ PiP";
            });
        } else {
            statusEl.innerText = "Not connected";
            statusEl.className = "status";
            btnModeWorker.style.opacity = "1";
            btnModeHub.style.opacity = "1";
            btnModeWorker.style.cursor = "pointer";
            btnModeHub.style.cursor = "pointer";
            agentIdInput.disabled = false;
            connectBtn.style.display = "block";
            connectBtn.disabled = false;
            disconnectBtn.style.display = "none";
            pipBtn.style.display = "none";
        }
        updateUIState(tabId);
    });
})();


// STORAGE CHANGE LISTENER
let uiRefreshTimer = null;
chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== 'local') return;
    if (!changes.swarmTabStates) return;

    if (uiRefreshTimer) clearTimeout(uiRefreshTimer);
    uiRefreshTimer = setTimeout(async () => {
        const tabId = await getActiveSupportedTabId();
        if (!tabId) return;

        const allStates = (changes.swarmTabStates.newValue) || {};
        const state = allStates[String(tabId)];
            if (state && state.isRegistered) {
                const isHub = (state.role === 'hub');
                statusEl.innerText = isHub ? `👑 Hub Active` : `🛠️ Worker Active (${state.role})`;
                statusEl.className = `status connected ${isHub ? 'hub' : 'worker'}`;

                modeWorkerRadio.disabled = true;
                modeHubRadio.disabled = true;
                agentIdInput.disabled = true;

                btnModeWorker.style.opacity = "0.5";
                btnModeHub.style.opacity = "0.5";
                btnModeWorker.style.cursor = "not-allowed";
                btnModeHub.style.cursor = "not-allowed";

                connectBtn.style.display = "none";
                disconnectBtn.style.display = "block";

                pipBtn.style.display = "block";
                chrome.runtime.sendMessage({ action: "IS_PIP", tabId }, (res) => {
                    if (res && res.isPip) {
                        pipBtn.innerText = "🖼️ Un-PiP";
                    } else {
                        pipBtn.innerText = "🖼️ PiP";
                    }
                });
            } else {
                statusEl.innerText = "Not connected";
                statusEl.className = "status";

                modeWorkerRadio.disabled = false;
                modeHubRadio.disabled = false;
                agentIdInput.disabled = false;

                btnModeWorker.style.opacity = "1";
                btnModeHub.style.opacity = "1";
                btnModeWorker.style.cursor = "pointer";
                btnModeHub.style.cursor = "pointer";

                connectBtn.style.display = "block";
                connectBtn.disabled = false;
                disconnectBtn.style.display = "none";
                pipBtn.style.display = "none";
        }
        updateUIState(tabId);
    }, 250);
});


