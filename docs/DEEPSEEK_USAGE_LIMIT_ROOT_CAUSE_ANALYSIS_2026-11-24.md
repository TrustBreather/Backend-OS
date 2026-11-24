# Root Cause Analysis: DeepSeek "Server is busy. Usage limit reached" Restriction

**Date:** 2026-11-24 (ICT)  
**Target Provider:** DeepSeek Web (`https://chat.deepseek.com/`)  
**Investigation Vector:** Live Electron CDP Session (Port `65355`, Target ID `19ACB02BEBB624E9C80956F8CDB45E3E`)  
**Status:** **SERVER-SIDE ENFORCEMENT VERIFIED (EVIDENCE-BACKED)**

---

## 1. Executive Summary

During continuous interaction with DeepSeek via Electron / BackendOS, the user encountered the notification:
> **"Server is busy. Usage limit reached. Your limit will reset on Nov 25, 2026 at 00:00."**

This investigation was conducted via live Chrome DevTools Protocol (CDP) debugging against the active Electron runtime (`start_backend.bat`). The objective was to determine whether this restriction originates from:
1. **A client-side counter/gate** (e.g., hidden in JavaScript source, local storage, or session state) that could be patched or spoofed via CDP network interception.
2. **A server-side restriction** enforced directly by DeepSeek's backend API and GPU inference cluster.

### Verdict
The restriction is **100% SERVER-SIDE ENFORCEMENT** on DeepSeek's backend.
- The frontend client contains **zero** hardcoded client-side message counters or submission gates. The input box and send button remain completely operable on the client.
- When any message is submitted, the backend endpoint `POST https://chat.deepseek.com/api/v0/chat/completion` immediately rejects the request with `biz_code: 29` (`USAGE_QUOTA_EXCEEDED`) and `biz_msg: "user restricted"`.
- The banner message and warning badges are purely reactive UI elements rendered upon receiving the server's rejection payload.
- No client-side patch or CDP request manipulation can force DeepSeek's remote servers to perform LLM inference for an account flagged with `biz_code: 29`.

---

## 2. Technical Evidence & Network Trace

### 2.1 Live Network Capture of Completion Rejection

When attempting to send a prompt (`"hello deepseek"`) through the live UI, the client sent a standard completion request with a valid Proof-of-Work (`POW`) challenge answer:

**Request:**
- **Endpoint:** `POST https://chat.deepseek.com/api/v0/chat/completion`
- **Headers:**
  - `Authorization: Bearer <userToken>`
  - `Content-Type: application/json`
  - `x-ds-pow-response: <valid_pow_token>`
- **Payload:**
  ```json
  {
    "chat_session_id": "48d4b1f7-6601-4628-9af4-07a46dfd12b3",
    "parent_message_id": null,
    "prompt": "hello deepseek",
    "ref_file_ids": [],
    "thinking_enabled": true,
    "search_enabled": true
  }
  ```

**Actual Server Response (Captured via CDP `Network.getResponseBody`):**
- **HTTP Status:** `200 OK`
- **Content-Type:** `application/json` (Normal generation uses `text/event-stream` SSE)
- **Response Body:**
  ```json
  {
    "code": 0,
    "msg": "",
    "data": {
      "biz_code": 29,
      "biz_msg": "user restricted",
      "biz_data": {
        "generated_at": 1795489437.937,
        "mute": null,
        "quotas": [
          {
            "model_type": null,
            "is_exhausted": true,
            "reset_at": 1795539600.0,
            "msg": "Server is busy. Usage limit reached. Your limit will reset on Nov 25, 2026 at 00:00.",
            "alert": {
              "content": {
                "title": "Server is busy. Usage limit reached.",
                "description": "Your usage limit will reset on Nov 25, 2026 at 00:00.",
                "button_group": {
                  "button_layout": "horizontal",
                  "buttons": [
                    {
                      "text": "Got it",
                      "style": "brand"
                    }
                  ]
                }
              },
              "show_key": "chat-quota:all:1795539600000"
            }
          }
        ]
      }
    }
  }
  ```

### 2.2 Deep Dive: Payload Breakdown
1. **`biz_code: 29`:**
   Mapped in DeepSeek's frontend bundle (`main.07dbace284.js`) to:
   ```javascript
   COMPLETION_ERROR_CODE.USAGE_QUOTA_EXCEEDED = 29
   ```
2. **`biz_msg: "user restricted"`:**
   Indicates DeepSeek's backend rate limiter / quota governor has flagged this user's account identifier (`e5395ad9-ee62-4111-bd1d-897689103c8d`).
3. **`model_type: null`:**
   In DeepSeek's client parser (Module `58259`):
   ```javascript
   o = (e, t) => null === e.modelType || e.modelType === t
   ```
   A `null` `model_type` denotes a **global account-wide limit**, covering both standard Chat (V3) and DeepThink (R1).
4. **`reset_at: 1795539600.0`:**
   - Unix epoch timestamp: `1795539600` seconds.
   - ISO conversion: `2026-11-24T17:00:00.000Z` (UTC).
   - Local ICT conversion (GMT+7): **`2026-11-25 00:00:00 ICT`** (Midnight tonight).

---

