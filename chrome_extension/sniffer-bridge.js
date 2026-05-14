/**
 * Sniffer Bridge - Content Script
 * 1. Inject sniffer-injected.js into the page context
 * 2. Forward postMessage from page to Gemini Worker via CustomEvent
 */

(function injectSniffer() {
    if (window.__SWARM_GEMINI_BRIDGE_LOADED__) return;
    window.__SWARM_GEMINI_BRIDGE_LOADED__ = true;

    console.log('[Sniffer Bridge] Injecting sniffer script...');
    const src = chrome.runtime.getURL("sniffer-injected.js");
    const s = document.createElement("script");
    s.src = src;
    s.type = "text/javascript";
    s.onload = () => {
        console.log('[Sniffer Bridge] Sniffer script loaded and removed from DOM');
        s.remove();
    };
    (document.head || document.documentElement).appendChild(s);
})();

// Listen for messages from the page context (sniffer-injected.js)
window.addEventListener("message", (event) => {
    // Only accept messages from ourselves
    if (event.source !== window) return;

    const data = event.data;
    if (!data || data.source !== "GEMINI_SNIFFER") return;

    // Forward to Gemini Worker via CustomEvent for local communication
    window.dispatchEvent(new CustomEvent("SWARM_GEMINI_SNIFFER", {
        detail: {
            text: data.text || "",
            isFinal: data.type === "FINAL_TEXT",
            ts: data.ts || Date.now()
        }
    }));

    // Optional: Keep forwarding to extension runtime for legacy support/debugging
    chrome.runtime.sendMessage({
        action: "snifferText",
        payload: data
    }).catch(() => { });
});
