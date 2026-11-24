# Root Cause Analysis: Qwen "You've reached today's chat limit. Upgrade your membership to unlock more chats" Restriction

**Date:** 2026-11-25 (ICT)  
**Target Provider:** Qwen Web (`https://chat.qwen.ai/`)  
**Investigation Vector:** Live Electron CDP Session (Port `65355`, Target ID `2C6833A4768CE6738933984466F2B51C`) via `start_backend.bat`  
**Status:** **SERVER-SIDE ENFORCEMENT VERIFIED (EVIDENCE-BACKED)**

---

## 1. Executive Summary

During interaction with Qwen (`Qwen3.8-Max` and `Qwen3.7-Plus`) in Electron Provider Studio, the user encountered the limit banner:
> **"You've reached today's chat limit. Upgrade your membership to unlock more chats."**  
> `[ Upgrade ]`

This investigation was conducted via live Chrome DevTools Protocol (CDP) debugging against the active Electron runtime (`start_backend.bat` on ports `3210`, `3220`, and CDP port `65355`). The primary question:
1. **Is this check enforced on the client side** (e.g., in JavaScript source, local storage, cookie flag, or client-side UI gate) that could be patched or bypassed?
2. **Or is it a server-side restriction** enforced directly by Alibaba Cloud / Qwen backend APIs?

### Verdict
The restriction is **100% SERVER-SIDE ENFORCEMENT** on Qwen's backend infrastructure.
- The frontend client contains **zero** client-side submission gates or message counters. The composer textarea and Send button remain fully operable on the client (`textareaDisabled: false`, `sendBtnDisabled: false`).
- When a prompt is submitted, the client sends a legitimate network request to Qwen's backend.
- Qwen's backend server immediately streams an assistant message payload containing:
  ```json
  {
    "error": {
      "code": "quota_exhausted",
      "details": "You've reached today's chat limit. Upgrade your membership to unlock more chats.",
      "member_type": "free"
    },
    "extra": {
      "update_member": true,
      "quota_limit": true
    }
  }
  ```
- The card `<section class="exceed-limit-error-card">` is a purely reactive UI element mounted by React Fiber upon receiving the server's rejection payload.
- No client-side patch or CDP request manipulation can force Qwen's remote servers to perform LLM inference once the free tier account quota is exhausted for the day.

---

## 2. Technical Evidence & Low-Level Network Trace

### 2.1 Live Network Capture of Completion Rejection

When submitting a message (`"2+2=? Trả lời 1 từ duy nhất."`) to a brand-new chat (`/c/355e79c2-16cc-4f5d-a535-bd049b3b71e5`), the network trace captured via CDP `Network.enable` and `Network.getResponseBody` showed:

**Request Details:**
- **Endpoint:** `POST https://chat.qwen.ai/api/v2/chats/355e79c2-16cc-4f5d-a535-bd049b3b71e5`
- **Authenticated Account ID:** `255b1260-7419-44f0-a26e-6dd7d7923067` (`"vo vo Free"`)
- **Headers:** `Authorization: Bearer <JWT>`, `Content-Type: application/json`

**Actual Server Response in Chat History (`GET /api/v2/chats/<chat_id>`):**
```json
{
  "id": "dad471de-fe5f-4bfb-9f26-7bf59e75b8ab",
  "role": "assistant",
  "model": "qwen3.7-plus",
  "content": "You've reached today's chat limit. Upgrade your membership to unlock more chats.",
  "error": {
    "code": "quota_exhausted",
    "details": "You've reached today's chat limit. Upgrade your membership to unlock more chats.",
    "member_type": "free"
  },
  "extra": {
    "meta": {
      "subChatType": "t2t"
    },
    "update_member": true,
    "quota_limit": true,
    "endTime": 1795558168.003077
  }
}
```

### 2.2 React Fiber Inspection of the Error Card

Inspecting the live DOM element `<section class="exceed-limit-error-card">` via React Fiber (`__reactFiber$`) revealed:
```json
{
  "name": "section",
  "propsSummary": {
    "className": "exceed-limit-error-card",
    "data-testid": "exceed-limit-error-card",
    "data-aes-exp": "expExceedLimitCard",
    "data-user-type": "free",
    "data-msg-id": "dad471de-fe5f-4bfb-9f26-7bf59e75b8ab",
    "data-chat-id": "355e79c2-16cc-4f5d-a535-bd049b3b71e5",
    "data-paywall-reason": "quota_exhausted",
    "data-paywall-scene": "t2t"
  }
}
```
Component hierarchy:
- `section.exceed-limit-error-card`
- Component `V` (`props.errorInfo.errorCode = "quota_exhausted"`, `props.paywallReason = "quota_exhausted"`, `props.showUpgradeButton = true`)
- Component `F`
- Component `u`
- `div.chat-response-message`

### 2.3 Client-Side Operability Check

We tested whether the client UI blocks submission:
1. `textarea`:
   - `disabled`: `false`
   - Setting `value` and dispatching `input` / `change` events succeeds immediately.
2. `Send Button`:
   - Before typing: `disabled = true` (empty prompt check).
   - After typing: `disabled = false`, `aria-disabled = null`.
   - Dispatching Enter key or click dispatches the HTTP request over the network without any client-side block.
3. Therefore: **No client-side counter, blocker, or local gate exists.**

---

## 3. Provider Hardening & Fast-Fail Integration

Even though the server-side quota cannot be bypassed by client patches, BackendOS and Electron must handle `quota_exhausted` gracefully:

### Problem Identified in Existing Code
In `external_electron/src/provider-surface.js`:
- `extractRawFromFiber` previously read `msgObj.content` and returned `{ answer: "You've reached today's chat limit...", done: true }`.
- BackendOS treated this as a normal successful LLM text response (`200 OK`).
- The client (e.g. Cline) received the quota message as if it were code/prose from the model, leading to confusion or broken tool execution.

### Applied Hardening
1. **Immediate Quota Exhaustion Detection (`provider-surface.js`):**
   - Check `msgObj.error?.code === 'quota_exhausted'`, `msgObj.error?.errorCode === 'quota_exhausted'`, `msgObj.extra?.quota_limit === true`, or `.exceed-limit-error-card`.
   - Clear the poller immediately upon detection (avoiding 300s timeout loops).
   - Emit `QWEN_STREAM_CAPTURED` with:
     ```javascript
     terminalReason: 'qwen_quota_exhausted',
     terminalStatus: 429
     ```
2. **Clean Failure Reporting (`qwen-worker-strategy.js`):**
   - When `event.terminalReason === 'qwen_quota_exhausted'`, terminate the task with:
     ```javascript
     await worker.finish("continuation_failed", "", {
       continuationReason: "qwen_quota_exhausted",
       continuationStatus: 429
     });
     ```
   - This returns a clean HTTP 429 (`Too Many Requests / Quota Exhausted`) to BackendOS / Cline so the client immediately knows Qwen's quota is exhausted.

---

## 4. Resolution & Recommendations for Users

1. **Daily Reset:** Free tier quotas on Qwen reset daily (at midnight UTC / 07:00 ICT or rolling 24-hour window).
2. **Account Switching:** Log into an alternative account or subscribe to Qwen membership for higher rate limits.
3. **Alternative Providers:** In `bridge_settings.json` or the Electron UI, switch `preferred_provider` to `gemini`, `chatgpt`, or `deepseek` to continue work while Qwen's quota resets.
