# Swarm Extension Architecture & Logical Analysis
> **Created:** 2026-02-05
> **Purpose:** To document the core logic, backend interactions, and manual workflow mechanics. **READ THIS BEFORE MODIFYING CORE LOGIC.**

---

## 1. Backend Log Analysis (Double Registration)

When the server starts, you may see logs like this:

```
backendos.swarm - INFO - SWARM: HUB registered at Tab 1048739299
backendos.swarm - INFO - SWARM: Worker 'hub' registered at Tab 1048739299
```

### ✅ Interpretation:
This is **Healthy and Expected behavior**. it confirms the "Dual Identity" of the Hub.

1.  **Identity 1: The Brain (HUB)**
    *   The system detects `role="hub"`.
    *   It promotes this connection to be the **Primary Task Dispatcher**.
    *   **Effect:** Pending tasks ("Task Queue") are routed specifically to this connection.

2.  **Identity 2: The Client (Worker)**
    *   The Hub is *technically* also a Worker (a connected client that sends heartbeats and executes commands).
    *   It is registered in the general `workers` map in the backend.
    *   **Effect:** It appears in the Monitor, responds to `ping`, and maintains a persistent SSE connection like any other node.

**Invariant:** Do not try to "fix" this by removing one. Both identities are required for full operation.

---

## 2. Core Architecture: "One-Shot" Manual Workflow

The extension now supports a hybrid mode: **Autonomous Background Loop** + **Manual User Control**.

### 2.1 The "Targeted Register" Mechanism
*   **Old Logic:** A popup could only register its *current* tab (`sender.tab.id`).
*   **New Logic:** The Dashboard is a manager. It effectively says "I am Tab X, but I want to register Tab Y".
    *   **Implementation:** `background.js` listens for `request.tabId`.
    *   **Priority:** `request.tabId` (Target) > `sender.tab.id` (Self).
    *   **Drift Warning:** Never remove the `request.tabId || sender.tab.id` check in `registerWorker`. Doing so breaks the Dashboard.

### 2.2 The "Draft Mode" Injection
*   **Requirement:** Hub setup must match user intent exactly but *wait* for confirmation.
*   **Implementation:** `content.js` exposes `INJECT_DRAFT`.
    *   Calls `injectPrompt(text, autoSend=false)`.
    *   Uses `document.execCommand('insertText')` to populate the input.
    *   **Crucially:** Skips the `click()` on the Send button.
*   **Drift Warning:** `INJECT_PROMPT` (used by backend) must **ALWAYS** default to `autoSend=true`. Do not change the default signature of `injectPrompt`.

### 2.3 Registry & State
*   **Metadata (`swarmRegistry`):** Stored in `chrome.storage.local`. This is user-defined config (Label, Skill, assigned Role). It persists until deleted.
*   **Runtime (`swarmTabStates`):** Stored in `chrome.storage.local`. Updated real-time by `background.js` (heartbeats).
*   **Sync:** The Dashboard merges these two sources to show "Online/Offline" status.

---

## 3. Critical Fallbacks (Reliability Layer)

To ensure the "User Experience" is never blocked by "Technical Glitches", two critical fallbacks exist:

### 3.1 Dashboard Injection Fallback
If `chrome.tabs.sendMessage(hubId)` fails (e.g., Hub tab was reloaded and lost its content script), `dashboard.js` performs a **Self-Healing** action:
1.  Catches the error.
2.  Calls `chrome.scripting.executeScript` to re-inject `content.js` into the Hub tab.
3.  Retries the message.

### 3.2 Focus Tab Window Resolution
*   `sender.tab.windowId` is unreliable for Extension Pages (Dashboard).
*   **Fix:** `background.js` uses `chrome.tabs.get(targetId)` to find the *actual* window of the target tab before calling `windows.update(focused:true)`.

---

## 4. DOM Harvest Strategy (Robustness)

*   **Cache:** Elements (`textarea`, `sendBtn`) are cached infinitely (`_domCache`) as long as they are valid in the DOM.
*   **Stream vs DOM:** The request to `HARVEST` checks `streamHarvested` flag. If the Monitor (Network Stream) already captured the data, the DOM scrape is skipped to prevent duplicate logs.

---


---

## 5. Legacy Critical Logic (Do Not Break)

This section documents the "Old Magic" that makes the autonomous loop work. These mechanisms are subtle but vital.

### 5.1 The Telemetry Loop (`background.js`)
*   **Recursive Polling:** `startPolling` uses `setInterval` (2000ms). It does NOT just fetch tasks; it acts as a heartbeat.
*   **The "Busy" Lock:**
    *   Workers are locked (`busy=true`) when they receive a task.
    *   **Hub Exception:** The Hub is **NEVER** locked (`if (isHub) skip_lock`). This allows the Hub to receive multiple injections (pending queue processing) without waiting for a harvest cycle. **Deleting this check stalls the Hub.**
*   **Task ID Forwarding:**
    *   When injecting: `INJECT_PROMPT` carries `task_id` -> Content Script stores it.
    *   When harvesting: `HARVEST` carries `task_id` back -> Backend confirms task completion.
    *   **Drift Warning:** If `task_id` is lost in transit, the backend will re-send the same task forever.

### 5.2 Stream Harvesting Bridge (`chatgpt_monitor.js` <-> `content.js`)
*   **Why it exists:** DOM scraping is slow. Validating "Done" via DOM is hard.
*   **Mechanism:**
    1.  `chatgpt_monitor.js` hooks `window.fetch`.
    2.  It parses SSE chunks (Server-Sent Events) in real-time.
    3.  When it sees `[DONE]` or stream end, it fires `postMessage({type: "SWARM_MONITOR_DONE", text: ...})`.
    4.  `content.js` listens for this message and triggers `HARVEST` immediately.
*   **Duplicate Guard (`streamHarvested`):**
    *   `content.js` has a flag `streamHarvested`.
    *   If Stream finishes first -> Sets flag -> DOM harvest skipped.
    *   If DOM finishes first (e.g. stream hook failed) -> Standard harvest runs.
    *   **Drift Warning:** Removing this guard causes double harvest (one from stream, one from DOM), confusing the backend.

### 5.3 Network Survival Strategies
*   **Offscreen Document:** `ensureOffscreenDocument` creates an invisible page that plays audio.
*   **Purpose:** Triggers Chrome's "Audio Playback" exception to prevent the Service Worker (`background.js`) from going idle/sleeping.
*   **Drift Warning:** Removing this will cause the extension to stop polling after ~30 seconds of inactivity.
