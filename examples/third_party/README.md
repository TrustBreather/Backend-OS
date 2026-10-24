# BackendOS third-party examples

This directory contains safe, non-secret examples that are shipped with a
fresh BackendOS client. The files are examples only; BackendOS does not load
them automatically.

## Backend plugin manifest

`backend_os_plugin.example.json` is a simple third-party plugin manifest for
the Chrome Extension Dashboard:

1. Open the bundled Extension from `extension bus/` in Chrome as an unpacked
   extension (`chrome://extensions` → **Load unpacked**).
2. Open the Dashboard and go to **API Gateway**.
3. Choose `backend_os_plugin.example.json` under **Load 3rd-Party Plugin**.
4. Replace the example endpoint with the URL of the local plugin service
   before using the tool.

The example points to a deliberately non-production localhost route and does
not contain credentials. Uploading a manifest through the Dashboard enables
the manifest as part of the existing UI contract, so do not upload this file
until a compatible service is listening at the configured endpoint.

## Extension bundle verification

The packaged Extension is the obfuscated artifact from the configured
third-party Extension build workspace. A fresh-client artifact must contain
at least:

- `extension bus/manifest.json`
- `extension bus/background.js`
- `extension bus/popup.html`
- `extension bus/popup.js`
- `extension bus/providers/provider-registry.js`

The EXE setup phase extracts that `extension bus/` directory next to the
runtime files. The sample manifest in this directory is intentionally kept
separate from the Extension bundle so it can be inspected and edited without
modifying the shipped Extension code.
