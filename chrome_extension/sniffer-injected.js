/**
 * GEMINI OMNI-CHANNEL SNIFFER - v12 (Deep Search Fix)
 * Modified for extension injection: posts messages instead of just logging.
 */
(function () {
    if (window.__GEMINI_SNIFFER_ACTIVATED__) return;
    window.__GEMINI_SNIFFER_ACTIVATED__ = true;

    const VERBOSE = true;
    const BLOCK_ADS = true;
    const ADS_DOMAINS = ['googleadservices.com', 'pagead', 'doubleclick', 'ga-audiences', 'play.google.com/log'];

    const LOG_STYLE = {
        INIT: "background: #bada55; color: #222; font-size: 14px; font-weight: bold; padding: 5px;",
        HOOK: "color: #ff00ff; font-weight: bold;",
        TEXT: "color: #00ffff; background: #333; padding: 4px; border-left: 3px solid #00ffff; font-family: monospace;"
    };

    console.warn("%c[Injected Sniffer] ACTIVATED", LOG_STYLE.INIT);

    class GeminiStreamProcessor {
        constructor() {
            this.buffer = "";
            this.decoder = new TextDecoder();
            this.pendingText = null;
            this.logTimeout = null;
            this.lastLoggedText = "";
        }

        process(chunk) {
            if (!chunk) return;
            const text = typeof chunk === 'string' ? chunk : this.decoder.decode(chunk, { stream: true });
            this.buffer += text;

            const parts = this.buffer.split('\n');

            if (this.buffer.length > 2000000) {
                this.buffer = "";
                return;
            }
            this.buffer = parts.pop();

            for (const part of parts) {
                this.tryParse(part);
            }
        }

        tryParse(line) {
            line = line.trim();
            if (line.startsWith(")]}'")) {
                line = line.substring(4);
            }
            if (!line) return;

            try {
                if ((line.startsWith('[') && line.endsWith(']')) || (line.startsWith('{') && line.endsWith('}'))) {
                    const data = JSON.parse(line);
                    const extracted = this.extractTextDeep(data);
                    if (extracted) {
                        this.scheduleLog(extracted);
                    }
                }
            } catch (e) { }
        }

        extractTextDeep(data, depth = 0) {
            if (!data || depth > 20) return null;

            if (typeof data === 'string') {
                if ((data.startsWith('[') && data.endsWith(']')) || (data.startsWith('{') && data.endsWith('}'))) {
                    try {
                        const parsed = JSON.parse(data);
                        return this.extractTextDeep(parsed, depth + 1);
                    } catch (e) { }
                }

                if (data.length > 40 && data.includes(' ') && !data.startsWith('http') && !data.includes('wrb.fr')) {
                    if (data.includes('SWML_DESCRIPTION')) return null;
                    return data;
                }
                return null;
            }

            if (Array.isArray(data)) {
                // GENERIC FILTER: If this array contains the location tag, ignore the whole thing.
                if (data.includes("SWML_DESCRIPTION_FROM_YOUR_INTERNET_ADDRESS")) {
                    return null;
                }

                for (let i = 0; i < data.length; i++) {
                    const res = this.extractTextDeep(data[i], depth + 1);
                    if (res) return res;
                }
            }

            if (typeof data === 'object') {
                for (const key in data) {
                    const res = this.extractTextDeep(data[key], depth + 1);
                    if (res) return res;
                }
            }

            return null;
        }

        scheduleLog(text) {
            if (text === this.lastLoggedText) return;
            this.pendingText = text;

            if (this.logTimeout) clearTimeout(this.logTimeout);

            this.logTimeout = setTimeout(() => {
                this.commitLog();
            }, 2000);
        }

        finalize() {
            if (this.logTimeout) clearTimeout(this.logTimeout);
            this.commitLog();
        }

        /**
         * Cleans Markdown formatting for a "beautiful" console output,
         * while protecting the integrity of code blocks.
         */
        cleanMarkdown(text) {
            if (!text) return "";

            // 1. SPLIT INTO SEGMENTS: Isolate code blocks (```[\s\S]*?```) from regular text.
            const segments = text.split(/(```[\s\S]*?```)/g);

            return segments.map(seg => {
                if (seg.startsWith("```")) return seg;

                // 2. CLEAN REGULAR TEXT: Strip "ugly" Markdown markers but keep the wording.
                return seg
                    .replace(/\*\*\*(.*?)\*\*\*/g, "$1") // Bold + Italic -> Text only
                    .replace(/\*\*(.*?)\*\*/g, "$1")    // Bold -> Text only
                    .replace(/\*(.*?)\*/g, "$1")         // Single asterisk (Italic) -> Text only
                    .replace(/###\s+/g, "")              // H3 Headers -> Plain Text
                    .replace(/##\s+/g, "")               // H2 Headers
                    .replace(/#\s+/g, "")                // H1 Headers
                    .replace(/^---\s*$/gm, "---")        // Simplify long horizontal rules
                    .replace(/_{2,}(.*?)_{2,}/g, "$1")  // Bold with underscores
                    .replace(/_(.*?)_/g, "$1")           // Single underscore (Italic) -> Text only
                    .replace(/^\s*[-*+]\s+/gm, "• ")     // Standardize bullet points
                    .replace(/`{1,2}(.*?)`{1,2}/g, "$1"); // Inline code ticks (single `)
            }).join("");
        }

        commitLog() {
            if (this.pendingText && this.pendingText !== this.lastLoggedText) {
                const payload = {
                    source: "GEMINI_SNIFFER",
                    type: "FINAL_TEXT",
                    text: this.pendingText, // Keep raw text for harvesting
                    ts: Date.now()
                };

                // Gửi ra content-script (bridge)
                window.postMessage(payload, "*");

                if (VERBOSE) {
                    const cleanedText = this.cleanMarkdown(this.pendingText);
                    console.log(`%c[Gemini Sniffer]: ${cleanedText}`, LOG_STYLE.TEXT);
                }

                this.lastLoggedText = this.pendingText;
                this.pendingText = null;
            }
        }
    }

    const originalFetch = window.fetch;
    window.fetch = async function (...args) {
        const url = typeof args[0] === 'string' ? args[0] : args[0]?.url;

        if (BLOCK_ADS && ADS_DOMAINS.some(d => url.includes(d))) {
            return new Response(null, { status: 204 });
        }

        const response = await originalFetch.apply(window, args);

        if (url.includes('batchexecute') || url.includes('StreamGenerate')) {
            if (VERBOSE) console.log(`%c[Fetch Hook] ${url.slice(0, 60)}...`, LOG_STYLE.HOOK);

            const clone = response.clone();
            const reader = clone.body.getReader();
            const processor = new GeminiStreamProcessor();

            (async () => {
                try {
                    while (true) {
                        const { done, value } = await reader.read();
                        if (done) {
                            processor.finalize();
                            break;
                        }
                        processor.process(value);
                    }
                } catch (e) { }
            })();
        }

        return response;
    };

    const originalOpen = XMLHttpRequest.prototype.open;
    const originalSend = XMLHttpRequest.prototype.send;

    XMLHttpRequest.prototype.open = function (method, url) {
        this._url = url;
        return originalOpen.apply(this, arguments);
    };

    XMLHttpRequest.prototype.send = function (body) {
        if (this._url && (this._url.includes('batchexecute') || this._url.includes('StreamGenerate'))) {
            if (VERBOSE) console.log(`%c[XHR Hook] ${this._url.slice(0, 60)}...`, LOG_STYLE.HOOK);

            const processor = new GeminiStreamProcessor();
            let lastLen = 0;

            this.addEventListener('progress', () => {
                const newData = this.responseText.substring(lastLen);
                lastLen = this.responseText.length;
                processor.process(newData);
            });

            this.addEventListener('load', () => {
                processor.finalize();
            });
        }
        return originalSend.apply(this, arguments);
    };

})();
