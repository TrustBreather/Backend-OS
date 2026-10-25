# BackendOS Client Configuration

This folder contains the configuration needed to connect an OpenAI-compatible
client to the local BackendOS service.

## Quick start

1. Start BackendOS with `start_backend.bat`.
2. Keep the Chrome Extension running if you use a browser provider.
3. Open `client_config.json` in your client application.
4. Use the `backend-os-bridge/backend-os-browser` model.
5. Keep the generated API key from `client_config.json`; do not publish it.

The local OpenAI-compatible base URL is:

```text
http://127.0.0.1:3210/v1
```

The main request is:

```http
POST http://127.0.0.1:3210/v1/chat/completions
Authorization: Bearer <API key from client_config.json>
Content-Type: application/json
```

Example request:

```json
{
  "model": "backend-os-browser",
  "messages": [
    {"role": "user", "content": "Hello"}
  ],
  "stream": false
}
```

For streaming clients, set `"stream": true`. The response uses the normal
OpenAI-compatible streaming format.

## Health check

```http
GET http://127.0.0.1:3210/health
```

If this request fails, start BackendOS and check that the configured port in
`.env` is available.

## Browser provider setup

The provider selected in the BackendOS Dashboard determines which supported
browser session receives the request. When automatic browser provisioning is
enabled in the Dashboard, BackendOS can open a provider tab when no usable
session is available. The client does not need to call the browser-management
service directly.

## Optional headless fallback

`client_config.json` may also contain the optional headless provider at:

```text
http://127.0.0.1:3215/v1
```

Use it only when the headless proxy is installed and running.

## Common errors

- `401`: the API key is missing or does not match the local BackendOS setup.
- `404`: the requested model is not available in the current setup.
- `503`: BackendOS or the browser Extension is not ready.
- `504`: the selected provider did not become ready within the configured wait.

Do not share `client_config.json`, `mcp_client_config.json`, or `.env`; they
contain local credentials.
