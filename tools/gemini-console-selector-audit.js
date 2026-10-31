/*
 * Gemini Console Selector Audit
 *
 * Paste this file into DevTools Console on the live gemini.google.com tab.
 * It is read-only by default: it does not type, click, submit, or mutate DOM.
 *
 * Commands after paste:
 *   __backendOSGeminiAudit.run()
 *   __backendOSGeminiAudit.watch()
 *   __backendOSGeminiAudit.stopWatch()
 *   __backendOSGeminiAudit.report()
 */
(() => {
  'use strict';

  const ARTIFACT = Object.freeze({
    submitPrimary: 'button[aria-label*="Gửi tin nhắn" i]',
    submitEnglish: 'button[aria-label*="Send message" i]',
    submitStructural:
      'div.trailing-actions-wrapper.with-model-picker:nth-of-type(3) > ' +
      'div.input-buttons-wrapper-bottom.persistent-mic:nth-of-type(2) > ' +
      'div.mat-mdc-tooltip-trigger.send-button-container:nth-of-type(2) > ' +
      'gem-icon-button.send-button.has-input > ' +
      'button.mdc-icon-button.mat-mdc-icon-button',
    textboxPrimary:
      'div.text-input-field_textarea-inner > ' +
      'div.textarea-wrapper > ' +
      'rich-textarea.text-input-field_textarea.ql-container > ' +
      'div.ql-editor.ql-blank:nth-of-type(1) > p',
    editorRoot:
      'div.text-input-field_textarea-inner rich-textarea .ql-editor',
    composerRoot: '.text-input-field_textarea-inner'
  });

  const FALLBACK_CURRENT = Object.freeze({
    inputEditor: 'div[aria-label*="Nhập câu lệnh cho Gemini" i]',
    inputEditorAlt: '.ql-editor.textarea, .new-input-ui, div[role="textbox"]',
    sendButton:
      'button[aria-label*="Gửi tin nhắn" i], ' +
      'button[aria-label*="Send message" i]',
    sendButtonAlt: '.send-button-container button',
    sendButtonAltDeep:
      '.send-button-container gem-icon-button button span.mat-focus-indicator'
  });

  let lastReport = null;
  let stopWatchImpl = () => {};

  function safeQueryAll(selector, root = document) {
    if (!selector) return [];
    try {
      return Array.from(root.querySelectorAll(selector));
    } catch (error) {
      return [{ __selectorError: error?.message || String(error) }];
    }
  }

  function splitSelectors(selectorText) {
    return String(selectorText || '')
      .split(',')
      .map((selector) => selector.trim())
      .filter(Boolean);
  }

  function isVisible(node) {
    if (!node || node.__selectorError) return false;
    if (node.hidden || node.getAttribute?.('aria-hidden') === 'true') return false;
    const style = window.getComputedStyle?.(node);
    if (style && (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0')) {
      return false;
    }
    return Boolean(node.getClientRects?.().length || node === document.documentElement);
  }

  function isDisabled(node) {
    return Boolean(
      node?.disabled ||
      node?.hasAttribute?.('disabled') ||
      node?.getAttribute?.('aria-disabled') === 'true' ||
      node?.classList?.contains('disabled')
    );
  }

  function describe(node) {
    if (!node) return null;
    if (node.__selectorError) return { selectorError: node.__selectorError };
    const text = String(node.innerText || node.textContent || '')
      .replace(/\s+/g, ' ')
      .trim();
    return {
      tag: node.tagName?.toLowerCase() || null,
      id: node.id || null,
      className: typeof node.className === 'string' ? node.className : null,
      ariaLabel: node.getAttribute?.('aria-label') || null,
      role: node.getAttribute?.('role') || null,
      contenteditable: node.getAttribute?.('contenteditable') || null,
      visible: isVisible(node),
      disabled: isDisabled(node),
      connected: Boolean(node.isConnected),
      textPreview: text.slice(0, 120)
    };
  }

  function inspectSelector(label, selector, root = document) {
    const nodes = safeQueryAll(selector, root);
    const selectorError = nodes.find((node) => node.__selectorError);
    const validNodes = selectorError ? [] : nodes;
    return {
      label,
      selector,
      count: validNodes.length,
      visibleCount: validNodes.filter(isVisible).length,
      enabledCount: validNodes.filter((node) => isVisible(node) && !isDisabled(node)).length,
      selectorError: selectorError?.__selectorError || null,
      nodes: validNodes.slice(0, 5).map(describe)
    };
  }

  function inspectSelectorGroup(label, selectorText) {
    return splitSelectors(selectorText).map((selector) =>
      inspectSelector(`${label} :: ${selector}`, selector)
    );
  }

  function getRuntimeGemini() {
    if (typeof window.GeminiDOM !== 'function') return null;
    try {
      const instance = new window.GeminiDOM();
      instance.findElements();
      return instance;
    } catch (error) {
      return { error: error?.message || String(error) };
    }
  }

  function getCurrentSelectors(runtime) {
    if (runtime?.selectors) return runtime.selectors;
    return FALLBACK_CURRENT;
  }

  function getCurrentElementState(runtime) {
    if (!runtime || runtime.error) return null;
    return {
      inputEditor: describe(runtime.elements?.inputEditor),
      inputContainer: describe(runtime.elements?.inputContainer),
      sendButton: describe(runtime.elements?.sendButton),
      verifyElements:
        typeof runtime.verifyElements === 'function' ? runtime.verifyElements() : null
    };
  }

  function uniqueNodes(nodes) {
    return [...new Set(nodes.filter((node) => node && !node.__selectorError))];
  }

  function isEditableBoundary(node) {
    return Boolean(
      node &&
      (node.getAttribute?.('contenteditable') === 'true' ||
        node.matches?.('[contenteditable="true"]'))
    );
  }

  function run() {
    const runtime = getRuntimeGemini();
    const current = getCurrentSelectors(runtime);
    const inputSelectors = [
      ...splitSelectors(current.inputEditor),
      ...splitSelectors(current.inputEditorAlt)
    ];
    const sendSelectors = [
      ...splitSelectors(current.sendButton),
      ...splitSelectors(current.sendButtonAlt),
      ...splitSelectors(current.sendButtonAltDeep)
    ];

    const artifactRows = [
      inspectSelector('ARTIFACT submit primary', ARTIFACT.submitPrimary),
      inspectSelector('ARTIFACT submit English', ARTIFACT.submitEnglish),
      inspectSelector('ARTIFACT submit structural', ARTIFACT.submitStructural),
      inspectSelector('ARTIFACT textbox clicked <p>', ARTIFACT.textboxPrimary),
      inspectSelector('ARTIFACT editor root', ARTIFACT.editorRoot),
      inspectSelector('ARTIFACT composer root', ARTIFACT.composerRoot)
    ];

    const currentRows = [
      ...inputSelectors.map((selector) =>
        inspectSelector(`CURRENT input :: ${selector}`, selector)
      ),
      ...sendSelectors.map((selector) =>
        inspectSelector(`CURRENT send :: ${selector}`, selector)
      )
    ];

    const artifactSend = safeQueryAll(ARTIFACT.submitPrimary)
      .filter((node) => node.tagName?.toLowerCase() === 'button');
    const artifactEditor = safeQueryAll(ARTIFACT.editorRoot);
    const artifactTextbox = safeQueryAll(ARTIFACT.textboxPrimary);
    const currentInputMatches = inputSelectors.flatMap((selector) =>
      safeQueryAll(selector)
    );
    const currentSendMatches = sendSelectors.flatMap((selector) =>
      safeQueryAll(selector)
    );
    const currentRuntimeInput = runtime?.elements?.inputEditor || null;
    const currentRuntimeSend = runtime?.elements?.sendButton || null;
    const currentInputUnique = uniqueNodes(currentInputMatches);
    const currentSendUnique = uniqueNodes(currentSendMatches);
    const editorHasText = Boolean(String(artifactEditor[0]?.textContent || '').trim());
    const currentInputIsOneVisibleEditable =
      currentInputUnique.length === 1 &&
      isVisible(currentInputUnique[0]) &&
      isEditableBoundary(currentInputUnique[0]);
    const currentSendIsOneVisibleEnabledButton =
      currentSendUnique.length === 1 &&
      currentSendUnique[0].tagName?.toLowerCase() === 'button' &&
      isVisible(currentSendUnique[0]) &&
      !isDisabled(currentSendUnique[0]);

    const report = {
      generatedAt: new Date().toISOString(),
      url: location.href,
      geminiClassLoaded: typeof window.GeminiDOM === 'function',
      runtime: runtime?.error
        ? { error: runtime.error }
        : getCurrentElementState(runtime),
      artifact: {
        sendPrimary: describe(artifactSend[0]),
        textboxPrimary: describe(artifactTextbox[0]),
        editorRoot: describe(artifactEditor[0]),
        sendPrimaryUniqueVisibleEnabled:
          artifactSend.length === 1 &&
          artifactSend.every((node) => isVisible(node) && !isDisabled(node)),
        editorRootUniqueVisible:
          artifactEditor.length === 1 && isVisible(artifactEditor[0]),
        textboxPrimaryUniqueVisible:
          artifactTextbox.length === 1 && isVisible(artifactTextbox[0])
      },
      currentCode: {
        selectors: {
          inputEditor: current.inputEditor || null,
          inputEditorAlt: current.inputEditorAlt || null,
          sendButton: current.sendButton || null,
          sendButtonAlt: current.sendButtonAlt || null,
          sendButtonAltDeep: current.sendButtonAltDeep || null
        },
        inputAnyMatch: currentInputMatches.length > 0,
        inputUniqueCount: currentInputUnique.length,
        inputIsOneVisibleEditable: currentInputIsOneVisibleEditable,
        sendAnyMatch: currentSendMatches.length > 0,
        sendUniqueCount: currentSendUnique.length,
        sendIsOneVisibleEnabledButton: currentSendIsOneVisibleEnabledButton,
        composerHasText: editorHasText,
        runtimeInput: describe(currentRuntimeInput),
        runtimeSend: describe(currentRuntimeSend),
        runtimeInputIsEditableBoundary: Boolean(
          currentRuntimeInput &&
          (currentRuntimeInput.getAttribute('contenteditable') === 'true' ||
            currentRuntimeInput.matches?.('[contenteditable="true"]'))
        ),
        runtimeSendIsButton: currentRuntimeSend?.tagName?.toLowerCase() === 'button',
        runtimeSendVisibleEnabled: Boolean(
          currentRuntimeSend &&
          isVisible(currentRuntimeSend) &&
          !isDisabled(currentRuntimeSend)
        ),
        runtimeVerifyElements:
          typeof runtime?.verifyElements === 'function'
            ? runtime.verifyElements()
            : null
      },
      verdict: {
        artifactSend: 'NOT VERIFIED',
        artifactEditor: 'NOT VERIFIED',
        currentCodeInput: 'NOT VERIFIED',
        currentCodeSend: 'NOT VERIFIED'
      },
      rows: [...artifactRows, ...currentRows]
    };

    if (!report.geminiClassLoaded && !runtime) {
      report.runtimeNote =
        'GeminiDOM is not visible from this DevTools page context. Chrome content scripts use an isolated world; this is not proof that the extension module is absent.';
    }

    if (report.artifact.sendPrimaryUniqueVisibleEnabled) {
      report.verdict.artifactSend = 'PASS';
    } else if (!editorHasText) {
      report.verdict.artifactSend = 'NOT PRESENT: composer is empty; type text and rerun';
    } else {
      report.verdict.artifactSend = 'FAIL';
    }
    if (report.artifact.editorRootUniqueVisible) {
      report.verdict.artifactEditor = 'PASS';
    } else {
      report.verdict.artifactEditor = 'FAIL';
    }
    if (currentInputIsOneVisibleEditable) {
      report.verdict.currentCodeInput = 'PASS';
    } else if (report.currentCode.inputAnyMatch) {
      report.verdict.currentCodeInput = 'PARTIAL: matched node is not proven editable';
    } else {
      report.verdict.currentCodeInput = 'FAIL: no current input selector matched';
    }
    if (currentSendIsOneVisibleEnabledButton) {
      report.verdict.currentCodeSend = 'PASS';
    } else if (report.currentCode.sendAnyMatch) {
      report.verdict.currentCodeSend = 'PARTIAL: fallback matched but runtime button is not proven';
    } else if (!editorHasText) {
      report.verdict.currentCodeSend =
        'NOT PRESENT: composer is empty; type text and rerun';
    } else {
      report.verdict.currentCodeSend = 'FAIL: no current send selector matched';
    }

    lastReport = report;

    console.group('[GeminiAudit] selector audit');
    console.log('URL:', report.url);
    console.log('GeminiDOM loaded:', report.geminiClassLoaded);
    console.table(report.verdict);
    console.log('Runtime element state:', report.runtime);
    console.log('Artifact/current selector rows:');
    console.table(
      report.rows.map(({ label, selector, count, visibleCount, enabledCount, selectorError }) => ({
        label,
        selector,
        count,
        visibleCount,
        enabledCount,
        selectorError
      }))
    );
    console.log('Full JSON report:', report);
    console.groupEnd();
    return report;
  }

  function watch() {
    stopWatchImpl();
    const eventTypes = [
      'pointerdown',
      'mousedown',
      'mouseup',
      'click',
      'keydown',
      'keypress',
      'keyup',
      'beforeinput',
      'input',
      'paste',
      'compositionstart',
      'compositionend'
    ];
    const handler = (event) => {
      const target = event.target;
      const button = target?.closest?.('button');
      const editor = target?.closest?.('.ql-editor, [contenteditable="true"], [role="textbox"]');
      console.log('[GeminiAudit:event]', {
        type: event.type,
        isTrusted: event.isTrusted,
        key: event.key || null,
        inputType: event.inputType || null,
        target: describe(target),
        closestButton: describe(button),
        closestEditor: describe(editor),
        defaultPrevented: event.defaultPrevented,
        time: new Date().toISOString()
      });
    };
    eventTypes.forEach((type) => document.addEventListener(type, handler, true));
    stopWatchImpl = () => {
      eventTypes.forEach((type) => document.removeEventListener(type, handler, true));
      console.log('[GeminiAudit] event watch stopped');
    };
    console.log(
      '[GeminiAudit] event watch installed. Type one test character or click Send manually; no event is generated by this script.'
    );
    return stopWatchImpl;
  }

  function report() {
    return lastReport || run();
  }

  window.__backendOSGeminiAudit = {
    run,
    watch,
    stopWatch: () => stopWatchImpl(),
    report,
    artifact: ARTIFACT
  };

  console.log(
    '[GeminiAudit] ready. Run __backendOSGeminiAudit.run(); then optionally __backendOSGeminiAudit.watch();'
  );
  run();
})();
