import re
import os

file_path = "chrome_extension/content.js"
with open(file_path, "r", encoding="utf-8") as f:
    content = f.read()

ttl_code = """
// ========================================
// TTL TIMER (Auto-suicide after 15 mins)
// ========================================
let ttlTimer = null;
const TTL_MS = 15 * 60 * 1000; // 15 mins

function resetDeathTimer() {
    if (ttlTimer) clearTimeout(ttlTimer);
    ttlTimer = setTimeout(() => {
        console.warn("[Swarm] TTL Expired (15 mins idle). Committing tab suicide to save RAM...");
        chrome.runtime.sendMessage({ action: "KILL_THIS_TAB", tabId: null });
    }, TTL_MS);
}

// Start immediately when tab loads
resetDeathTimer();
"""

if "resetDeathTimer" not in content:
    # Append the TTL code logic at the top or bottom of the file
    content += "\n" + ttl_code
    
    # And replace the exact INJECT_PROMPT line so that it resets every time it receives a task
    # We must be careful not to corrupt the file.
    
    target_str = 'if (request.action === "INJECT_PROMPT") {'
    replacement_str = 'if (request.action === "INJECT_PROMPT") {\n        if (typeof resetDeathTimer === "function") resetDeathTimer(); // TTL Reset'
    
    if target_str in content:
        content = content.replace(target_str, replacement_str)
        
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(content)
        
    print("Patched content.js")
else:
    print("content.js Already patched")

EOF
