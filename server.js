const express = require('express');
const cors = require('cors');
const bodyParser = require('body-parser');
const { v4: uuidv4 } = require('uuid');
const axios = require('axios');
const fs = require('fs');
const path = require('path');

const LOG_FILE = path.join(__dirname, 'bridge_debug.log');

function logToFile(message) {
    const timestamp = new Date().toISOString();
    const formattedMessage = `[${timestamp}] ${message}\n`;
    console.log(message);
    fs.appendFileSync(LOG_FILE, formattedMessage);
}

// Phase 7: JSON Repair for unescaped nested quotes
function repairJSON(jsonStr) {
    if (!jsonStr) return jsonStr;
    try {
        JSON.parse(jsonStr);
        return jsonStr; // Already valid
    } catch (e) {
        logToFile(`[Repair] Invalid JSON detected: ${jsonStr}. Attempting repair...`);

        // Match the value part: everything between the first quote after a colon 
        // and the last quote before a comma or closing brace.
        let repaired = jsonStr.replace(/(:\s*)"([\s\S]*)"(?=\s*[,}])/g, (match, p1, p2) => {
            // Safety: if p2 looks like it contains multiple JSON fields, skip greedy repair
            if (p2.includes('", "') || p2.includes('":')) return match;

            let escapedInner = p2.replace(/(?<!\\)"/g, '\\"');

            // Phase 12 Fix: Escape single backslashes in Windows paths (e.g. C:\Users)
            // Fix applied: Use negative lookbehind to ensure we don't accidentally match 
            // part of a valid double backslash (e.g. C:\\Users)
            escapedInner = escapedInner.replace(/(?<!\\)\\(?![\\"])/g, '\\\\');

            return `${p1}"${escapedInner}"`;
        });

        try {
            JSON.parse(repaired);
            logToFile(`[Repair] Success! Repaired to: ${repaired}`);
            return repaired;
        } catch (e2) {
            logToFile(`[Repair] Failed to repair JSON: ${repaired}. Error: ${e2.message}`);
            return jsonStr;
        }
    }
}

// Phase 8: Prompt Shield - Strip echoed instructions
function applyPromptShield(buffer, systemMsg) {
    let cleaned = buffer;

    // 1. Strip the specific Vietnamese instruction header pattern
    const instructionPattern = /^\s*(\*\*\*|---)?\s*sau khi tiếp nhận file logic mới thì vận hành theo prompt ins chỉ dẫn sau\s*(\*\*\*|---)?\s*[\n\r-]*\s*/i;
    if (instructionPattern.test(cleaned)) {
        const originalLen = cleaned.length;
        cleaned = cleaned.replace(instructionPattern, "");
        logToFile(`[Shield] Stripped instruction header (${originalLen} -> ${cleaned.length})`);
    }

    // 2. If it echoes the [INSTRUCTIONS] tag we sent
    if (cleaned.startsWith("[INSTRUCTIONS]")) {
        const closingTagIdx = cleaned.indexOf("[USER REQUEST]");
        if (closingTagIdx !== -1) {
            cleaned = cleaned.substring(closingTagIdx + "[USER REQUEST]".length).trim();
            logToFile(`[Shield] Stripped echoed [INSTRUCTIONS] block`);
        }
    }

    // 3. Strip leading systemMsg echo (fuzzy match)
    if (systemMsg && systemMsg.length > 10) {
        // Try to find how much of the start of systemMsg matches the start of the buffer
        let matchLen = 0;
        const maxCheck = Math.min(buffer.length, systemMsg.length, 200);
        for (let i = 0; i < maxCheck; i++) {
            if (buffer[i] === systemMsg[i]) {
                matchLen++;
            } else {
                break;
            }
        }

        // If we match more than 15 chars at the start, strip it
        if (matchLen > 15) {
            cleaned = buffer.substring(matchLen).trim();
            logToFile(`[Shield] Stripped fuzzy systemMsg echo (length: ${matchLen})`);
        }
    }

    return cleaned;
}

logToFile("--- BRIDGE RESTARTED ---");

const app = express();
const PORT = process.env.PORT || 3211;
const BACKEND_URL = 'http://127.0.0.1:3210/v1';
const APP_TOKEN = "-M4xylDo8pA6aIStG5oRsWa40iUIHasHqCruWHuKS0Q";

// Tự động tìm Tab ID (Fallback nếu không tìm thấy tab 'hub')
let cachedTabId = 1048745138;

// Nhớ các tab đã được gửi System Prompt
const initiatedTabs = new Set();
// Nhớ các job đã hoàn thành để tránh lặp lại logic kết thúc
const finishedJobIds = new Set();

/**
 * Strips Telegram metadata patterns from the prompt.
 * Pattern: [Telegram Name (@user) id:12345 +Xs YYYY-MM-DD HH:mm GMT+X]
 */
function cleanUserMessage(text) {
    if (!text) return "";
    // Regex matches the start [Telegram ...] header up to the closing ]
    // Using \s* to handle leading spaces and [\s\S]*? for multi-line
    const telegramHeaderRegex = /^\s*\[Telegram[\s\S]+?\]\s*/i;
    // Regex for message_id footer if present
    const messageIdRegex = /\n*\[message_id: \d+\]$/i;

    return text.replace(telegramHeaderRegex, "").replace(messageIdRegex, "").trim();
}

/**
 * Extracts Sender Name and ID from Telegram header.
 * Input: [Telegram Name (@user) id:12345 ...]
 * Output: { name: "Name (@user)", id: "12345" }
 */
function extractSenderInfo(text) {
    if (!text) return null;
    const match = text.match(/^\[Telegram ([\s\S]+?) id:(\d+)[\s\S]+?\]/i);
    if (match) {
        return {
            name: match[1].trim(),
            id: match[2]
        };
    }
    return null;
}

async function getTargetTabId() {
    try {
        const res = await axios.get(`${BACKEND_URL}/swarm/workers`, {
            headers: { 'Authorization': `Bearer ${APP_TOKEN}` }
        });
        const workers = res.data.workers || [];
        // Lấy tab đầu tiên bất kể role
        if (workers.length > 0) {
            logToFile(`[Bridge] Using first available Tab: ${workers[0].tab_id} (Role: ${workers[0].role})`);
            cachedTabId = workers[0].tab_id;
            return workers[0].tab_id;
        }
    } catch (err) {
        logToFile(`[Bridge] Failed to fetch workers, using cached Tab ID: ${cachedTabId}`);
    }
    return cachedTabId;
}
app.use(cors());
app.use(bodyParser.json({ limit: '50mb' }));
app.use(bodyParser.urlencoded({ limit: '50mb', extended: true }));

// Health check endpoint
app.get('/health', (req, res) => {
    logToFile(`[Bridge] Health check requested`);
    res.send('OK');
});

app.get(['/v1/models', '/v1/models/info', '/v1/model/info'], async (req, res) => {
    logToFile(`[Bridge] Models list requested`);
    try {
        const workersRes = await axios.get(`${BACKEND_URL}/swarm/workers`, {
            headers: { 'Authorization': `Bearer ${APP_TOKEN}` }
        });
        const workers = workersRes.data.workers || [];

        // Trả về danh sách Tab ID dưới dạng "Model"
        const models = workers.map(w => ({
            id: `backend-os-tab-${w.tab_id}`,
            object: "model",
            created: Math.floor(Date.now() / 1000),
            owned_by: "backend-os",
            role: w.role
        }));

        // Luôn có 1 model mặc định nếu không có worker nào
        if (models.length === 0) {
            logToFile(`[Bridge] No workers found on backend, returning fallback backend-os-browser`);
            models.push({ id: "backend-os-browser", object: "model", created: 1686935002, owned_by: "backend-os" });
        } else {
            logToFile(`[Bridge] Found ${workers.length} workers, returning models: ${models.map(m => m.id).join(', ')}`);
        }

        res.json({ object: "list", data: models });
    } catch (err) {
        logToFile(`[Bridge] Failed to fetch models from backend, returning fallback list`);
        res.json({
            object: "list",
            data: [{ id: "backend-os-browser", object: "model", created: 1686935002, owned_by: "backend-os" }]
        });
    }
});

logToFile(`
🚀 SWARM BRIDGE ADAPTER ACTIVATED
------------------------------------------
OpenClaw Endpoint: http://127.0.0.1:${PORT}/v1
Target Backend:    ${BACKEND_URL}
------------------------------------------
`);

/**
 * OpenAI-compatible endpoint.
 * OpenClaw calls this to send prompts.
 */
app.post('/v1/chat/completions', async (req, res) => {
    const { messages, stream, model, tools } = req.body;
    logToFile(`[Bridge] Incoming request from OpenClaw: ${req.method} ${req.url} (Model: ${model})`);

    // Tìm System Prompt và User Message
    const systemMsg = messages.find(m => m.role === 'system')?.content || "";
    const lastRaw = messages[messages.length - 1]?.content || "";

    let imagePayloads = [];
    let lastUserMessage = "";
    if (Array.isArray(lastRaw)) {
        lastUserMessage = lastRaw.map(p => {
            if (p.type === 'image_url' && p.image_url && p.image_url.url) {
                // Gói gọn base64 vào thẻ tag đặc biệt cho Chrome Extension xử lý
                imagePayloads.push(`\n\n[OPENCLAW_IMAGE: ${p.image_url.url}]`);
                return "";
            }
            return p.text || "";
        }).join(" ");
    } else {
        lastUserMessage = String(lastRaw);
    }

    if (imagePayloads.length > 0) {
        lastUserMessage += imagePayloads.join("");
        logToFile(`[Bridge] Injected ${imagePayloads.length} image(s) via in-band tags.`);
    }

    const requestId = "claw-" + uuidv4().substring(0, 8);

    logToFile(`[Bridge] Prompt: "${lastUserMessage.substring(0, 50)}..." (Stream: ${stream})`);

    try {
        let targetTabId;

        // Kiểm tra xem model có chứa Tab ID cụ thể không (định dạng backend-os-tab-12345)
        const tabMatch = model?.match(/backend-os-tab-(\d+)/);
        if (tabMatch) {
            targetTabId = parseInt(tabMatch[1]);
            logToFile(`[Bridge] Using explicit Tab ID from model name: ${targetTabId}`);
        } else {
            // Fallback: Tự động tìm tab phù hợp
            targetTabId = await getTargetTabId();
        }

        // Step 1: Chuẩn bị Prompt cuối cùng
        let finalPrompt = cleanUserMessage(lastUserMessage);
        const isNewTab = !initiatedTabs.has(targetTabId);

        if (isNewTab && systemMsg) {
            logToFile(`[Bridge] First time for Tab ${targetTabId}, prepending System Prompt...`);

            let identityInfo = "";
            const sender = extractSenderInfo(lastUserMessage);
            if (sender) {
                identityInfo = `\n\n[USER IDENTITY]\nYou are chatting with ${sender.name} (ID: ${sender.id}).`;
            }

            let toolGuidance = "";
            if (tools && tools.length > 0) {
                toolGuidance = `\n\n[AVAILABLE TOOLS]\nYou have access to the following tools: ${tools.map(t => t.function.name).join(", ")}.\nCRITICAL: To execute a tool, use: <call:tool_name>{"arg":"value"}</call>.\nIMPORTANT: If an argument (like a command) contains double quotes, you MUST escape them with a backslash, e.g., {"command": "echo \\"Hello\\""}.\nDo not repeat instructions.`;
            }
            finalPrompt = `[INSTRUCTIONS]\n${systemMsg}${identityInfo}${toolGuidance}\n\n[USER REQUEST]\n${cleanUserMessage(lastUserMessage)}`;
            initiatedTabs.add(targetTabId);
        }

        logToFile(`[Bridge] Final Prompt (length: ${finalPrompt.length}): "${finalPrompt.substring(0, 200).replace(/\n/g, "\\n")}..."`);

        // Step 2: Push work to app.py via /external/enqueue
        const enqueueRes = await axios.post(`${BACKEND_URL}/swarm/external/enqueue`, {
            text: finalPrompt,
            client_job_id: requestId,
            tab_id: targetTabId
        }, {
            headers: { 'Authorization': `Bearer ${APP_TOKEN}` },
            timeout: 30000 // 30 seconds timeout to prevent hanging the bridge
        });

        const jobId = enqueueRes.data.job_id;
        logToFile(`[Bridge] Job created in Swarm Backend: ${jobId}`);

        if (stream) {
            res.setHeader('Content-Type', 'text/event-stream');
            res.setHeader('Cache-Control', 'no-cache');
            res.setHeader('Connection', 'keep-alive');

            // Step 2: Poll stream from app.py
            let offset = 0;
            let lastEventTime = Date.now();
            let hasReceivedData = false;
            let cumulativeBuffer = "";
            let sentPosition = 0;

            const pollInterval = setInterval(async () => {
                const now = Date.now();
                try {
                    const streamRes = await axios.get(`${BACKEND_URL}/swarm/streams/${jobId}?offset=${offset}`, {
                        headers: { 'Authorization': `Bearer ${APP_TOKEN}` }
                    });

                    const { events, next_offset } = streamRes.data;

                    if (events && events.length > 0) {
                        lastEventTime = now;
                        hasReceivedData = true;

                        // Phase 1: Update Cumulative Buffer
                        for (const event of events) {
                            if (event.kind === 'snapshot' || event.kind === 'done') {
                                let newFullText = event.text || "";
                                let delta = event.delta || "";

                                // Phase 10: Apply shield to raw incoming data consistently
                                if (newFullText) newFullText = applyPromptShield(newFullText, systemMsg);
                                if (delta) delta = applyPromptShield(delta, systemMsg);

                                if (newFullText) {
                                    // Phase 9 Fix: Simply update the buffer without resetting sentPosition 
                                    // Setting sentPosition to 0 previously caused massive duplication across all logs.
                                    if (cumulativeBuffer.length > 50 && !newFullText.startsWith(cumulativeBuffer)) {
                                        logToFile(`[Bridge] Stream divergence detected! Allowing buffer overwrite without reset.`);
                                    }
                                    cumulativeBuffer = newFullText;
                                } else if (delta) {
                                    cumulativeBuffer += delta;
                                }
                            } else if (event.kind === 'delta' && event.delta) {
                                cumulativeBuffer += event.delta;
                            }
                        }

                        // Phase 2: Stateful Delta Parsing

                        while (sentPosition < cumulativeBuffer.length) {
                            const remaining = cumulativeBuffer.substring(sentPosition);

                            // Regex search for the start of a tool call or think block 
                            // Robust: Handle optional backslashes, optional brackets, and Markdown links (Gemini/Extension quirk)
                            const tagMatch = remaining.match(/\\?<(call:|think)|\[?call:(\w+)/);
                            const tagStartIdx = tagMatch ? tagMatch.index : -1;

                            if (tagStartIdx === -1) {
                                // No tag waiting. 
                                let flushLen = remaining.length;
                                // Caution: Don't flush characters if they could be the start of a tag (clean or escaped)
                                const lastBracket = remaining.lastIndexOf('<');
                                const lastEscapedBracket = remaining.lastIndexOf('\\<');
                                const safePoint = Math.max(lastBracket, lastEscapedBracket);

                                if (safePoint !== -1 && safePoint > remaining.length - 12) {
                                    flushLen = safePoint;
                                }

                                if (flushLen > 0) {
                                    let textToFlush = remaining.substring(0, flushLen);

                                    // Phase 9 Fix: Removed aggressive Phase 6 Citation filtering
                                    // This fixes the "missing text" bug by retaining the exact raw text output from the model.
                                    if (textToFlush) {
                                        res.write(`data: ${JSON.stringify({
                                            id: requestId, object: "chat.completion.chunk", created: Math.floor(Date.now() / 1000),
                                            model: model || "backend-os-browser",
                                            choices: [{ index: 0, delta: { content: textToFlush }, finish_reason: null }]
                                        })}\n\n`);
                                    }
                                    sentPosition += flushLen;
                                }
                                break;
                            } else if (tagStartIdx > 0) {
                                // Flush text before the tag
                                let textBefore = remaining.substring(0, tagStartIdx);

                                // Phase 9 Fix: Removed aggressive Phase 6 Citation filtering
                                // This fixes the "missing text" bug by retaining the exact raw text output from the model.
                                if (textBefore) {
                                    res.write(`data: ${JSON.stringify({
                                        id: requestId, object: "chat.completion.chunk", created: Math.floor(Date.now() / 1000),
                                        model: model || "backend-os-browser",
                                        choices: [{ index: 0, delta: { content: textBefore }, finish_reason: null }]
                                    })}\n\n`);
                                }
                                sentPosition += tagStartIdx;
                            } else {
                                // We are at the start of a tag (e.g., "<call:" or "\\<think>")
                                const foundTag = tagMatch[0];
                                const isToolCall = foundTag.includes('call:');

                                if (isToolCall) {
                                    const endMatch = remaining.match(/\\?<\/call\\?>/);
                                    if (!endMatch) break; // Incomplete tag, wait

                                    const tagEndIdx = endMatch.index + endMatch[0].length;
                                    const rawTag = remaining.substring(0, tagEndIdx);

                                    // Normalize: 
                                    // 1. Strip Markdown links around ENTIRE tags: [call:read{...}</call>](url) -> call:read{...}</call>
                                    // 2. Strip Markdown links around JUST the tool name: [call:read](url) -> <call:read>
                                    // 3. Strip backslashes from common XML symbols (Gemini escape quirk)
                                    const cleanTag = rawTag
                                        .replace(/\[(<?call:[\s\S]*?)\]\([^)]*\)/g, '$1')
                                        .replace(/\[call:([\w\-\\]+)\]\([^)]*\)/g, '<call:$1>')
                                        .replace(/\\([<>:_/])/g, '$1');

                                    // Robust Match: Support <call:name>, <call:name{, and call:name{ formats
                                    const match = cleanTag.match(/<?call:([\w\-]+)[^>]*?>([\s\S]*?)<\/call>/) ||
                                        cleanTag.match(/<?call:([\w\-]+)\s*([\s\S]*?)<\/call>/);

                                    if (match) {
                                        const toolName = match[1];
                                        let toolArgs = match[2].trim();

                                        // Phase 7: Repair malformed JSON arguments
                                        toolArgs = repairJSON(toolArgs);

                                        res.write(`data: ${JSON.stringify({
                                            id: requestId, object: "chat.completion.chunk", created: Math.floor(Date.now() / 1000),
                                            model: model || "backend-os-browser",
                                            choices: [{
                                                index: 0,
                                                delta: {
                                                    tool_calls: [{
                                                        index: 0, id: `call_${uuidv4().substring(0, 8)}`, type: "function",
                                                        function: { name: toolName, arguments: toolArgs }
                                                    }]
                                                },
                                                finish_reason: "tool_calls"
                                            }]
                                        })}\n\n`);
                                    } else {
                                        // FALLBACK: Match failed (malformed tag). Flush as plain text so it's not swallowed.
                                        logToFile(`[Bridge] Tool call match failed for: ${cleanTag.substring(0, 50)}... Flushing as text.`);
                                        res.write(`data: ${JSON.stringify({
                                            id: requestId, object: "chat.completion.chunk", created: Math.floor(Date.now() / 1000),
                                            model: model || "backend-os-browser",
                                            choices: [{ index: 0, delta: { content: rawTag }, finish_reason: null }]
                                        })}\n\n`);
                                    }
                                    sentPosition += tagEndIdx;
                                } else {
                                    // Handle <think> (and escaped thinking)
                                    const endMatch = remaining.match(/\\?<\/think\\?>/);
                                    if (!endMatch) break; // Incomplete, wait

                                    const tagEndIdx = endMatch.index + endMatch[0].length;
                                    // Skip thinking block in the text stream
                                    sentPosition += tagEndIdx;
                                }
                            }
                        }

                        // Phase 3: Check for explicit DONE
                        if (events.some(e => e.kind === 'done') && !finishedJobIds.has(jobId)) {
                            finishedJobIds.add(jobId);
                            logToFile(`[Bridge] Stream DONE for ${jobId}`);
                            res.write(`data: ${JSON.stringify({
                                id: requestId, object: "chat.completion.chunk", created: Math.floor(Date.now() / 1000),
                                model: model || "backend-os-browser",
                                choices: [{ index: 0, delta: {}, finish_reason: "stop" }]
                            })}\n\n`);
                            res.write('data: [DONE]\n\n');
                            res.end();
                            clearInterval(pollInterval);
                            setTimeout(() => finishedJobIds.delete(jobId), 60000);
                            return;
                        }
                    } else if (hasReceivedData && (now - lastEventTime > 15000)) {
                        logToFile(`[Bridge] Job ${jobId}: Idle timeout (15s), auto-finishing...`);
                        finishedJobIds.add(jobId);
                        res.write(`data: ${JSON.stringify({
                            id: requestId, object: "chat.completion.chunk", created: Math.floor(Date.now() / 1000),
                            model: model || "backend-os-browser",
                            choices: [{ index: 0, delta: {}, finish_reason: "stop" }]
                        })}\n\n`);
                        res.write('data: [DONE]\n\n');
                        res.end();
                        clearInterval(pollInterval);
                        return;
                    } else if (!hasReceivedData && (now - lastEventTime > 60000)) {
                        logToFile(`[Bridge] Job ${jobId}: Fatal idle timeout (60s).`);
                        res.write('data: [DONE]\n\n');
                        res.end();
                        clearInterval(pollInterval);
                        return;
                    }

                    offset = next_offset;
                } catch (err) {
                    // Poll errors ignored
                }
            }, 400);

            req.on('close', () => clearInterval(pollInterval));
        } else {
            // THE ULTIMATE HYBRID NON-STREAM WRAPPER (Node.js version)
            let offset = 0;
            let lastEventTime = Date.now();
            let hasReceivedData = false;
            let hasError = null;

            logToFile(`[Bridge] Starting invisible stream watcher for non-stream job: ${jobId}`);

            const pollInterval = setInterval(async () => {
                const now = Date.now();
                try {
                    const streamRes = await axios.get(`${BACKEND_URL}/swarm/streams/${jobId}?offset=${offset}`, {
                        headers: { 'Authorization': `Bearer ${APP_TOKEN}` }
                    });

                    const { events, next_offset } = streamRes.data;

                    if (events && events.length > 0) {
                        lastEventTime = now;
                        hasReceivedData = true;

                        // Phase 1: Check for early stream errors
                        for (const event of events) {
                            if (event.kind === 'snapshot' || event.kind === 'delta') {
                                let txt = event.text || event.delta || "";
                                try {
                                    const parsed = JSON.parse(txt);
                                    if (parsed.error) hasError = parsed.error;
                                } catch (e) { }
                            }
                        }

                        if (hasError) {
                            clearInterval(pollInterval);
                            logToFile(`[Bridge] Non-stream aborted due to early stream error: ${hasError}`);
                            return res.status(500).json({ error: { message: `Browser AI failed: ${hasError}` } });
                        }

                        // Phase 2: Wait for [DONE]
                        if (events.some(e => e.kind === 'done')) {
                            clearInterval(pollInterval);
                            logToFile(`[Bridge] Invisible stream DONE for ${jobId}. Fetching Harvest...`);

                            try {
                                const resultRes = await axios.get(`${BACKEND_URL}/swarm/external/result?task_id=${jobId}`, {
                                    headers: { 'Authorization': `Bearer ${APP_TOKEN}` }
                                });

                                let finalCleanText = resultRes.data.result || "";
                                finalCleanText = repairJSON(finalCleanText);

                                logToFile(`[Bridge] Non-stream harvest success. Length: ${finalCleanText.length}`);

                                return res.json({
                                    id: requestId,
                                    object: "chat.completion",
                                    model: model || "backend-os-browser",
                                    choices: [{
                                        index: 0,
                                        message: { role: "assistant", content: finalCleanText },
                                        finish_reason: "stop"
                                    }]
                                });
                            } catch (harvestErr) {
                                logToFile(`[Bridge] Non-stream harvest failed: ${harvestErr}`);
                                return res.status(500).json({ error: { message: "Harvest Result Sync Failed. Tab might have crashed." } });
                            }
                        }
                        offset = next_offset;

                    } else if (hasReceivedData && (now - lastEventTime > 15000)) {
                        clearInterval(pollInterval);
                        logToFile(`[Bridge] Non-stream Job ${jobId}: Idle timeout (15s), auto-harvesting...`);
                        try {
                            const resultRes = await axios.get(`${BACKEND_URL}/swarm/external/result?task_id=${jobId}`, {
                                headers: { 'Authorization': `Bearer ${APP_TOKEN}` }
                            });
                            let finalCleanText = resultRes.data.result || "";
                            finalCleanText = repairJSON(finalCleanText);
                            return res.json({
                                id: requestId,
                                object: "chat.completion",
                                model: model || "backend-os-browser",
                                choices: [{ index: 0, message: { role: "assistant", content: finalCleanText }, finish_reason: "stop" }]
                            });
                        } catch (e) {
                            return res.status(500).json({ error: { message: "Harvest Result Sync Failed after timeout." } });
                        }
                    } else if (!hasReceivedData && (now - lastEventTime > 60000)) {
                        clearInterval(pollInterval);
                        logToFile(`[Bridge] Non-stream Job ${jobId}: Fatal idle timeout (60s).`);
                        return res.status(504).json({ error: { message: "Gateway Timeout: Backend OS did not start generating in 60s." } });
                    }

                    // Thru aggressive cancellation check
                    if (!hasReceivedData && Math.floor((now - lastEventTime) / 1000) % 5 === 0) {
                        try {
                            await axios.get(`${BACKEND_URL}/swarm/jobs/status?job_id=${jobId}`, {
                                headers: { 'Authorization': `Bearer ${APP_TOKEN}` }
                            });
                        } catch (e) {
                            if (e.response && e.response.status === 404) {
                                clearInterval(pollInterval);
                                logToFile(`[Bridge] Job ${jobId}: Not found in engine (Cancelled?). Aborting stream.`);
                                return res.status(500).json({ error: { message: "Task was cancelled by user" } });
                            }
                        }
                    }

                } catch (pollErr) {
                    // Ignore poll errors to retry
                }
            }, 400);

            req.on('close', () => clearInterval(pollInterval));
        }

    } catch (error) {
        logToFile(`[Bridge] Error calling Swarm Backend: ${error.response?.data || error.message}`);
        res.status(500).json({ error: "Failed to connect to Swarm Backend (app.py). Ensure it is running on port 3210." });
    }
});

app.listen(PORT, '0.0.0.0', () => {
    logToFile(`Bridge Adapter running on port ${PORT}`);
});
