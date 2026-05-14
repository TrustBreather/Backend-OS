/**
 * DeepSeek Stream Capture - Injected Script
 * This runs in page context to hook XMLHttpRequest and fetch
 */

(function () {
    if (window.__DEEPSEEK_MONITOR_ACTIVATED__) return;
    window.__DEEPSEEK_MONITOR_ACTIVATED__ = true;

    console.log('[DeepSeek Capture] Hooking XHR and Fetch for real-time capture');

    const OriginalXHR = window.XMLHttpRequest;
    const originalFetch = window.fetch;

    // Helper to send updates back to content script
    const sendUpdate = (streamData, isComplete = false) => {
        window.postMessage({
            type: isComplete ? 'DEEPSEEK_STREAM_CAPTURED' : 'DEEPSEEK_STREAM_PARTIAL',
            payload: streamData
        }, '*');
    };

    // --- XHR HOOK ---
    window.XMLHttpRequest = function () {
        const xhr = new OriginalXHR();
        const originalOpen = xhr.open;
        const originalSend = xhr.send;

        let requestUrl = '';
        let streamId = null;
        let streamData = null;

        xhr.open = function (method, url) {
            requestUrl = url;
            return originalOpen.apply(this, arguments);
        };

        xhr.send = function (body) {
            if (requestUrl.includes('/api/v0/chat/completion')) {
                console.log('[DeepSeek Capture] Chat Request Payload:', body);
                let requestData = null;
                try { requestData = JSON.parse(body); } catch (e) { }

                streamId = 'deepseek_' + (requestData?.chat_session_id || 'new') + '_' + Date.now();
                streamData = {
                    streamId: streamId,
                    sessionId: requestData?.chat_session_id || 'unknown',
                    prompt: requestData?.prompt || '',
                    timestamp: new Date().toISOString(),
                    chunks: [],
                    fullText: '',
                    thinkingText: '',
                    responseText: '',
                    events: [],
                    isComplete: false
                };

                let lastLen = 0;
                let fragmentType = null;
                let lineBuffer = '';

                const processBuffer = (responseText) => {
                    const newData = responseText.substring(lastLen);
                    lastLen = responseText.length;
                    if (!newData) return;

                    lineBuffer += newData;
                    const lines = lineBuffer.split('\n');
                    lineBuffer = lines.pop(); // Keep partial line
                    for (const line of lines) {
                        if (line.startsWith('event:')) {
                            streamData.events.push(line.slice(6).trim());
                            continue;
                        }
                        if (!line.startsWith('data:')) continue;
                        const data = line.slice(5).trim();
                        if (!data) continue;

                        try {
                            const parsed = JSON.parse(data);
                            streamData.chunks.push(parsed);

                            // Fragment detection and initial content extraction
                            if (parsed.v?.response?.fragments) {
                                const frags = parsed.v.response.fragments;
                                if (frags.length > 0) {
                                    fragmentType = frags[frags.length - 1].type;
                                    frags.forEach(f => {
                                        if (f.content && typeof f.content === 'string') {
                                            streamData.fullText += f.content;
                                            if (f.type === 'THINK') streamData.thinkingText += f.content;
                                            else if (f.type === 'RESPONSE') streamData.responseText += f.content;
                                        }
                                    });
                                }
                            }
                            if (parsed.p === 'response/fragments' && parsed.o === 'APPEND') {
                                if (Array.isArray(parsed.v) && parsed.v.length > 0) {
                                    fragmentType = parsed.v[parsed.v.length - 1].type;
                                    parsed.v.forEach(f => {
                                        if (f.content && typeof f.content === 'string') {
                                            streamData.fullText += f.content;
                                            if (f.type === 'THINK') streamData.thinkingText += f.content;
                                            else if (f.type === 'RESPONSE') streamData.responseText += f.content;
                                        }
                                    });
                                }
                            }

                            // Fallback: Default to RESPONSE if we have content but type is unknown
                            if (fragmentType === null && (parsed.v || parsed.p?.includes('content'))) {
                                fragmentType = 'RESPONSE';
                            }

                            // Text extraction (Filter out non-content strings like "FINISHED" from response/status)
                            const textSource = (typeof parsed.v === 'string') ? parsed.v :
                                (parsed.p?.includes('fragments/-1/content') ? parsed.v : null);

                            if (typeof textSource === 'string') {
                                const isContent = !parsed.p || parsed.p.includes('content');
                                if (isContent) {
                                    streamData.fullText += textSource;
                                    if (fragmentType === 'THINK') streamData.thinkingText += textSource;
                                    else if (fragmentType === 'RESPONSE') streamData.responseText += textSource;
                                }
                            }
                        } catch (e) { }
                    }
                    sendUpdate(streamData, false);
                };

                xhr.addEventListener('progress', () => processBuffer(xhr.responseText));
                xhr.addEventListener('readystatechange', () => {
                    if (xhr.readyState >= 3) processBuffer(xhr.responseText);
                });
                xhr.addEventListener('load', () => {
                    processBuffer(xhr.responseText);
                    streamData.isComplete = true;
                    sendUpdate(streamData, true);
                });
            }

            if (requestUrl.includes('create_pow_challenge')) {
                xhr.addEventListener('load', () => {
                    console.log('[DeepSeek Capture] PoW Response:', xhr.responseText);
                });
            }
            return originalSend.apply(this, arguments);
        };
        return xhr;
    };

    // --- FETCH HOOK ---
    window.fetch = async function (...args) {
        const response = await originalFetch(...args);
        const url = typeof args[0] === 'string' ? args[0] : args[0].url;

        if (url.includes('/api/v0/chat/completion')) {
            if (args[1]?.body) console.log('[DeepSeek Capture] Chat Fetch Request Payload:', args[1].body);
            const clonedResponse = response.clone();
            const reader = clonedResponse.body.getReader();
            const decoder = new TextDecoder();

            let requestData = null;
            try {
                if (args[1]?.body) requestData = JSON.parse(args[1].body);
            } catch (e) { }

            const streamId = 'deepseek_' + (requestData?.chat_session_id || 'new') + '_' + Date.now();
            const streamData = {
                streamId: streamId,
                sessionId: requestData?.chat_session_id || 'unknown',
                prompt: requestData?.prompt || '',
                timestamp: new Date().toISOString(),
                chunks: [],
                fullText: '',
                thinkingText: '',
                responseText: '',
                events: [],
                isComplete: false
            };

            let fragmentType = null;
            let buffer = '';

            // Async generator style reading
            (async () => {
                try {
                    while (true) {
                        const { done, value } = await reader.read();
                        if (done) break;

                        buffer += decoder.decode(value, { stream: true });
                        const lines = buffer.split('\n');
                        buffer = lines.pop();

                        for (const line of lines) {
                            if (line.startsWith('event:')) {
                                streamData.events.push(line.slice(6).trim());
                                continue;
                            }
                            if (!line.startsWith('data:')) continue;
                            const data = line.slice(5).trim();
                            if (!data) continue;

                            try {
                                const parsed = JSON.parse(data);
                                streamData.chunks.push(parsed);

                                if (parsed.v?.response?.fragments) {
                                    const frags = parsed.v.response.fragments;
                                    if (frags.length > 0) {
                                        fragmentType = frags[frags.length - 1].type;
                                        frags.forEach(f => {
                                            if (f.content && typeof f.content === 'string') {
                                                streamData.fullText += f.content;
                                                if (f.type === 'THINK') streamData.thinkingText += f.content;
                                                else if (f.type === 'RESPONSE') streamData.responseText += f.content;
                                            }
                                        });
                                    }
                                }
                                if (parsed.p === 'response/fragments' && parsed.o === 'APPEND') {
                                    if (Array.isArray(parsed.v) && parsed.v.length > 0) {
                                        fragmentType = parsed.v[parsed.v.length - 1].type;
                                        parsed.v.forEach(f => {
                                            if (f.content && typeof f.content === 'string') {
                                                streamData.fullText += f.content;
                                                if (f.type === 'THINK') streamData.thinkingText += f.content;
                                                else if (f.type === 'RESPONSE') streamData.responseText += f.content;
                                            }
                                        });
                                    }
                                }

                                // Fallback: Default to RESPONSE if we have content but type is unknown
                                if (fragmentType === null && (parsed.v || parsed.p?.includes('content'))) {
                                    fragmentType = 'RESPONSE';
                                }

                                // Text extraction (Filter out non-content strings like "FINISHED" from response/status)
                                const textSource = (typeof parsed.v === 'string') ? parsed.v :
                                    (parsed.p?.includes('fragments/-1/content') ? parsed.v : null);

                                if (typeof textSource === 'string') {
                                    const isContent = !parsed.p || parsed.p.includes('content');
                                    if (isContent) {
                                        streamData.fullText += textSource;
                                        if (fragmentType === 'THINK') streamData.thinkingText += textSource;
                                        else if (fragmentType === 'RESPONSE') streamData.responseText += textSource;
                                    }
                                }
                            } catch (e) { }
                        }
                        sendUpdate(streamData, false);
                    }
                    streamData.isComplete = true;
                    sendUpdate(streamData, true);
                } catch (err) {
                    console.error('[DeepSeek Capture] Fetch stream error:', err);
                }
            })();
        }

        if (url.includes('create_pow_challenge')) {
            const clone = response.clone();
            clone.text().then(text => console.log('[DeepSeek Capture] Fetch PoW Response:', text));
        }
        return response;
    };
})();
