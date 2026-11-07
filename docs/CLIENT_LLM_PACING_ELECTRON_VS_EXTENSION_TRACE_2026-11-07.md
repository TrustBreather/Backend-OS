# Trace & Audit: Client → LLM Pacing in Electron Lane vs Chrome Extension

**Date:** 2026-11-07  
**Scope:** `external_electron` vs `Chrome_Extension` & `backend-os-kernel-integrated`  
**Topic:** Client → LLM Turn Pacing, Burst Allowance, and Completion Gap Behavior  

---

## 1. Executive Summary & Problem Statement

### 1.1. Context & User Observation
The user observed:
> *"trace logic tại electron lane, có đang runtime giống backend+extension không, tại sao tôi thấy hiện tượng trên electron mỗi vòng turn đều áp dụng không như extension (tức cảm giác cứ mặc định là pacing time, mà chưa chạm gap, tức turn nào cũng đợi pacing)?"*

Quoted specification from UI:
```text
1. Client → LLM pacing
A rolling 9-turn window limits new client prompts before workers claim them from BackendOS, including Hub and worker tabs. Provider-specific retry/Continue actions for the current turn are not delayed by this control.

Immediate turns inside the 9-turn window: 3 turns
Gap after completed turn: 8 sec

After each completed provider turn, the next prompt waits 8 seconds before injection. The first 3 turns are immediate when no completed-turn cooldown is active; the rolling 9-turn window still refills gradually.
```

### 1.2. Core Verdict (Evidence-Backed)
1. **The pacing algorithms are structurally similar on paper, but run differently at runtime due to 2 architectural bugs in Electron:**
   - **Bug 1 (Critical Leak): Tool continuations burn the 3-turn burst in Electron.**  
     In Extension (`background.js:1784-1789`), `taskBypassesFreshPacing` prevents `consumeClientTurnPacing()` from running on tool continuations (`client_pacing_mode: "continuation"`).  
     In Electron (`provider-worker.js:269-271`), any task claimed while pacing is open runs `consumeTurnDispatch()`. A single multi-tool turn (e.g. `read_files` followed by `run_commands`) consumes all 3 burst tokens before the user can even type their second prompt!
   - **Bug 2 (State Immortality): `turnStarts` never expires by time.**  
     In Extension (Manifest V3), the background service worker terminates after 30s of inactivity, wiping in-memory `turnPacing` and restoring 3 fresh burst turns on the next user action.  
     In Electron (persistent Node.js process), `turnPacing.turnStarts` never resets. Once 3 turns have ever occurred in the lifetime of the Electron process, `dispatchedTurns < burstTurns` (`state.turnStarts.length < 3`) is **permanently FALSE**.  
     From that point onward, **every single turn is forced to wait the 8-second completion cooldown**, even if the user has been idle for hours and `tokens` has completely refilled to 3.

---

## 2. Architectural Comparison Matrix

| Component / Invariant | Chrome Extension Baseline (`Chrome_Extension`) | Electron Lane (`external_electron`) | Divergence Impact |
|---|---|---|---|
| **Process Model** | Ephemeral Service Worker (Manifest V3). Idle timeout (30s) automatically purges in-memory state. | Long-running Node.js process. Never terminates unless user explicitly closes window. | Extension gets natural fresh burst resets after idle periods. Electron accumulates lifetime state. |
| **Tool Continuation Guard** | **Protected**:  <br>`const taskBypassesFreshPacing = mode === "continuation" \|\| mode === "feedback";`<br>`if (pacingPreview && !claimedPacingBypass && !taskBypassesFreshPacing) consumeClientTurnPacing(...)` | **Vulnerable**:  <br>`if (!claimedPacingBypass) { consumeTurnDispatch(...) }`<br>(Does NOT check `task.client_pacing_mode`). | **Burst Eviction**: Tool results arriving when burst is open are counted as fresh turns, burning burst tokens and incrementing `turnStarts`. |
| **Completion Cooldown Exemption** | `if (dispatchedTurns < burstTurns) return 0;` where `dispatchedTurns = state.turnPacing.turnStarts.length`. | `if (dispatchedTurns < burstTurns) return 0;` where `dispatchedTurns = state.turnStarts.length`. | Functionally identical code, but because of Bug 1 & Bug 2, `dispatchedTurns >= 3` is reached almost immediately and never drops below 3. |
| **Time-based Window Eviction** | `raw.turnStarts.filter(v => v <= now).slice(-windowTurns)`. | `raw.turnStarts.filter(v => v <= now).slice(-normPolicy.windowTurns)`. | Neither implementation expires timestamps based on elapsed window time (`windowTurns * spacingMs`). |
| **Refill vs Exemption Disconnect** | `tokens` refills up to `burstTurns` (3) via `elapsed / spacingMs`, but `turnStarts` remains full. | Identical. | Tokens refill to 3, but `getCompletionWaitMs` blocks on `completedAt + spacingMs - now` because `dispatchedTurns >= 3` never resets! |

