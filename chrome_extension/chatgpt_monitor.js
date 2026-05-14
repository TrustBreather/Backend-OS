// ============================================================================
// CHATGPT STREAMING MONITOR
// Captures user messages and GPT streaming responses from ChatGPT
// ============================================================================

(function () {
    'use strict';

    if (window.chatgptMonitor) {
        console.log('%c[ChatGPT Monitor] ⚠️ Already initialized, skipping injection.', 'color: #FF9800; font-weight: bold;');
        return;
    }

    // ========================================================================
    // CONFIGURATION
    // ========================================================================

    const CONFIG = {
        TARGET_ENDPOINT: '/backend-api/f/conversation',
        LOG_PREFIX: '[ChatGPT Monitor]',
        ENABLED: true,      // Cần để chạy Logic Harvesting
        LOGS_ENABLED: false, // Mặc định tắt hiển thị console để sạch sẽ
        COLORS: {
            user: '#4CAF50',
            assistant: '#2196F3',
            system: '#FF9800',
            error: '#F44336'
        }
    };

    if (CONFIG.LOGS_ENABLED) {
        console.log('[ChatGPT Monitor] Initializing...');
    }

    // ========================================================================
    // SSE PARSER
    // ========================================================================

    class SSEParser {
        constructor() {
            this.buffer = '';
        }

        parse(chunk) {
            this.buffer += chunk;
            const events = [];
            const lines = this.buffer.split('\n');

            // Keep last incomplete line in buffer
            this.buffer = lines.pop() || '';

            let currentEvent = { event: 'message', data: '' };

            for (const line of lines) {
                if (line.startsWith('event:')) {
                    if (currentEvent.data) {
                        events.push({ ...currentEvent });
                    }
                    currentEvent = { event: line.slice(6).trim(), data: '' };
                } else if (line.startsWith('data:')) {
                    const data = line.slice(5).trim();
                    if (currentEvent.data) {
                        currentEvent.data += '\n' + data;
                    } else {
                        currentEvent.data = data;
                    }
                } else if (line === '') {
                    if (currentEvent.data) {
                        events.push({ ...currentEvent });
                        currentEvent = { event: 'message', data: '' };
                    }
                }
            }

            return events;
        }
    }

    // ========================================================================
    // CONVERSATION TRACKER
    // ========================================================================

    class ConversationTracker {
        constructor() {
            this.conversations = new Map();
        }

        startConversation(conversationId, userMessage) {
            this.conversations.set(conversationId, {
                id: conversationId,
                userMessage: userMessage,
                assistantMessage: '',
                chunks: [],
                metadata: {},
                startTime: Date.now()
            });
        }

        appendChunk(conversationId, chunk) {
            const conv = this.conversations.get(conversationId);
            if (!conv) return;

            conv.chunks.push(chunk);
            conv.assistantMessage += chunk;

            // ARCHITECTURAL NOTE: emitPartial reuses the same cleaned chunk text
            // that is being aggregated for the final harvest. This ensures 
            // 100% consistency between the live stream and the final result.
            emitPartial(conversationId);
        }

        updateMetadata(conversationId, metadata) {
            const conv = this.conversations.get(conversationId);
            if (!conv) return;

            conv.metadata = { ...conv.metadata, ...metadata };
        }

        finishConversation(conversationId) {
            const conv = this.conversations.get(conversationId);
            if (!conv) return null;

            conv.endTime = Date.now();
            conv.duration = conv.endTime - conv.startTime;

            return conv;
        }

        getConversation(conversationId) {
            return this.conversations.get(conversationId);
        }
    }

    const tracker = new ConversationTracker();

    // ========================================================================
    // SWARM INTEGRATION: Emit completion event
    // ========================================================================

    function emitDone(actualConversationId) {
        try {
            const conv = tracker.getConversation(actualConversationId);
            const text = (conv?.assistantMessage || "").trim();
            if (!text) return;

            window.postMessage({
                type: "SWARM_MONITOR_DONE",
                conversationId: actualConversationId,
                text: text
            }, "*");

            console.log('[ChatGPT Monitor] 🚀 Emitted SWARM_MONITOR_DONE to content script');
        } catch (e) {
            console.error('[ChatGPT Monitor] Failed to emit done event:', e);
        }
    }

    let lastPartialTs = 0;
    function emitPartial(actualConversationId) {
        const now = Date.now();
        if (now - lastPartialTs < 200) return; // Throttle to 5Hz
        lastPartialTs = now;

        try {
            const conv = tracker.getConversation(actualConversationId);
            const text = (conv?.assistantMessage || "").trim();
            if (!text) return;

            window.postMessage({
                type: "SWARM_MONITOR_PARTIAL",
                conversationId: actualConversationId,
                text: text
            }, "*");
        } catch (e) { }
    }

    // ========================================================================
    // LOGGING UTILITIES
    // ========================================================================

    function logStyled(role, message, data = null) {
        if (!CONFIG.LOGS_ENABLED) return;
        const color = CONFIG.COLORS[role] || '#666';
        const timestamp = new Date().toLocaleTimeString();

        console.log(
            `%c${CONFIG.LOG_PREFIX} [${timestamp}] ${role.toUpperCase()}`,
            `color: ${color}; font-weight: bold;`,
            message
        );

        if (data) {
            console.log('%cData:', 'color: #999; font-style: italic;', data);
        }
    }

    function displayConversation(conv) {
        if (!CONFIG.QUIET_MODE && !CONFIG.LOGS_ENABLED) return; // Only show if logs enabled
        console.group(`%c💬 Conversation: ${conv.id}`, 'font-size: 14px; font-weight: bold;');

        console.log('%c👤 User:', 'color: #4CAF50; font-weight: bold;');
        console.log(conv.userMessage);

        console.log('%c🤖 Assistant:', 'color: #2196F3; font-weight: bold;');
        console.log(conv.assistantMessage);

        console.log('%c📊 Metadata:', 'color: #FF9800; font-weight: bold;');
        console.log({
            duration: `${conv.duration}ms`,
            chunks: conv.chunks.length,
            model: conv.metadata.model_slug,
            ...conv.metadata
        });

        console.groupEnd();
    }

    // ========================================================================
    // FETCH HOOK
    // ========================================================================

    const originalFetch = window.fetch;

    window.fetch = async function (...args) {
        const [url, options] = args;


        // Check if this is a ChatGPT conversation request
        if (CONFIG.ENABLED && typeof url === 'string' && url.includes(CONFIG.TARGET_ENDPOINT)) {
            logStyled('system', '🎯 Intercepted ChatGPT conversation request', url);

            // Parse request body to get user message
            let userMessage = '';
            let conversationId = null;

            try {
                if (options && options.body) {
                    const body = JSON.parse(options.body);

                    // Extract user message
                    if (body.messages && body.messages.length > 0) {
                        const lastMessage = body.messages[body.messages.length - 1];
                        if (lastMessage.content && lastMessage.content.parts) {
                            userMessage = lastMessage.content.parts.join(' ');
                        }
                    }

                    conversationId = body.conversation_id || 'new';

                    logStyled('user', userMessage, {
                        conversationId,
                        model: body.model
                    });
                }
            } catch (e) {
                console.error(`${CONFIG.LOG_PREFIX} Failed to parse request:`, e);
            }

            // Call original fetch
            const response = await originalFetch(...args);

            // Clone response to read body
            const clonedResponse = response.clone();

            // Process streaming response
            processStreamingResponse(clonedResponse, conversationId, userMessage);

            return response;
        }

        // Not a ChatGPT request, pass through
        return originalFetch(...args);
    };

    // ========================================================================
    // STREAMING RESPONSE PROCESSOR
    // ========================================================================

    async function processStreamingResponse(response, conversationId, userMessage) {
        try {
            const reader = response.body.getReader();
            const decoder = new TextDecoder();
            const parser = new SSEParser();

            let actualConversationId = conversationId;
            let messageId = null;
            let doneMarkerReceived = false;
            let conversationInitialized = false; // Add flag to track initialization

            // ====================================================================
            // SWARM INTEGRATION: Emit completion event
            // ====================================================================

            // Helper to process events (extracted for reuse)
            const handleEvents = (events) => {
                for (const event of events) {
                    try {
                        // Check for [DONE] marker - just flag it, don't finish yet
                        if (event.data === '[DONE]') {
                            logStyled('system', '✅ [DONE] marker received (will finish when stream ends)');
                            doneMarkerReceived = true;
                            continue;
                        }

                        const data = JSON.parse(event.data);

                        // Log event type for debugging
                        if (data.type) {
                            const eventColors = {
                                'resume_conversation_token': '#9C27B0',
                                'input_message': '#4CAF50',
                                'message_marker': '#FF9800',
                                'server_ste_metadata': '#2196F3',
                                'title_generation': '#00BCD4',
                                'conversation_detail_metadata': '#FF5722',
                                'message_stream_complete': '#8BC34A'
                            };

                            const color = eventColors[data.type] || '#666';
                            console.log(`%c[Event] ${data.type}`, `color: ${color}; font-weight: bold;`);
                        }

                        // Extract conversation ID from response and initialize ONCE per stream
                        if (data.conversation_id) {
                            actualConversationId = data.conversation_id;

                            // Force start/reset conversation for this NEW stream if not yet initialized in this closure
                            if (!conversationInitialized) {
                                logStyled('system', '🔄 Starting new turn for conversation', actualConversationId);
                                tracker.startConversation(actualConversationId, userMessage);
                                conversationInitialized = true;
                            }
                        }

                        // Handle different event types
                        if (event.event === 'delta') {
                            // 1. FORMAT A & B: Direct string chunk
                            // This includes the new simplified format {"v": "chunk"}
                            // and the verbose top-level append format {"o": "append", "v": "chunk"}
                            if (data.v && typeof data.v === 'string') {
                                tracker.appendChunk(actualConversationId, data.v);
                                if (CONFIG.LOGS_ENABLED) {
                                    console.log(
                                        `%c[Delta] Chunk:`,
                                        'color: #2196F3; font-style: italic;',
                                        data.v
                                    );
                                }
                                return; // Text handled, skip patch check
                            }

                            // 2. FORMAT C: Patch array (Old/Subsequent format)
                            // Recover patches even if 'o' is missing (common in modern ChatGPT streams)
                            const patches = data.o === 'patch' ? data.v : (Array.isArray(data.v) ? data.v : null);

                            if (patches) {
                                for (const op of patches) {
                                    // Check for text update in patch
                                    if (op.p === '/message/content/parts/0' && typeof op.v === 'string' && op.v.length > 0) {
                                        tracker.appendChunk(actualConversationId, op.v);
                                        if (CONFIG.LOGS_ENABLED) {
                                            console.log(
                                                `%c[Patch] ⚠️ Text recovered:`,
                                                'color: #FF9800; font-weight: bold;',
                                                op.v
                                            );
                                        }
                                    }

                                    // Check for end_turn
                                    if (op.p === '/message/end_turn' && op.v === true) {
                                        if (CONFIG.LOGS_ENABLED) {
                                            console.log(
                                                `%c[Delta] ⚠️ PATCH - end_turn: true (Message completed)`,
                                                'color: #FF9800; font-weight: bold; font-size: 14px;'
                                            );
                                        }
                                    }
                                }
                            }
                        }
                        else if (data.type === 'server_ste_metadata') {
                            // Metadata
                            tracker.updateMetadata(actualConversationId, data.metadata);
                            console.log(
                                `%c[Metadata] Server STE:`,
                                'color: #2196F3; font-weight: bold;',
                                {
                                    model: data.metadata?.model_slug,
                                    region: data.metadata?.cluster_region,
                                    plan: data.metadata?.plan_type
                                }
                            );
                        } else if (data.type === 'conversation_detail_metadata') {
                            console.log(
                                `%c[Metadata] Conversation Details:`,
                                'color: #FF5722; font-weight: bold;',
                                {
                                    limits: data.limits_progress?.length || 0,
                                    model: data.default_model_slug
                                }
                            );
                        } else if (data.type === 'message_stream_complete') {
                            console.log(
                                `%c[Stream] ⚠️ message_stream_complete - Stream finishing...`,
                                'color: #8BC34A; font-weight: bold; font-size: 14px;'
                            );
                            // SWARM: Emit completion (backup signal if [DONE] is missed)
                            emitDone(actualConversationId);
                        } else if (data.type === 'input_message') {
                            // User message echo (more reliable than request body)
                            if (data.input_message && data.input_message.content) {
                                const parts = data.input_message.content.parts || [];
                                const fullMessage = parts.join(' ');

                                const conv = tracker.getConversation(actualConversationId);
                                if (conv) {
                                    conv.userMessage = fullMessage;
                                }
                            }
                        }

                    } catch (e) {
                        // Not JSON or parsing error, skip
                    }
                }
            };

            while (true) {
                const { done, value } = await reader.read();

                if (done) {
                    // FLUSH 1: Flush TextDecoder (get any remaining bytes)
                    const remainingText = decoder.decode(); // Flush internal buffer
                    if (remainingText) {
                        console.log('%c[ChatGPT Monitor] ⚠️ Flushing TextDecoder buffer:', 'color: #FF9800', remainingText);
                        const events = parser.parse(remainingText);
                        handleEvents(events);
                    }

                    // FLUSH 2: Flush SSEParser (ensure incomplete lines are processed)
                    const finalEvents = parser.parse('\n\n');
                    if (finalEvents.length > 0) {
                        console.log('%c[ChatGPT Monitor] ⚠️ Flushing SSE buffer...', 'color: #FF9800');
                        handleEvents(finalEvents);
                    }

                    if (doneMarkerReceived || finalEvents.length > 0 || remainingText) {
                        const conv = tracker.finishConversation(actualConversationId);
                        if (conv) {
                            console.log('%c' + '='.repeat(80), 'color: #4CAF50;');
                            console.log('%c🎉 FINAL RESPONSE CAPTURED!', 'color: #4CAF50; font-size: 16px; font-weight: bold;');
                            console.log('%c' + '='.repeat(80), 'color: #4CAF50;');
                            displayConversation(conv);

                            // Store last conversation for easy access
                            window.chatgptMonitor._lastConversation = conv;
                            console.log('%c💡 Tip: Use chatgptMonitor.getLastResponse() to get final text', 'color: #999; font-style: italic;');

                            // Added: SWARM integration
                            emitDone(actualConversationId);
                        }
                    }
                    break;
                }

                const chunk = decoder.decode(value, { stream: true });
                const events = parser.parse(chunk);
                handleEvents(events);
            }

        } catch (error) {
            logStyled('error', 'Failed to process streaming response', error);
        }
    }

    // ========================================================================
    // GLOBAL API
    // ========================================================================

    window.chatgptMonitor = {
        _lastConversation: null,

        // Added: Control methods
        enable: () => { CONFIG.ENABLED = true; console.log('%c[ChatGPT Monitor] ✅ Logic Harvesting: ON', 'color: #4CAF50; font-weight: bold;'); },
        disable: () => { CONFIG.ENABLED = false; console.log('%c[ChatGPT Monitor] 🛑 Logic Harvesting: OFF', 'color: #F44336; font-weight: bold;'); },
        verbose: () => { CONFIG.LOGS_ENABLED = true; console.log('%c[ChatGPT Monitor] 📢 Console Logs: ON', 'color: #2196F3; font-weight: bold;'); },
        quiet: () => { CONFIG.LOGS_ENABLED = false; console.log('%c[ChatGPT Monitor] 🤫 Console Logs: OFF', 'color: #9E9E9E; font-weight: bold;'); },
        isEnabled: () => CONFIG.ENABLED,
        isVerbose: () => CONFIG.LOGS_ENABLED,

        getConversations: () => Array.from(tracker.conversations.values()),
        getConversation: (id) => tracker.getConversation(id),
        clearConversations: () => tracker.conversations.clear(),

        // Get last conversation
        getLastConversation: () => window.chatgptMonitor._lastConversation,

        // Get last response text only
        getLastResponse: () => {
            const conv = window.chatgptMonitor._lastConversation;
            return conv ? conv.assistantMessage : null;
        },

        // Copy last response to clipboard
        copyLastResponse: () => {
            const text = window.chatgptMonitor.getLastResponse();
            if (text) {
                navigator.clipboard.writeText(text).then(() => {
                    console.log('%c✅ Copied to clipboard!', 'color: #4CAF50; font-weight: bold;');
                    console.log(text);
                }).catch(err => {
                    console.error('Failed to copy:', err);
                });
            } else {
                console.log('%c❌ No response to copy', 'color: #F44336;');
            }
        },

        // Export conversation as JSON
        exportConversation: (id) => {
            const conv = tracker.getConversation(id);
            if (!conv) return null;

            return {
                user: conv.userMessage,
                assistant: conv.assistantMessage,
                metadata: conv.metadata,
                duration: conv.duration
            };
        },

        // Export all conversations
        exportAll: () => {
            return Array.from(tracker.conversations.values()).map(conv => ({
                id: conv.id,
                user: conv.userMessage,
                assistant: conv.assistantMessage,
                metadata: conv.metadata,
                duration: conv.duration
            }));
        }
    };

    if (CONFIG.LOGS_ENABLED) {
        console.log('%c✅ ChatGPT Monitor Ready! (Quiet Mode: Sử dụng chatgptMonitor.verbose() để xem log)', 'color: #4CAF50; font-size: 14px; font-weight: bold;');
        console.log('%cAPI: window.chatgptMonitor', 'color: #999; font-style: italic;');
        console.log('%cCommands:', 'color: #2196F3; font-weight: bold;');
        console.log('  chatgptMonitor.verbose() / .quiet() - Bật/Tắt hiển thị log');
        console.log('  chatgptMonitor.enable() / .disable() - Bật/Tắt hoàn toàn logic bắt tin');
        console.log('  chatgptMonitor.getLastResponse() - Lấy text kết quả cuối');
        console.log('  chatgptMonitor.getConversations() - Get all conversations');
        console.log('  chatgptMonitor.exportAll() - Export all as JSON');
    }

})();
