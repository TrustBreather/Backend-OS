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

let isAutoPipEnabled = false;

// Auto-PiP Toggle Logic
quickPipToggle?.addEventListener("click", () => {
    isAutoPipEnabled = !isAutoPipEnabled;
    quickPipToggle.classList.toggle("active", isAutoPipEnabled);
});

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
        
        registry[tabId] = {
            ...(registry[tabId] || {}),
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

function updateUIState() {
    // 1. Sync Radio -> Buttons
    const isHub = modeHubRadio.checked;

    // Toggle active class on buttons
    if (isHub) {
        btnModeHub.classList.add("active");
        btnModeWorker.classList.remove("active");

        // Hide Worker Input
        workerInputGroup.style.display = "none";

        // Update Connect Button
        connectBtn.innerText = "Connect Hub";
        connectBtn.classList.add("hub-mode");
    } else {
        btnModeWorker.classList.add("active");
        btnModeHub.classList.remove("active");

        // Show Worker Input
        workerInputGroup.style.display = "block";

        // Update Connect Button
        connectBtn.innerText = "Connect Worker";
        connectBtn.classList.remove("hub-mode");

        // Auto-focus agent ID when switching to Worker mode
        setTimeout(() => agentIdInput.focus(), 50);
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
  let selectedPlatformUrl = null;

  function selectPlatform(id, url) {
    // Deselect others
    document.querySelectorAll('.platform-icon').forEach(icon => icon.classList.remove('selected'));
    
    const icon = document.getElementById(id);
    if (selectedPlatformUrl === url) {
      // Toggle off if already selected
      selectedPlatformUrl = null;
      if (customPathContainer) customPathContainer.classList.remove('show');
    } else {
      selectedPlatformUrl = url;
      icon.classList.add('selected');
      
      // If NOT on a supported tab, enable the connect button to allow "Quick Connect"
      getActiveSupportedTabId().then(tabId => {
        if (!tabId && !modeHubRadio.checked) {
          connectBtn.disabled = false;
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
        chrome.tabs.create({ url }); // Just open new tab if already on a supported page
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
connectBtn.addEventListener("click", async () => {
    // 1. Prevent Double Click
    connectBtn.disabled = true;
    connectBtn.innerText = "Connecting...";

    // P2 FIX: Get explicit tabId
    const tabId = await getActiveSupportedTabId();
    const isHubMode = modeHubRadio.checked;
    const agId = agentIdInput.value.trim();
    const role = isHubMode ? "hub" : agId;

    if (!tabId) {
        // QUICK CONNECT FLOW: If not on supported tab, but a platform is selected
        if (selectedPlatformUrl && role) {
            statusEl.innerText = `🚀 Quick Connect (${role}): Opening tab...`;
            
            let finalUrl = selectedPlatformUrl;
            if (customUrlPathInput && customUrlPathInput.value.trim()) {
                let extraPath = customUrlPathInput.value.trim();
                // Ensure correct formatting between base URL and custom path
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
                    url: finalUrl, 
                    role: role,
                    autoPip: isAutoPipEnabled
                } 
            });

            // Create tab in background
            chrome.tabs.create({ url: finalUrl, active: false }, async (tab) => {
                // Update Registry for the new tab immediately
                const items = await chrome.storage.local.get(['swarmRegistry']);
                const registry = items.swarmRegistry || {};
                const label = agentLabelInput.value.trim();
                const skill = agentSkillInput.value.trim();
                // Hub Uniqueness: Remove older hubs
                if (isHubMode) {
                    for (const [tid, meta] of Object.entries(registry)) {
                        if (meta.role === 'hub') delete registry[tid];
                    }
                }
                
                registry[tab.id] = {
                    label: label || (isHubMode ? "Hub Controller" : (agId || `Worker ${tab.id}`)),
                    role: role,
                    skill: isHubMode ? (skill || "") : skill,
                    external: externalModeCheck.checked,
                    stream_external_enabled: streamSyncCheck.checked,
                    autoPip: isAutoPipEnabled,
                    updatedTs: Date.now()
                };
                await chrome.storage.local.set({ swarmRegistry: registry });
                
                // Notify background
                chrome.runtime.sendMessage({ action: "UPDATE_TAB_STATE", tabId: Number(tab.id) });
            });
            
            setTimeout(() => {
                statusEl.innerText = "✅ Tab created! Waiting for load...";
                connectBtn.disabled = false;
                connectBtn.innerText = isHubMode ? "Connect Hub" : "Connect Worker";
            }, 1000);
            return;
        }

        statusEl.innerText = "❌ Hãy chọn Platform hoặc mở tab AI trước!";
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

    const label = agentLabelInput.value.trim();
    const skill = agentSkillInput.value.trim();
    const externalMode = externalModeCheck.checked;
    const streamSync = streamSyncCheck.checked;

    statusEl.innerText = "Connecting...";

    // P3: Update Registry first
    const items = await chrome.storage.local.get(['swarmRegistry']);
    const registry = items.swarmRegistry || {};
    
    // Hub Uniqueness: Remove older hubs
    if (isHubMode) {
        for (const [tid, meta] of Object.entries(registry)) {
            if (meta.role === 'hub') delete registry[tid];
        }
    }

    registry[tabId] = {
        label: label || (role === 'hub' ? "Hub Controller" : (agId || `Worker ${tabId}`)),
        role: role,
        skill: isHubMode ? (skill || "") : skill,
        external: externalModeCheck.checked,
        stream_external_enabled: streamSyncCheck.checked,
        autoPip: isAutoPipEnabled,
        updatedTs: Date.now()
    };
    await chrome.storage.local.set({ swarmRegistry: registry });

    // Notify background
    chrome.runtime.sendMessage({ action: "UPDATE_TAB_STATE", tabId: Number(tabId) });

    // P2 FIX: Pass explicit tabId
    const response = await chrome.runtime.sendMessage({
        action: "REGISTER",
        role: role,
        tabId: tabId  // Explicit tabId
    });

    if (response && response.success) {
        // UI Update handled mostly by get_state check or below
        const isHub = (role === 'hub');
        statusEl.innerText = isHub ? `👑 Hub Active` : `🛠️ Worker Active`;
        statusEl.className = `status connected ${isHub ? 'hub' : 'worker'}`;

        connectBtn.style.display = "none";
        disconnectBtn.style.display = "block";

        // If Auto-PiP is requested, trigger it immediately after a tiny delay
        if (isAutoPipEnabled) {
            setTimeout(() => {
                chrome.runtime.sendMessage({ action: "TOGGLE_PIP", tabId, options: { noFocus: true } });
            }, 500);
        }

        // Disable toggles
        btnModeWorker.style.opacity = "0.5";
        btnModeHub.style.opacity = "0.5";
        btnModeWorker.style.cursor = "not-allowed";
        btnModeHub.style.cursor = "not-allowed";

        console.log(`[Popup] Registered Tab ${tabId} as ${role}. Registry already updated.`);

    } else {
        statusEl.innerText = `❌ Error: ${response ? response.error : "Unknown"}`;
        // Re-enable on error
        connectBtn.disabled = false;
        connectBtn.innerText = modeHubRadio.checked ? "Connect Hub" : "Connect Worker";
    }
});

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
        tabId: tabId  // Explicit tabId
    });

    if (response && response.success) {
        // location.reload(); // Removed to prevent "shrinking" effect. UI updates via storage listener.
    }
});

// Check status on load
(async () => {
    // P2 FIX: Get explicit tabId for status check
    const tabId = await getActiveSupportedTabId();

    if (!tabId) {
        statusEl.innerText = "❌ Tab không được hỗ trợ";
        connectBtn.disabled = true;
        document.getElementById("tabInfo").innerText = "Vui lòng mở popup này trên tab AI được hỗ trợ";
        return;
    }

    document.getElementById("tabInfo").innerText = `Tab ${tabId}`;

    // P2 FIX: Pass explicit tabId to GET_STATE
    chrome.runtime.sendMessage({
        action: "GET_STATE",
        tabId: tabId  // Explicit tabId
    }, (state) => {
        if (state && state.isRegistered) {
            const isHub = (state.role === 'hub');
            statusEl.innerText = isHub ? `👑 Hub Active` : `🛠️ Worker Active (${state.role})`;
            statusEl.className = `status connected ${isHub ? 'hub' : 'worker'}`;

            // Disable inputs if connected
            modeWorkerRadio.disabled = true;
            modeHubRadio.disabled = true;
            agentIdInput.disabled = true;

            // Visual disable for buttons
            btnModeWorker.style.opacity = "0.5";
            btnModeHub.style.opacity = "0.5";
            btnModeWorker.style.cursor = "not-allowed";
            btnModeHub.style.cursor = "not-allowed";

            connectBtn.style.display = "none";
            disconnectBtn.style.display = "block";

            // Update PiP Button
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
            statusEl.className = "status"; // Reset class
            
            // Re-enable toggles
            btnModeWorker.style.opacity = "1";
            btnModeHub.style.opacity = "1";
            btnModeWorker.style.cursor = "pointer";
            btnModeHub.style.cursor = "pointer";

            agentIdInput.disabled = false;

            connectBtn.style.display = "block";
            connectBtn.disabled = false; // Ensure re-enabled
            disconnectBtn.style.display = "none";
            pipBtn.style.display = "none"; // Hide PiP if not registered
        }
    });
})();

// Init UI
updateUIState();

// ===========================================
// STORAGE CHANGE LISTENER (Sync with Dashboard)
// ===========================================

// Auto-refresh popup UI when state changes (no hard reload)
let uiRefreshTimer = null;

chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== 'local') return;
    if (!changes.swarmTabStates) return;

    // Debounce to avoid rapid updates from heartbeat persist
    if (uiRefreshTimer) clearTimeout(uiRefreshTimer);
    uiRefreshTimer = setTimeout(async () => {
        const tabId = await getActiveSupportedTabId();
        if (!tabId) return;

        chrome.runtime.sendMessage({ action: "GET_STATE", tabId }, (state) => {
            // Update UI based on state (similar to on-load logic)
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

                // Update PiP Button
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
                connectBtn.disabled = false; // Ensure re-enabled
                disconnectBtn.style.display = "none";
                pipBtn.style.display = "none"; // Hide PiP if not registered
            }

            updateUIState();
        });
    }, 250);
});

console.log('[Popup] Storage change listener installed ✅');


