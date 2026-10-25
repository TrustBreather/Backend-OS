# BackendOS MCP Configuration

`mcp_client_config.json` is the generated configuration for an MCP-compatible
client such as Claude Desktop or Cursor.

The local MCP endpoint is:

```text
http://127.0.0.1:3210/mcp/sse
```

## Claude Desktop

Copy the `backend_os` entry from `mcp_client_config.json` into the Claude
Desktop configuration and restart Claude Desktop.

## Cursor

Add an SSE MCP server using the URL in `mcp_client_config.json`. If the client
requires a separate authorization field, use the generated bearer value from
that file.

## Public MCP access

For a controlled public HTTPS setup, start the configured tunnel and use the
updated URL from `mcp_client_config.json`. The generated OAuth flow is only
for the MCP connection; it does not change the local OpenAI-compatible chat
configuration.

Never paste the bearer value into documentation, screenshots, logs, or source
control. Treat `mcp_client_config.json` and `.env` as private local files.
