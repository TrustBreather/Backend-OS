# Electron profile routing for OpenAI client harnesses

Electron browser profiles are selected per `/v1/chat/completions` request. All
profiles continue to use the shared BackendOS Bridge (`:3210`) and Electron
Host control API (`:3220`); a profile is not a second server or port.

## Request headers

Send the profile and optional provider as request-scoped headers:

```http
X-BackendOS-Profile-ID: work
X-BackendOS-Provider: chatgpt
```

The profile ID is the stable ID shown in the Electron Overview profile card,
not the display name. The current UI creates IDs such as
`profile_0123456789abcdef0123`; `default` selects the existing account store.

`X-BackendOS-Provider` is optional. When omitted, BackendOS uses the persisted
preferred provider. When present, it overrides only this request's provider;
it does not mutate the global Dashboard setting.

## Python OpenAI client

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:3210/v1",
    api_key="local-token",
    default_headers={
        "X-BackendOS-Profile-ID": "work",
        "X-BackendOS-Provider": "chatgpt",
    },
)

response = client.chat.completions.create(
    model="gpt-4o",
    messages=[{"role": "user", "content": "Use the Work browser account."}],
)
```

Another harness can use the same URL concurrently:

```python
personal = OpenAI(
    base_url="http://127.0.0.1:3210/v1",
    api_key="local-token",
    default_headers={
        "X-BackendOS-Profile-ID": "personal",
        "X-BackendOS-Provider": "gemini",
    },
)
```

BackendOS resolves each request as:

```text
(profile_id, provider_id) → exact Electron worker_tab_id
```

It never falls back to another profile when the requested profile/provider
worker is busy or unavailable. A busy single worker returns
`profile_provider_worker_busy` with HTTP 409; a missing/unusable worker returns
`profile_provider_worker_unavailable` with HTTP 503 after the host has attempted
to ensure that profile/provider worker.

## Backward compatibility

Requests without `X-BackendOS-Profile-ID` retain the existing global route:

```text
preferred_provider
preferred_provider_worker_tab_id
```

The profile header is valid only on the Electron route. Sending it while the
effective route is Extension returns `profile_routing_requires_electron`
instead of silently sending the request through a different browser account.

Tool-result continuations remain bound to their original provider worker. If a
profile/provider header conflicts with that worker, BackendOS rejects the
continuation rather than moving it to another profile.
