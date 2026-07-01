const els = {
  btnUseTextbox: document.getElementById("btnUseTextbox"),
  btnUseSubmit: document.getElementById("btnUseSubmit"),
  btnStartInspector: document.getElementById("btnStartInspector"),
  btnTest: document.getElementById("btnTest"),
  btnCopy: document.getElementById("btnCopy"),
  statusMessage: document.getElementById("statusMessage"),
  debugOut: document.getElementById("debugOut")
};

function setStatus(msg) {
  els.statusMessage.textContent = msg;
}

function setDebug(data) {
  els.debugOut.textContent = typeof data === "string" ? data : JSON.stringify(data, null, 2);
}

els.btnUseTextbox.addEventListener("click", () => captureSelected("textbox"));
els.btnUseSubmit.addEventListener("click", () => captureSelected("submit"));
els.btnStartInspector.addEventListener("click", () => {
  injectScriptIfNeeded().then(() => {
    chrome.devtools.inspectedWindow.eval(
      `window.postMessage({ type: "PTR2_SHOW_PANEL", target: null }, "*")`,
      { useContentScriptContext: true }
    );
    setStatus("Page inspector overlay shown.");
  });
});

function captureSelected(targetType) {
  injectScriptIfNeeded().then(() => {
    chrome.devtools.inspectedWindow.eval(
      `window.__PTR_CAPTURE_SELECTED__ && window.__PTR_CAPTURE_SELECTED__($0, "${targetType}")`,
      { useContentScriptContext: true },
      (result, exceptionInfo) => {
        if (exceptionInfo) {
          setStatus(`Error capturing ${targetType}: ` + (exceptionInfo.value || exceptionInfo.description));
          return;
        }
        setStatus(`Captured $0 as ${targetType}`);
        if (result) setDebug(result);
      }
    );
  }).catch(err => {
    setStatus("Failed to inject script: " + err.message);
  });
}

els.btnTest.addEventListener("click", () => {
  injectScriptIfNeeded().then(() => {
    chrome.devtools.inspectedWindow.eval(
      `
      new Promise((resolve) => {
        const key = "profile:" + location.host;
        chrome.storage.local.get(key, data => {
          const profile = data[key];
          if (!profile) return resolve({ error: "No profile found" });
          window.postMessage({ type: "PTR_TEST_PROFILE", profile }, "*");
          
          // Temporary listener for test result
          const listener = (e) => {
            // Need a more robust way to get test results from content script,
            // but we can just use storage for now, or just send a direct message via chrome.tabs if we had the tab ID
            // We will just read the profile and do a quick check
          };
        });
      })
      `,
      { useContentScriptContext: true }
    );
    setStatus("Triggered test...");
  });
});

els.btnCopy.addEventListener("click", () => {
  chrome.devtools.inspectedWindow.eval(
    `
    new Promise((resolve) => {
      const key = "profile:" + location.host;
      chrome.storage.local.get(key, data => {
        resolve(data[key]);
      });
    })
    `,
    { useContentScriptContext: true },
    (result, err) => {
      if (err) return setStatus("Failed to get JSON");
      if (result) {
        navigator.clipboard.writeText(JSON.stringify(result, null, 2));
        setStatus("Copied JSON to clipboard.");
        setDebug(result);
      } else {
        setStatus("No profile found.");
      }
    }
  );
});

// Ensures content.js is injected
function injectScriptIfNeeded() {
  return new Promise((resolve, reject) => {
    chrome.devtools.inspectedWindow.eval(
      `typeof window.__PROVIDER_TARGET_RECORDER__ !== "undefined"`,
      { useContentScriptContext: true },
      (isLoaded, err) => {
        if (err || !isLoaded) {
          // Instruct background script to inject content script? No, chrome.scripting is available to background/popup.
          // From devtools, we can't directly inject. But we can eval the script if we have it, or we rely on the manifest injecting it.
          // Since it's in content_scripts, it should be there.
          if (!isLoaded) {
             setStatus("Content script not found. Reload page?");
          }
        }
        resolve();
      }
    );
  });
}

// We can also listen to messages if we had a background script port, 
// but devtools panel can't directly receive chrome.runtime messages from content scripts easily unless explicitly routed.
// For debugging, we just use eval.
