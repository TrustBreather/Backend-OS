"use strict";

// Operator-only CDP observer. It records Gemini transport metadata and
// candidate-shape statistics without printing prompt/response plaintext,
// cookies, headers, or request bodies. It is intentionally not part of CI.

const crypto = require("node:crypto");

const browserWebSocket = process.argv[2];
const targetSelector = process.argv[3] || "gemini.google.com";
const timeoutMs = Math.max(5_000, Number(process.argv[4] || 90_000));
if (!browserWebSocket) {
  throw new Error("Usage: node tools/gemini_cdp_network_metadata.js <browser-websocket-url> [target-url-substring] [timeout-ms]");
}

const socket = new WebSocket(browserWebSocket);
let nextId = 1;
let sessionId = null;
let targetId = null;
let ready = false;
const requests = new Map();
const results = [];
const startedAt = Date.now();
const timer = setTimeout(() => finish("timeout"), timeoutMs);
let quietTimer = null;

function send(method, params = {}) {
  const id = nextId++;
  socket.send(JSON.stringify({ id, ...(sessionId ? { sessionId } : {}), method, params }));
  return id;
}

function sha256(value) {
  return crypto.createHash("sha256").update(value).digest("hex");
}

function bodyMetadata(raw) {
  const quoted = [];
  const expression = /"((?:\\.|[^"\\]){2,})"/g;
  let match;
  while ((match = expression.exec(raw)) && quoted.length < 10_000) {
    try {
      const value = JSON.parse(`"${match[1]}"`);
      if (typeof value === "string") quoted.push(value);
    } catch {}
  }
  const candidates = quoted
    .map((value) => value.trim())
    .filter((value) => value.length >= 2 && /[\p{L}\p{N}]/u.test(value))
    .filter((value) => !/^(?:wrb\.fr|generate|rpc|null|true|false)$/i.test(value))
    .filter((value) => !/^(?:https?:\/\/|[\w.-]+\.(?:com|net|org)(?:\/|$))/i.test(value))
    .filter((value) => !/[\/_=]/.test(value));
  const unique = [...new Set(candidates)];
  return {
    body_length: raw.length,
    body_sha256: sha256(raw),
    quoted_string_count: quoted.length,
    candidate_count: unique.length,
    candidate_lengths: unique
      .sort((left, right) => right.length - left.length)
      .slice(0, 20)
      .map((value) => ({ length: value.length, sha256: sha256(value) }))
  };
}

function finish(reason) {
  clearTimeout(timer);
  if (quietTimer) clearTimeout(quietTimer);
  const payload = {
    observer: "gemini_cdp_network_metadata",
    reason,
    elapsed_ms: Date.now() - startedAt,
    target_id: targetId,
    responses: results
  };
  process.stdout.write(`${JSON.stringify(payload)}\n`);
  socket.close();
}

socket.addEventListener("open", () => {
  send("Target.getTargets");
});

socket.addEventListener("message", async (event) => {
  const payload = JSON.parse(String(event.data));
  if (payload.id === 1) {
    const target = payload.result?.targetInfos?.find((item) => item.type === "page"
      && String(item.url || "").includes(targetSelector));
    if (!target) return finish("target_not_found");
    targetId = target.targetId;
    send("Target.attachToTarget", { targetId, flatten: true });
    return;
  }
  if (payload.result?.sessionId && payload.id === 2) {
    sessionId = payload.result.sessionId;
    send("Network.enable");
    send("Runtime.enable");
    ready = true;
    process.stdout.write("CAPTURE_READY\n");
    return;
  }
  if (!ready || payload.sessionId !== sessionId) return;
  if (payload.method === "Network.requestWillBeSent") {
    const request = payload.params?.request;
    const url = String(request?.url || "");
    if (!/batchexecute|StreamGenerate/i.test(url)) return;
    const body = typeof request?.postData === "string" ? request.postData : "";
    const current = requests.get(payload.params.requestId) || { request_id: payload.params.requestId };
    requests.set(payload.params.requestId, {
      ...current,
      request_url_path: (() => { try { return new URL(url).pathname; } catch { return "<invalid>"; } })(),
      request_post_data_length: body.length,
      request_post_data_sha256: body ? sha256(body) : null,
      request_sent_at_ms: Date.now() - startedAt
    });
    return;
  }
  if (payload.method === "Network.responseReceived") {
    const response = payload.params?.response;
    const url = String(response?.url || "");
    if (!/batchexecute|StreamGenerate/i.test(url)) return;
    const current = requests.get(payload.params.requestId) || { request_id: payload.params.requestId };
    requests.set(payload.params.requestId, {
      ...current,
      request_id: payload.params.requestId,
      url_path: (() => { try { return new URL(url).pathname; } catch { return "<invalid>"; } })(),
      status: response?.status ?? null,
      mime_type: response?.mimeType || null,
      received_at_ms: Date.now() - startedAt
    });
    return;
  }
  if (payload.method === "Network.loadingFinished") {
    const request = requests.get(payload.params.requestId);
    if (!request || request.completed) return;
    request.completed = true;
    request.encoded_data_length = payload.params.encodedDataLength ?? null;
    try {
      const bodyId = send("Network.getResponseBody", { requestId: payload.params.requestId });
      request.body_id = bodyId;
    } catch {
      results.push(request);
    }
    return;
  }
  if (payload.id && [...requests.values()].some((item) => item.body_id === payload.id)) {
    const request = [...requests.values()].find((item) => item.body_id === payload.id);
    const body = payload.result?.body || "";
    results.push({ ...request, ...bodyMetadata(body) });
    requests.delete(request.request_id);
    if (quietTimer) clearTimeout(quietTimer);
    quietTimer = setTimeout(() => finish("quiet_after_response"), 8_000);
  }
});

socket.addEventListener("error", () => finish("cdp_error"));
