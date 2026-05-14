import re

file_path = "chrome_extension/background.js"
with open(file_path, "r", encoding="utf-8") as f:
    content = f.read()

sse_code = """
// ========================================
// PROVISIONING SSE CONNECTION (RPA API)
// ========================================
let provisionEventSource = null;

async function connectToProvisioning() {
    if (provisionEventSource) {
        provisionEventSource.close();
    }
    
    // Ensure we have a token
    if (!GLOBAL_TOKEN) {
        await fetchLocalToken();
    }
    if (!GLOBAL_TOKEN) {
        log("[Swarm SSE] No token yet, retrying SSE connection in 5s");
        setTimeout(connectToProvisioning, 5000);
        return;
    }

    const controllerUrl = await getControllerUrl();
    const sseUrl = `${controllerUrl}/sse/events?token=${GLOBAL_TOKEN}`;
    
    log(`[Swarm SSE] Connecting to ${sseUrl}`);
    provisionEventSource = new EventSource(sseUrl);
    
    provisionEventSource.onopen = () => {
        log("[Swarm SSE] Connected to Provisioning Stream.");
    };
    
    provisionEventSource.addEventListener("PROVISION", async (e) => {
        try {
            const data = JSON.parse(e.data);
            log(`[Swarm SSE] Received PROVISION event:`, data);
            
            const role = data.role || "deepseek-coder"; // default fallback
            let targetUrl = "https://chat.deepseek.com";
            
            if (role.toLowerCase().includes("chatgpt")) {
                targetUrl = "https://chatgpt.com";
            } else if (role.toLowerCase().includes("gemini")) {
                targetUrl = "https://gemini.google.com";
            }
            
            // 1. Open the Tab
            chrome.tabs.create({ url: targetUrl, active: false }, async (tab) => {
                log(`[Swarm SSE] Created tab ${tab.id} for role ${role}`);
                
                // 2. Report ID back to Python Backend
                try {
                    await fetch(`${controllerUrl}/tabs/provision_callback`, {
                        method: 'POST',
                        headers: {
                            'Authorization': `Bearer ${GLOBAL_TOKEN}`,
                            'Content-Type': 'application/json'
                        },
                        body: JSON.stringify({
                            provision_id: data.provision_id,
                            tab_id: tab.id
                        })
                    });
                    log(`[Swarm SSE] Provision callback sent for Tab ${tab.id}`);
                } catch (err) {
                    console.error("[Swarm SSE] Failed to send provision callback:", err);
                }

                // 3. Auto-register Tab into Swarm AFTER full load (approx wait)
                setTimeout(() => {
                    log(`[Swarm SSE] Auto-registering Tab ${tab.id} as ${role}`);
                    registerWorker(role, GLOBAL_TOKEN, tab.id);
                    
                    // Trigger PiP to keep it alive
                    chrome.tabs.sendMessage(tab.id, { action: "START_PIP" }).catch(e => {
                        log("[Swarm SSE] PiP start error (may need manual interaction):", e);
                    });
                }, 8000); // 8 seconds to let React/NextJS boot
            });
            
        } catch (err) {
            console.error("[Swarm SSE] Error parsing PROVISION event:", err);
        }
    });

    provisionEventSource.onerror = (err) => {
        console.error("[Swarm SSE] Connection error, reconnecting in 5s:", err);
        provisionEventSource.close();
        setTimeout(connectToProvisioning, 5000);
    };
}

// Start connection slightly after startup
setTimeout(connectToProvisioning, 2000);
"""

if "PROVISIONING SSE CONNECTION" not in content:
    # Append to the very end
    content += "\n" + sse_code

with open(file_path, "w", encoding="utf-8") as f:
    f.write(content)

print("Patched background.js")
