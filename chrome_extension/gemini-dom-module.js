/**
 * Gemini DOM Module - Module để tương tác với Gemini Web Interface  
 * @module GeminiDOM
 */

class GeminiDOM {
  constructor() {
    this.selectors = {
      // Input textarea - VERIFIED
      inputEditor: '.ql-editor',
      inputEditorAlt: 'rich-textarea .ql-editor',

      // Container - UPDATED WITH REAL SELECTORS
      inputContainer: '.text-input-field_textarea-inner',
      inputContainerAlt: '.text-input-field-main-area',

      // Send Button - UPDATED WITH REAL SELECTORS
      sendButton: 'button.send-button',
      sendButtonAlt: 'button[aria-label*="Gửi"]',

      // Voice/Speech button
      voiceButton: 'button.speech_dictation',

      // Rich textarea component
      richTextarea: 'rich-textarea',

      // All icon buttons
      matIconButton: '.mat-mdc-icon-button'
    };

    this.elements = {};
    this.observers = [];
    this.initialized = false;
  }

  async init() {
    console.log('[GeminiDOM] Initializing...');
    await this.waitForDOM();
    this.findElements();
    const verified = this.verifyElements();

    if (verified) {
      this.initialized = true;
      console.log('[GeminiDOM] Initialized successfully');
      this.setupObservers();
    } else {
      console.warn('[GeminiDOM] Initialization incomplete');
    }

    return verified;
  }

