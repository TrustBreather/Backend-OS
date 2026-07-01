chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  // Bridge messages between DevTools panels and content scripts
  if (message.type === "PTR_DEVTOOLS_SELECTED_ELEMENT") {
    // We could broadcast to the DevTools panel or popup if needed,
    // but typically the panel listens to messages from background, or we inject scripts.
    // For now, this just keeps the service worker alive to route if necessary.
  }
});
