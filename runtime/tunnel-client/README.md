# BackendOS-managed tunnel-client

BackendOS owns the `tunnel-client` dependency used by the `openai_tunnel`
ingress. Place the platform binary at:

```text
runtime/tunnel-client/tunnel-client.exe
```

The MCP setup flow resolves this path automatically. It deliberately refuses
to persist or execute a binary from the optional Codex runtime tree
(`.codex-chatgpt-web`). This keeps a fresh BackendOS client independent from
Codex's user-data, profile, tunnel, and runtime-key state.

The executable is a local runtime artifact and is ignored by Git. Provision it
from the approved OpenAI `tunnel-client` distribution during packaging or
installation; do not copy a Codex profile, key, or tunnel state into this
directory. After downloading the approved executable, install it with:

```powershell
.\scripts\install_backendos_tunnel_client.ps1 -SourcePath C:\path\to\tunnel-client.exe
```

The script verifies the copied SHA-256 before reporting success.