---

## 3. Mathematical Trace: Why Every Turn Waits 8s in Electron

### 3.1. Chronological Turn Trace (Default Policy: Burst=3, Gap=8s, Window=9)

#### T0: Electron Starts Up
- `state = { tokens: 3, turnStarts: [], lastCompletedTs: 0 }`

#### Turn 1 (User Prompt 1):
- `dispatchedTurns = 0 < 3` $\rightarrow$ `completionWaitMs = 0`.
- `tokens = 3 >= 1` $\rightarrow$ `pacingPreview.allowed = true`.
- Task 1 is claimed via `/pending`.
- `consumeTurnDispatch()` runs:
  - `tokens = 2`
  - `turnStarts = [T1]` (length = 1)
- Prompt 1 injected into DeepSeek.
- DeepSeek emits thinking + tool call `⟶tool run_commands...⟵`.
- Turn 1 finishes:
  - `recordTurnCompletion()` runs: `lastCompletedTs = T1_done`.

#### Turn 1 Continuation (Tool Result Delivery):
- BackendOS executes command in ~500ms.
- BackendOS enqueues continuation: `client_pacing_mode: "continuation"`.
- Electron `pollTask()` runs at `T1_done + 500ms`:
  - `dispatchedTurns = 1 < 3` $\rightarrow$ `completionWaitMs = 0`!
  - `pacingBlocked = false`!
  - Electron calls `this.backend.pending()` (NOT `pendingPacingBypass`).
  - Task is returned with `client_pacing_mode: "continuation"`.
  - `claimedPacingBypass` is **`false`**.
  - **BUG 1 TRIGGERS:**
    ```javascript
    if (!claimedPacingBypass) {
      consumeTurnDispatch(this.turnPacing, policy, now); // <-- ERRONEOUS DISPATCH
    }
    ```
  - `tokens = 2 - 1 = 1`.
  - `turnStarts = [T1, T1_cont1]` (length = 2).
- DeepSeek emits second tool call: `⟶tool read_files...⟵`.

#### Turn 1 Continuation 2 (Second Tool Result):
- BackendOS executes `read_files` in ~200ms.
- Electron `pollTask()` runs:
  - `dispatchedTurns = 2 < 3` $\rightarrow$ `completionWaitMs = 0`.
  - `pacingBlocked = false`.
  - **BUG 1 TRIGGERS AGAIN:**
    - `claimedPacingBypass = false`.
    - `consumeTurnDispatch()` runs:
      - `tokens = 1 - 1 = 0`.
      - `turnStarts = [T1, T1_cont1, T1_cont2]` (length = 3).
- DeepSeek completes text answer.
- `recordTurnCompletion()` skips updating `lastCompletedTs` because `activeTaskPacingMode === "continuation"`.

### 3.2. The Trap: State at the End of Prompt 1
After **only one user prompt** that invoked two internal tools:
$$\text{state.tokens} = 0$$
$$\text{state.turnStarts.length} = 3$$
$$\text{state.lastCompletedTs} = T1\_done$$

All 3 burst turns have been consumed by BackendOS internal tool continuations!

### 3.3. Prompt 2 (User enters second prompt 2s after Prompt 1 ends):
- `dispatchedTurns = 3 < 3` is **FALSE**.
- `getCompletionWaitMs()`:
  $$\text{waitMs} = (T1\_done + 8000) - (T1\_done + 2000) = 6000\text{ ms}$$
- In addition, `tokens` has only refilled by $\frac{2000}{8000} = 0.25$ tokens ($< 1$).
- `pacingBlocked = true`.
- User prompt is mode `"paced"`, so `pendingPacingBypass` rejects it.
- **Result:** Electron blocks the user prompt and forces a 6-second wait!