  waitForDOM() {
    return new Promise((resolve) => {
      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', resolve);
      } else {
        resolve();
      }
    });
  }

  findElements() {
    console.log('[GeminiDOM] Finding elements...');

    this.elements.inputEditor = document.querySelector(this.selectors.inputEditor) ||
      document.querySelector(this.selectors.inputEditorAlt);

    this.elements.inputContainer = document.querySelector(this.selectors.inputContainer) ||
      document.querySelector(this.selectors.inputContainerAlt);

    this.elements.richTextarea = document.querySelector(this.selectors.richTextarea);

    this.elements.sendButton = document.querySelector(this.selectors.sendButton) ||
      document.querySelector(this.selectors.sendButtonAlt);

    this.elements.voiceButton = document.querySelector(this.selectors.voiceButton);
    this.elements.iconButtons = document.querySelectorAll(this.selectors.matIconButton);

    console.log('[GeminiDOM] Found elements:', {
      inputEditor: !!this.elements.inputEditor,
      inputContainer: !!this.elements.inputContainer,
      sendButton: !!this.elements.sendButton,
      voiceButton: !!this.elements.voiceButton,
      iconButtons: this.elements.iconButtons?.length || 0
    });
  }

  verifyElements() {
    const required = {
      'Input Editor': this.elements.inputEditor,
      'Input Container': this.elements.inputContainer,
      'Send Button': this.elements.sendButton
    };

    let allFound = true;

    console.log('[GeminiDOM] Verifying elements:');
    for (const [name, element] of Object.entries(required)) {
      const found = !!element;
      console.log(`  ${name}: ${found ? '✓' : '✗'}`);
      if (!found) allFound = false;
    }

    console.log('[GeminiDOM] Optional elements:');
    console.log(`  Voice Button: ${this.elements.voiceButton ? '✓' : '✗'}`);
    console.log(`  Icon Buttons: ${this.elements.iconButtons?.length || 0} found`);

    return allFound;
  }

  setupObservers() {
    if (this.elements.inputEditor) {
      const observer = new MutationObserver((mutations) => {
        this.onInputChange(mutations);
      });

      observer.observe(this.elements.inputEditor, {
        childList: true,
        characterData: true,
        subtree: true
      });

      this.observers.push(observer);
    }
  }

  onInputChange(mutations) {
    const text = this.getInputText();
    console.log('[GeminiDOM] Input changed:', text.substring(0, 50) + '...');
  }

  getInputText() {
    if (!this.elements.inputEditor) return '';
    return this.elements.inputEditor.innerText || '';
  }

  setInputText(text) {
    if (!this.elements.inputEditor) {
      console.error('[GeminiDOM] Input editor not found');
      return false;
    }

    try {
      this.elements.inputEditor.focus();

      // Use execCommand for better reliability with Quill/RichText editors
      // and to bypass Trusted Types restrictions.
      const success = document.execCommand('insertText', false, text);

      if (!success) {
        console.warn('[GeminiDOM] execCommand failed, falling back to child manipulation');
        // Fallback: Clear existing content
        while (this.elements.inputEditor.firstChild) {
          this.elements.inputEditor.removeChild(this.elements.inputEditor.firstChild);
        }
        // Set new content
        const textNode = document.createTextNode(text);
        this.elements.inputEditor.appendChild(textNode);
      }

      // Trigger input event to ensure Gemini UI updates (like enabling send button)
      this.elements.inputEditor.dispatchEvent(new Event('input', { bubbles: true }));

      console.log('[GeminiDOM] Text set successfully via', success ? 'execCommand' : 'fallback');
      return true;
    } catch (error) {
      console.error('[GeminiDOM] Error setting text:', error);
      return false;
    }
  }

  clickSend() {
    if (!this.elements.sendButton) {
      console.error('[GeminiDOM] Send button not found');
      return false;
    }

    try {
      this.elements.sendButton.click();
      console.log('[GeminiDOM] Send button clicked');
      return true;
    } catch (error) {
      console.error('[GeminiDOM] Error clicking send:', error);
      return false;
    }
  }

  async injectAndSend(prompt) {
    console.log('[GeminiDOM] Injecting prompt:', prompt.substring(0, 50) + '...');

    // ========================================
    // IMAGE EXTRACTION & PASTE MOCKING
    // ========================================
    let imageUrls = [];
    prompt = prompt.replace(/\[OPENCLAW_IMAGE:\s*(data:image\/[^;]+;base64,[^\]]+)\]/g, (match, url) => {
      imageUrls.push(url);
      return ""; // Remove from text
    }).trim();

    if (imageUrls.length > 0) {
      if (!this.elements.inputEditor) {
        console.error('[GeminiDOM] Input editor not found for pasting image');
        return false;
      }
      this.elements.inputEditor.focus();
      await new Promise(resolve => setTimeout(resolve, 100));

      console.log("[GeminiDOM] 🎨 Pasting Image...");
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

          this.elements.inputEditor.dispatchEvent(pasteEvent);
          await new Promise(resolve => setTimeout(resolve, 800)); // Gemini needs more time
        } catch (err) {
          console.error("[GeminiDOM] Failed to paste image:", err);
        }
      }
    }

    if (prompt) {
      const setText = this.setInputText(prompt);
      if (!setText) return false;
    } else {
      this.elements.inputEditor.dispatchEvent(new Event('input', { bubbles: true }));
    }

    let maxWaitTime = imageUrls.length > 0 ? 15000 : 2000;
    let pollInterval = 250;
    let elapsed = 0;

    await new Promise(resolve => setTimeout(resolve, 300)); // Minimum base wait

    while (elapsed < maxWaitTime) {
      let isBusy = this.isGenerating();
      let isBtnDisabled = this.elements.sendButton ? (this.elements.sendButton.disabled || this.elements.sendButton.hasAttribute('disabled')) : false;

      if (!isBusy && !isBtnDisabled) {
        console.log("[GeminiDOM] System ready. Clicking send.");
        break;
      }
      await new Promise(resolve => setTimeout(resolve, pollInterval));
      elapsed += pollInterval;
    }

    if (elapsed >= maxWaitTime) {
      console.warn("[GeminiDOM] Timed out waiting for send button to become active. Forcing send.");
    }

    const clicked = this.clickSend();
    return clicked;
  }

  getUIState() {
    return {
      initialized: this.initialized,
      hasInputEditor: !!this.elements.inputEditor,
      hasSendButton: !!this.elements.sendButton,
      inputText: this.getInputText(),
      inputEmpty: this.getInputText().trim().length === 0
    };
  }

  isGenerating() {
    // Strategy 1: Check for "Stop" button (Explicit busy state)
    // Based on user provided HTML: aria-label="Ngừng tạo câu trả lời" or class .stop-icon
    const stopButton = document.querySelector('button[aria-label*="Ngừng"]'); // Vietnamese
    const stopButtonEn = document.querySelector('button[aria-label*="Stop"]'); // English
    const stopIcon = document.querySelector('.stop-icon'); // Visual indicator

    if (stopButton || stopButtonEn || stopIcon) {
      console.log('[GeminiDOM] Busy: Stop button found');
      return true;
    }

    // Strategy 2: Check for "Voice" button disappearance (Implicit busy state)
    // The voice button usually disappears when generating.
    const voiceButton = document.querySelector(this.selectors.voiceButton);
    // Note: This interacts with Strategy 1. If Stop is present, Voice is absent.
    // If BOTH are absent, it might be a transition state or a different UI mode.
    // We rely mostly on Stop button presence, but this is a good secondary check if needed.

    // Strategy 3: Check Send Button State
    // If Send button is present but disabled AND we have input text, it might be waiting/lagging.
    // However, Gemini disables send when input is empty too.
    // So we only check if it has the .stop class seen in the user's HTML.
    if (this.elements.sendButton && this.elements.sendButton.classList.contains('stop')) {
      console.log('[GeminiDOM] Busy: Send button has stop class');
      return true;
    }

    // Strategy 4: Streaming indicator (Generic fallback)
    if (document.querySelector('.result-streaming')) {
      return true;
    }

    return false;
  }

  cleanup() {
    this.observers.forEach(observer => observer.disconnect());
    this.observers = [];
    console.log('[GeminiDOM] Cleaned up');
  }
}

window.GeminiDOM = GeminiDOM;
