let activeTab = null;
let page = null;
let profile = null;

const els = {
  pageMeta: document.getElementById("pageMeta"),
  recordTextbox: document.getElementById("recordTextbox"),
  recordSubmit: document.getElementById("recordSubmit"),
  testProfile: document.getElementById("testProfile"),
  copyJson: document.getElementById("copyJson"),
  downloadJson: document.getElementById("downloadJson"),
  resetProfile: document.getElementById("resetProfile"),
  textboxBadge: document.getElementById("textboxBadge"),
  submitBadge: document.getElementById("submitBadge"),
  textboxSelector: document.getElementById("textboxSelector"),
  submitSelector: document.getElementById("submitSelector"),
  status: document.getElementById("status"),
  jsonOut: document.getElementById("jsonOut")
};

document.addEventListener("DOMContentLoaded", init);

chrome.runtime.onMessage.addListener((message) => {
  if (!message || typeof message !== "object") return;

  if (message.type === "PTR_CAPTURE_RESULT") {
    saveCapture(message.target, message.capture);
  }

  if (message.type === "PTR_CAPTURE_CANCELLED") {
    setStatus("Capture cancelled.");
  }
});

async function init() {
  activeTab = await getActiveTab();
  if (!activeTab?.id) {
    setStatus("No active tab.");
    return;
  }

  try {
    await injectContentScript();
    const response = await sendToTab({ type: "PTR_GET_PAGE" });
    page = response.page;
  } catch (err) {
    setStatus(`Cannot access this page: ${err.message}`);
    return;
  }

  profile = await loadProfile(profileKey(page.host));
  if (!profile) profile = emptyProfile(page);

  bindEvents();
  render();
}

function bindEvents() {
  els.recordTextbox.addEventListener("click", () => startCapture("textbox"));
  els.recordSubmit.addEventListener("click", () => startCapture("submit"));
  els.testProfile.addEventListener("click", testProfile);
  els.copyJson.addEventListener("click", copyJson);
  els.downloadJson.addEventListener("click", downloadJson);
  els.resetProfile.addEventListener("click", resetProfile);
}

async function startCapture(target) {
  await injectContentScript();
  await sendToTab({ type: "PTR2_SHOW_PANEL", target });
  setStatus(`Page recorder opened for ${target}.`);
  window.close();
}

async function saveCapture(target, capture) {
  if (!page) {
    activeTab = await getActiveTab();
    const response = await sendToTab({ type: "PTR_GET_PAGE" });
    page = response.page;
  }

  profile = (await loadProfile(profileKey(page.host))) || emptyProfile(page);
  profile.targets[target] = capture;
  profile.updatedAt = new Date().toISOString();
  await saveProfile(profileKey(page.host), profile);
  render();
  setStatus(`${target} recorded.`);
}

async function testProfile() {
  if (!profile) return;
  await injectContentScript();
  const response = await sendToTab({ type: "PTR2_TEST_PROFILE", profile });
  const result = response.result;
  
  let msg = [];
  ["textbox", "submit"].forEach(t => {
    const r = result[t];
    if (r.found) {
        let txt = `found (vis:${r.visible}`;
        if (t === "textbox") txt += `, edit:${r.editable})`;
        else txt += `, click:${r.clickable})`;
        msg.push(`${t}: ${txt}`);
    } else {
        msg.push(`${t}: missing`);
    }
  });
  
  setStatus(msg.join(" | "));
  els.jsonOut.value = JSON.stringify(result, null, 2);
}

async function copyJson() {
  const text = JSON.stringify(profile, null, 2);
  await navigator.clipboard.writeText(text);
  setStatus("Profile JSON copied.");
}

function downloadJson() {
  const text = JSON.stringify(profile, null, 2);
  const blob = new Blob([text], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${profile.provider || "provider"}-${profile.host}-targets.json`.replace(/[^A-Za-z0-9_.-]/g, "_");
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  setStatus("Profile JSON exported.");
}

async function resetProfile() {
  if (!page) return;
  profile = emptyProfile(page);
  await saveProfile(profileKey(page.host), profile);
  await sendToTab({ type: "PTR2_CLEAR_MARKS" }).catch(() => {});
  render();
  setStatus("Profile reset.");
}

function render() {
  if (!page || !profile) return;
  els.pageMeta.textContent = `${page.provider} | ${page.host}`;
  renderTarget("textbox", els.textboxBadge, els.textboxSelector);
  renderTarget("submit", els.submitBadge, els.submitSelector);
  els.jsonOut.value = JSON.stringify(profile, null, 2);
}

function renderTarget(target, badge, selectorEl) {
  const capture = profile.targets[target];
  if (!capture?.selectors?.length) {
    badge.textContent = "missing";
    badge.className = "badge";
    selectorEl.textContent = "No target recorded";
    return;
  }

  badge.textContent = "recorded";
  badge.className = "badge ok";
  selectorEl.textContent = capture.primarySelector || capture.selectors[0];
}

function emptyProfile(pageInfo) {
  return {
    schema: "provider-target-profile@2",
    provider: pageInfo.provider,
    host: pageInfo.host,
    urlPattern: `*://${pageInfo.host}/*`,
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    targets: {
      textbox: null,
      submit: null
    }
  };
}

function profileKey(host) {
  return `profile:${host}`;
}

async function loadProfile(key) {
  const data = await chrome.storage.local.get(key);
  return data[key] || null;
}

async function saveProfile(key, value) {
  await chrome.storage.local.set({ [key]: value });
}

async function getActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab || null;
}

function injectContentScript() {
  return new Promise((resolve, reject) => {
    if (!chrome.scripting?.executeScript || !activeTab?.id) {
      resolve();
      return;
    }

    chrome.scripting.executeScript({
      target: { tabId: activeTab.id },
      files: ["content.js"]
    }, () => {
      const err = chrome.runtime.lastError;
      if (err) {
        reject(new Error(err.message));
        return;
      }
      resolve();
    });
  });
}

function sendToTab(message, retried = false) {
  return new Promise((resolve, reject) => {
    chrome.tabs.sendMessage(activeTab.id, message, (response) => {
      const err = chrome.runtime.lastError;
      if (err) {
        if (!retried && chrome.scripting?.executeScript) {
          chrome.scripting.executeScript({
            target: { tabId: activeTab.id },
            files: ["content.js"]
          }, () => {
            const injectErr = chrome.runtime.lastError;
            if (injectErr) {
              reject(new Error(injectErr.message));
              return;
            }
            sendToTab(message, true).then(resolve).catch(reject);
          });
          return;
        }
        reject(new Error(err.message));
        return;
      }
      resolve(response || {});
    });
  });
}

function setStatus(text) {
  els.status.textContent = text;
}
