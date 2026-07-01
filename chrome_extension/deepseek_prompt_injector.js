/**
 * DeepSeek Prompt Injector - Extension Integrated Version
 */
(function () {
    if (window.__DEEPSEEK_INJECTOR_ACTIVATED__) return;
    window.__DEEPSEEK_INJECTOR_ACTIVATED__ = true;

    const SELECTORS = {
        textarea: 'textarea[placeholder*="Message DeepSeek"], textarea._27c9245, .ds-scroll-area textarea, textarea',
        sendButton: [
            'button[aria-label*="send" i]',
            'button[title*="send" i]',
            '[role="button"][aria-label*="send" i]',
            '[role="button"][title*="send" i]',
            'button[type="submit"]',
            '.ds-button--primary',
            '.ds-button--filled',
            '._52c986b',
            '.bf38813a > div:nth-child(3) .ds-button__background',
            '.ds-button__background',
            'div[role="button"]._7436101',
            'div[role="button"].bcc55ca1',
            '.ds-icon-button'
        ].join(',')
    };

    async function sleep(ms) {
        return new Promise(resolve => setTimeout(resolve, ms));
    }

    function isVisible(el) {
        if (!el) return false;
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        return rect.width > 0 && rect.height > 0 && style.display !== "none" && style.visibility !== "hidden";
    }

    function isDisabled(el) {
        if (!el) return true;
        return !!(
            el.disabled ||
            el.hasAttribute("disabled") ||
            el.getAttribute("aria-disabled") === "true" ||
            el.classList.contains("ds-icon-button--disabled") ||
            el.classList.contains("ds-button--disabled") ||
            el.closest('[aria-disabled="true"], [disabled], .ds-icon-button--disabled, .ds-button--disabled')
        );
    }

    function getEditableText(el) {
        if (!el) return "";
        if (typeof el.value === "string") return el.value;
        return el.innerText || el.textContent || "";
    }

    function buttonLabel(el) {
        return [
            el.getAttribute("aria-label"),
            el.getAttribute("title"),
            el.getAttribute("data-testid"),
            el.textContent
        ].filter(Boolean).join(" ").trim().toLowerCase();
    }

    function safeClosest(el, selector) {
        try {
            return el?.closest(selector) || null;
        } catch (_err) {
            return null;
        }
    }

    function findSendButton(textarea) {
        const roots = [
            safeClosest(textarea, "form"),
            safeClosest(textarea, '[class*="composer" i]'),
            safeClosest(textarea, '[class*="input" i]'),
            textarea?.parentElement?.parentElement?.parentElement,
            document
        ].filter(Boolean);

        const candidates = [];
        for (const root of roots) {
            try {
                root.querySelectorAll(SELECTORS.sendButton).forEach(el => {
                    if (!candidates.includes(el)) candidates.push(el);
                });
            } catch (err) {
                console.warn("DeepSeek send selector failed:", err);
            }
        }

        const visible = candidates.filter(isVisible);
        const explicit = visible.find(el => {
            const label = buttonLabel(el);
            return /\b(send|submit|generate|go)\b|发送|送信|gửi/.test(label) && !isDisabled(el);
        });
        if (explicit) return explicit;

        const inputRect = textarea?.getBoundingClientRect();
        const scored = visible
            .filter(el => {
                const label = buttonLabel(el);
                return !/(deepthink|search|vision|attach|upload|file|paperclip)/i.test(label) && !isDisabled(el);
            })
            .map(el => {
                const rect = el.getBoundingClientRect();
                const style = window.getComputedStyle(el);
                const label = buttonLabel(el);
                let score = 0;

                if (inputRect) {
                    const nearInputY = rect.top < inputRect.bottom + 90 && rect.bottom > inputRect.top - 90;
                    const rightSide = rect.left > inputRect.left + (inputRect.width * 0.5);
                    if (nearInputY) score += 4;
                    if (rightSide) score += 4;
                }

                if (/rgb\((59, 130, 246|77, 107, 254|45, 90, 255)/.test(style.backgroundColor)) score += 5;
                if (el.classList.contains("ds-button__background") || el.classList.contains("ds-button--primary")) score += 3;
                if (!label) score += 1;
                if (rect.width >= 24 && rect.width <= 72 && rect.height >= 24 && rect.height <= 72) score += 2;
                if (el.querySelector("svg")) score += 1;

                return { el, score };
            })
            .sort((a, b) => b.score - a.score);

        return scored[0]?.score > 0 ? scored[0].el : null;
    }

    function dispatchMouseClick(el) {
        const opts = { bubbles: true, cancelable: true, view: window, button: 0 };
        ["pointerdown", "mousedown", "pointerup", "mouseup", "click"].forEach(type => {
            const EventCtor = type.startsWith("pointer") && typeof PointerEvent !== "undefined" ? PointerEvent : MouseEvent;
            el.dispatchEvent(new EventCtor(type, opts));
        });
        el.click();
    }

    function dispatchEnter(textarea) {
        textarea.focus();
        ["keydown", "keypress", "keyup"].forEach(type => {
            textarea.dispatchEvent(new KeyboardEvent(type, {
                bubbles: true,
                cancelable: true,
                key: "Enter",
                code: "Enter",
                keyCode: 13,
                which: 13
            }));
        });
    }

    async function submitPrompt(textarea, promptText, maxWaitTime) {
        let elapsed = 0;
        const pollInterval = 250;
        let sendBtn = null;

        while (elapsed < maxWaitTime) {
            sendBtn = findSendButton(textarea);
            if (sendBtn && !isDisabled(sendBtn)) break;
            await sleep(pollInterval);
            elapsed += pollInterval;
        }

        if (sendBtn && !isDisabled(sendBtn)) {
            sendBtn.style.outline = "4px solid #3b82f6";
            console.log("🚀 Clicking DeepSeek Send button...");
            dispatchMouseClick(sendBtn);

            await sleep(800);
            const stillHasPrompt = getEditableText(textarea).includes((promptText || "").slice(0, 80));
            const retryButton = findSendButton(textarea);
            if (!stillHasPrompt || (retryButton && isDisabled(retryButton))) return true;

            console.warn("⚠️ DeepSeek click did not clear input, falling back to Enter...");
        } else {
            console.warn("⚠️ DeepSeek Send button not found/active, falling back to Enter...");
        }

        dispatchEnter(textarea);
        return false;
    }

    async function injectPro(promptText, autoSend = true) {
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

        if (!autoSend) {
            console.log("DeepSeek draft injected. Auto-send skipped.");
            window.postMessage({ type: "DEEPSEEK_INJECTION_DONE" }, "*");
            return;
        }

        // Wait for system to process (DeepSeek disables send button while uploading)
        let maxWaitTime = imageUrls.length > 0 ? 15000 : 2000;

        await sleep(300); // base wait
        await submitPrompt(textarea, promptText, maxWaitTime);

        // Signal completion back to worker content script
        window.postMessage({ type: "DEEPSEEK_INJECTION_DONE" }, "*");
    }

    // Listen for messages from content.js
    window.addEventListener('message', (event) => {
        if (event.source !== window) return;
        if (event.data?.type === 'DEEPSEEK_PROMPT_SEND') {
            const autoSend = (typeof event.data.autoSend !== "undefined")
                ? event.data.autoSend !== false
                : event.data.submitEnabled !== false;
            injectPro(event.data.text, autoSend);
        }
    });

    console.log("%c🚀 DeepSeek Prompt Injector Ready", "color: #3b82f6; font-weight: bold;");
})();