## 3. Frontend Architecture & Decompiled Code Analysis

Reverse-engineering the loaded JavaScript bundle (`https://fe-static.deepseek.com/chat/static/main.07dbace284.js`) revealed the exact client-side lifecycle:

### 3.1 Quota Ingestion & Storage (`Module 58259` & `Module 63021`)
When `/api/v0/chat/completion` or `/api/v0/chat/status` returns `biz_code: 29`, the helper function `ts` intercepts the response:
```javascript
let ts = function(e, t) {
    if (e !== e7.S.COMPLETION_ERROR_CODE.MUTED && e !== e7.S.COMPLETION_ERROR_CODE.USAGE_QUOTA_EXCEEDED) return !1;
    let r = (0, eH.dR)(t); // Parses biz_data
    return r ? (tr(r, n), !0) : e === e7.S.COMPLETION_ERROR_CODE.USAGE_QUOTA_EXCEEDED || (0, eH.Qm)(t)
};
```
The parsed quota is dispatched to the global Zustand store `deepChat.useChatStore`:
```javascript
applyNormalizedChatStatus(n) {
    let r = t();
    if (!(0, h.g6)(r.chatStatusGeneratedAt, n.generatedAt)) return !1;
    let s = (0, o.A)(r.quotas, n.quotas) ? r.quotas : n.quotas;
    return e(e => {
        e.chatStatusGeneratedAt = n.generatedAt,
        e.isMuted = n.isMuted,
        e.muteUntil = n.muteUntil,
        e.chatStatusMsg = n.msg,
        e.quotas = s
    }), !0
}
```

### 3.2 Banner Rendering (`vP` and `vF`)
The banner is rendered purely reactively based on the store's `quotas` array:
```javascript
let vP = () => {
    let n = (0, eW.bk)(),
    r = (0, es.L)(e => e.quotas),
    s = (0, es.L)(e => e.isMuted),
    a = (0, eH.wR)(r, n),
    i = s ? null : (0, eH.TA)(r, n, e => null !== e.msg)?.msg;
    return { ...a, isExhausted: !s && a.isExhausted, bannerMessage: i, bannerVisible: null !== i }
};

let vF = () => {
    let { bannerMessage: e } = vP();
    return null === e ? null : (0, V.jsx)(vO.l, {
        className: "ds-banner ds-banner--info",
        children: e // "Server is busy. Usage limit reached. Your limit will reset on Nov 25, 2026 at 00:00."
    });
};
```

### 3.3 Verification of Client Send Logic
We verified whether the client-side send button or textarea is disabled by the quota banner:
```javascript
couldSubmit: !m && !!b && (!v || (_ ? !l : y))
```
- `couldSubmit` evaluates strictly based on whether text is present in the input box (`b = !textEmpty`) and whether file uploads are in flight.
- **Empirical Proof via CDP:** When text (`"test message"`) was injected into the textarea, the send button immediately transitioned from `ds-button--disabled` to fully active (`buttonDisabled: null`).
- Clicking the send button dispatched the request directly to the server. The client did **not** block the request; the server returned `biz_code: 29`.

---

## 4. Assessment of Mitigation & Patching Options

| Vector | Feasibility | Technical Outcome / Impact |
| :--- | :---: | :--- |
| **Client-Side Counter Patch** | **Not Applicable** | There is no client counter. Bypassing client-side checks changes nothing because the client already sends the request. |
| **CDP DOM Banner Removal** | **Cosmetic Only** | We can inject CSS (`.ds-banner { display: none !important; }`) to remove the banner, but DeepSeek will still fail to answer prompts because the backend rejects the completion. |
| **CDP Request Mocking / Spoofing** | **Ineffective** | The LLM response must be computed on DeepSeek's GPUs. Spoofing or omitting client headers does not bypass server-side account token authentication. |
| **Account Switching / Rotation** | **Effective** | Logging in with another account (or swapping `userToken` / session cookies) immediately restores full functionality, as quota limits are strictly account-bound. |
| **Provider Lane Switching** | **Immediate Solution** | Switching BackendOS active provider to **Google Gemini** or **ChatGPT** continues all automated tasks with zero downtime. |
| **Natural Reset** | **Guaranteed** | The restriction automatically expires at **2026-11-25 00:00:00 ICT** (`1795539600.0`), after which DeepSeek will resume normal operation. |

---

## 5. Summary & Recommendations

1. **Root Cause Confirmed:** DeepSeek's backend cluster enforces a rolling daily/hourly quota per user account. When high load or tier thresholds are hit, the backend returns HTTP 200 with `biz_code: 29 ("user restricted")` and `model_type: null`.
2. **No Local Code Defect:** Neither the Electron runtime (`external_electron`) nor BackendOS is causing or contributing to this error; it is an upstream API limitation of the free/standard web tier on `chat.deepseek.com`.
3. **Actionable Recommendations:**
   - **For immediate continuation:** Use BackendOS's multi-provider capability to switch to the **Gemini** lane (`gemini-file-upload`) or **ChatGPT** lane.
   - **For DeepSeek:** Wait until reset at **midnight tonight (Nov 25, 2026 at 00:00 ICT)** or switch to a secondary DeepSeek user account.
