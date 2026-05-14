/**
 * DeepSeek Prompt Injector - Extension Integrated Version
 */
(function () {
    if (window.__DEEPSEEK_INJECTOR_ACTIVATED__) return;
    window.__DEEPSEEK_INJECTOR_ACTIVATED__ = true;

    const SELECTORS = {
        textarea: 'textarea[placeholder*="Message DeepSeek"], textarea._27c9245, .ds-scroll-area textarea, textarea',
        sendButton: 'div[role="button"]._7436101, div[role="button"].bcc55ca1, .ds-icon-button:has(svg path[d*="M8.3125"]), [aria-label*="Send"], [aria-label*="gửi"]'
    };

    async function sleep(ms) {
        return new Promise(resolve => setTimeout(resolve, ms));
    }

    async function injectPro(promptText) {
        const textarea = document.querySelector(SELECTORS.textarea);
        if (!textarea) {
            console.error("❌ DeepSeek Textarea not found!");
            return;
        }

        console.log("🔍 Injecting prompt:", promptText.substring(0, 50) + '...');

        // ========================================
        // IMAGE EXTRACTION & PASTE MOCKING
        // ========================================
        let imageUrls = [];
        promptText = promptText.replace(/\[OPENCLAW_IMAGE:\s*(data:image\/[^;]+;base64,[^\]]+)\]/g, (match, url) => {
            imageUrls.push(url);
            return "";
        }).trim();

        textarea.focus();
        textarea.click();
        await sleep(100);

        if (imageUrls.length > 0) {
            console.log("🎨 Pasting Image...");
            for (const dataUrl of imageUrls) {
                try {
                    const arr = dataUrl.split(',');
                    const mime = arr[0].match(/:(.*?);/)[1];
                    const bstr = atob(arr[1]);
                    let n = bstr.length;
                    const u8arr = new Uint8Array(n);
                    while (n--) {
                        u8arr[n] = bstr.charCodeAt(n);
                    }
                    const blob = new Blob([u8arr], { type: mime });
                    const ext = mime.split('/')[1] || "png";
                    const file = new File([blob], `image.${ext}`, { type: mime });

                    const dt = new DataTransfer();
                    dt.items.add(file);

                    const pasteEvent = new ClipboardEvent('paste', {
                        bubbles: true,
                        cancelable: true,
                        clipboardData: dt
                    });

                    textarea.dispatchEvent(pasteEvent);
                    await sleep(500);
                } catch (err) {
                    console.error("❌ Failed to paste image:", err);
                }
            }
        }

        // --- METHOD 1: execCommand (Most reliable for React) ---
        if (promptText) {
            textarea.select();
            const success = document.execCommand('insertText', false, promptText);

            if (!success) {
                console.warn("⚠️ Method 1 failed, trying Method 2...");
                try {
                    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value").set;
                    nativeSetter.call(textarea, promptText);
                } catch (e) {
                    textarea.value = promptText;
                }
            }

            // Trigger events
            const eventTypes = ['focus', 'keydown', 'keypress', 'input', 'keyup', 'change', 'blur'];
            eventTypes.forEach(type => {
                const event = new Event(type, { bubbles: true, cancelable: true });
                if (type.startsWith('key')) {
                    Object.defineProperty(event, 'key', { value: 'a' });
                    Object.defineProperty(event, 'keyCode', { value: 65 });
                }
                textarea.dispatchEvent(event);
            });
        }

        // Wait for system to process (DeepSeek disables send button while uploading)
        let maxWaitTime = imageUrls.length > 0 ? 15000 : 2000;
        let pollInterval = 250;
        let elapsed = 0;

        await sleep(300); // base wait

        let sendBtn = document.querySelector(SELECTORS.sendButton);
        while (elapsed < maxWaitTime) {
            sendBtn = document.querySelector(SELECTORS.sendButton);
            if (sendBtn) {
                let isDisabled = sendBtn.classList.contains('ds-icon-button--disabled') || sendBtn.getAttribute('aria-disabled') === 'true' || sendBtn.hasAttribute('disabled');
                if (!isDisabled) {
                    console.log("🚀 Send button is active.");
                    break;
                }
            }
            await sleep(pollInterval);
            elapsed += pollInterval;
        }

        if (sendBtn) {
            // Highlight it first
            sendBtn.style.outline = "4px solid #3b82f6";

            if (sendBtn.classList.contains('ds-icon-button--disabled') || sendBtn.getAttribute('aria-disabled') === 'true') {
                sendBtn.classList.remove('ds-icon-button--disabled');
                sendBtn.setAttribute('aria-disabled', 'false');
                sendBtn.removeAttribute('disabled');
            }

            console.log("🚀 Clicking Send button...");
            await sleep(200); // Small buffer before click
            sendBtn.click();
        }

        // Signal completion back to worker content script
        window.postMessage({ type: "DEEPSEEK_INJECTION_DONE" }, "*");
    }

    // Listen for messages from content.js
    window.addEventListener('message', (event) => {
        if (event.source !== window) return;
        if (event.data?.type === 'DEEPSEEK_PROMPT_SEND') {
            injectPro(event.data.text);
        }
    });

    console.log("%c🚀 DeepSeek Prompt Injector Ready", "color: #3b82f6; font-weight: bold;");
})();