### 3.4. Prompt 3, 4, 5... (Even after waiting 1 hour):
- Suppose the user walks away for 1 hour.
- `tokens` refills back to 3 (capped at `burstTurns`).
- What is `state.turnStarts`?
  In `normalizePacingState()` ([pacing.js:110](file:///C:/Users/NCO/OneDrive/Desktop/tools/BackendOS_Contract_Parts/external_electron/src/pacing.js#L110)):
  ```javascript
  const turnStarts = Array.isArray(raw.turnStarts)
    ? raw.turnStarts.filter((v) => Number.isFinite(v) && v <= now).slice(-normPolicy.windowTurns)
    : [];
  ```
  Because the previous timestamps are finite numbers and $\le now$, **none of them are removed!**
  `turnStarts.length` remains 3 (or grows up to 9).
- When User Prompt 3 is submitted:
  - It runs because `now - lastCompletedTs > 8000ms`.
  - Prompt 3 finishes $\rightarrow$ `lastCompletedTs = now`.
- When Prompt 4 is submitted 2s later:
  - `dispatchedTurns = turnStarts.length \ge 3`.
  - The burst condition `dispatchedTurns < burstTurns` is **FALSE**.
  - `getCompletionWaitMs()` sees `completedAt + 8000 - now = 6000ms`.
  - **Prompt 4 is forced to wait 8 seconds.**

The user never receives an immediate burst of 3 turns again for the entire duration of the Electron session.

---

## 4. Contract Definition & Intended Architecture

### 4.1. Contract Text Deconstruction
```text
1. Client → LLM pacing
A rolling 9-turn window limits new client prompts before workers claim them from BackendOS, including Hub and worker tabs. Provider-specific retry/Continue actions for the current turn are not delayed by this control.

Immediate turns inside the 9-turn window: 3 turns
Gap after completed turn: 8 sec

After each completed provider turn, the next prompt waits 8 seconds before injection. The first 3 turns are immediate when no completed-turn cooldown is active; the rolling 9-turn window still refills gradually.
```

### 4.2. Invariants Required by Contract
1. **INVARIANT 1 (Bypass Task Neutrality):**
   Same-turn continuations (`client_pacing_mode: "continuation"`) and grammar feedback (`"feedback"`) belong to the *current logical turn*. They must **NEVER** decrement tokens or increment `turnStarts`.
2. **INVARIANT 2 (Rolling Window Time Decay):**
   A rolling 9-turn window with an 8-second spacing has a natural rolling window duration:
   $$W_{duration} = \text{windowTurns} \times \text{spacingMs} = 9 \times 8000\text{ms} = 72\text{ seconds}$$
   Timestamps in `turnStarts` older than $W_{duration}$ (or older than idle reset) must be purged so that `turnStarts.length` reflects *recent activity*, not lifetime process history.
3. **INVARIANT 3 (Idle Reset / Cooldown Inactivity):**
   The contract states: *"The first 3 turns are immediate when no completed-turn cooldown is active"*.
   If the worker has been idle for $\ge \text{spacingMs}$ (8s) and the token bucket has refilled to $\ge 1$, the user is entitled to immediate turns up to available tokens.

---

## 5. Architectural Remediation Plan (Draft)

### Fix 1: Guard `consumeTurnDispatch` against Continuation / Feedback tasks
In `external_electron/src/provider-worker.js:269-272`:
```javascript
// BEFORE:
if (!claimedPacingBypass) {
  consumeTurnDispatch(this.turnPacing, policy, now);
}
setActiveTaskPacingMode(this.turnPacing, response);

// AFTER:
const taskMode = normalizeClientPacingMode(response.client_pacing_mode);
const isBypassMode = taskMode === CLIENT_PACING_MODE_CONTINUATION || taskMode === CLIENT_PACING_MODE_FEEDBACK;

if (!claimedPacingBypass && !isBypassMode) {
  consumeTurnDispatch(this.turnPacing, policy, now);
}
setActiveTaskPacingMode(this.turnPacing, response);
```

### Fix 2: Window Time Decay & Cooldown Inactivity in `pacing.js`
In `external_electron/src/pacing.js`:
1. In `normalizePacingState(state, policy, now)`:
   Purge `turnStarts` older than the rolling window duration:
   ```javascript
   const windowDurationMs = (normPolicy.windowTurns || 9) * (normPolicy.spacingMs || 8000);
   const turnStarts = Array.isArray(raw.turnStarts)
     ? raw.turnStarts
         .filter((v) => Number.isFinite(v) && v <= now && (now - v) < windowDurationMs)
         .slice(-normPolicy.windowTurns)
     : [];
   ```
2. In `getCompletionWaitMs(state, policy, now)`:
   ```javascript
   const completedAt = Number(state?.lastCompletedTs);
   const spacingMs = Number(normPolicy.spacingMs || 0);
   // When worker was idle longer than spacingMs, completed-turn cooldown is inactive
   if (!Number.isFinite(completedAt) || completedAt <= 0 || spacingMs <= 0) return 0;
   if (now - completedAt >= spacingMs) return 0;
   
   const burstTurns = Math.max(1, Number(normPolicy.burstTurns || 1));
   const dispatchedTurns = Array.isArray(state?.turnStarts) ? state.turnStarts.length : 0;
   if (dispatchedTurns < burstTurns) return 0;
   
   return Math.max(0, (completedAt + spacingMs) - now);
   ```

---

## 6. Summary for User Decision
- **Is Electron runtime identical to Extension?**  
  No. Electron had a contract parity regression where tool continuation tasks were not filtered before dispatch consumption, and `turnStarts` lived forever in memory without window expiration.
- **Why did every turn wait pacing?**  
  Because internal tool calls immediately wiped out the 3 burst turns, and `dispatchedTurns < 3` stayed permanently false after the first 3 turns in the process life.
- **No source files or git commits modified in this step.** Documentation established per project standards.
