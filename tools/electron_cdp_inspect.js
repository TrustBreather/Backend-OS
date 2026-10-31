"use strict";

const target = process.argv[2];
const targetSelector = process.argv[4] || "";
if (!target) throw new Error("Usage: node tools/electron_cdp_inspect.js <websocket-url> [expression] [target-url-substring]");
const expression = process.argv[3] || `JSON.stringify({
  href: location.href,
  title: document.title,
  readyState: document.readyState,
  body: (document.body?.innerText || "").slice(0, 3000),
  inputs: [...document.querySelectorAll("textarea,input,[contenteditable=true]")].slice(0, 20).map((node) => ({
    tag: node.tagName,
    aria: node.getAttribute("aria-label"),
    placeholder: node.getAttribute("placeholder"),
    text: (node.innerText || "").slice(0, 120),
  })),
})`;

const socket = new WebSocket(target);
const timer = setTimeout(() => {
  console.error("CDP inspection timed out; use the browser websocket with a target URL selector when BrowserHost owns the page debugger");
  process.exit(2);
}, 8000);
let sessionId = null;
let nextId = 1;
const sendEvaluate = () => {
  socket.send(JSON.stringify({
    id: nextId++,
    ...(sessionId ? { sessionId } : {}),
    method: "Runtime.evaluate",
    params: { expression, returnByValue: true, awaitPromise: true },
  }));
};
socket.addEventListener("open", () => {
  if (!target.includes("/devtools/browser/")) return sendEvaluate();
  socket.send(JSON.stringify({ id: nextId++, method: "Target.getTargets" }));
});
socket.addEventListener("message", (event) => {
  const payload = JSON.parse(String(event.data));
  if (payload.id === 1 && target.includes("/devtools/browser/")) {
    const info = payload.result?.targetInfos?.find((item) => item.type === "page"
      && (!targetSelector || String(item.url || "").includes(targetSelector)));
    if (!info) {
      clearTimeout(timer);
      console.error(`CDP page target not found: ${targetSelector || "first page"}`);
      process.exitCode = 1;
      socket.close();
      return;
    }
    socket.send(JSON.stringify({
      id: nextId++,
      method: "Target.attachToTarget",
      params: { targetId: info.targetId, flatten: true },
    }));
    return;
  }
  const attachedSessionId = payload.result?.sessionId || payload.params?.sessionId;
  if (attachedSessionId && (payload.id === 2 || payload.method === "Target.attachedToTarget")
    && target.includes("/devtools/browser/")) {
    sessionId = attachedSessionId;
    sendEvaluate();
    return;
  }
  clearTimeout(timer);
  if (payload.error) {
    console.error(JSON.stringify(payload.error));
    process.exitCode = 1;
  } else {
    process.stdout.write(`${payload.result?.result?.value ?? JSON.stringify(payload)}\n`);
  }
  socket.close();
});
socket.addEventListener("error", (event) => {
  clearTimeout(timer);
  console.error(`CDP websocket error: ${event.message || "connection refused"}`);
  process.exitCode = 1;
});
