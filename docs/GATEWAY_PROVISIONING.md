# Gateway worker provisioning contract

This document describes the two-server flow behind the Dashboard's **Gateway
Worker Provisioning** card. The Gateway service and BackendOS are separate
trust boundaries.

## Components and credentials

| Component | Endpoint/credential | Owner | Purpose |
|---|---|---|---|
| Client | Gateway registration key | Gateway operator | Allows `POST /register-worker` to create one worker session |
| Gateway server | `GPT_AGENT_TOKEN` / BackendOS master token | Gateway deployment | Calls BackendOS control-plane APIs; never return this token to clients |
| BackendOS Extension | `/v1/swarm/sse/events?token=...` | Chrome Extension | Receives the `PROVISION` command and opens the provider tab |
| Client | Issued worker JWT | Gateway server | Authorizes the client's `/v1/chat/completions` and `/enqueue` calls |

The registration key is not the BackendOS `GPT_AGENT_TOKEN`, and the issued
worker JWT is not interchangeable with either of them.

## End-to-end flow

```text
client
  └─ POST Gateway /register-worker
       └─ Gateway validates registration key
            └─ Gateway POST BackendOS /v1/swarm/tabs/provision
                 └─ Extension SSE receives PROVISION
                      ├─ Extension opens provider tab
                      ├─ Extension POSTs /v1/swarm/tabs/provision_callback
                      └─ Extension POSTs /v1/swarm/register
                 └─ BackendOS returns { status: "ok", tab_id }
            └─ Gateway mints worker JWT bound to tab_id
       └─ Gateway returns base_url, model_id, access_token
  └─ client POST Gateway /v1/chat/completions or /enqueue
```

## BackendOS control-plane endpoint

### `POST /v1/swarm/tabs/provision`

Authenticated with the BackendOS bearer token:

```http
Authorization: Bearer <GPT_AGENT_TOKEN>
Content-Type: application/json
```

Request:

```json
{
  "role": "deepseek",
  "provider": "deepseek",
  "enable_stream_sync": true,
  "stream_external_alias": "worker-1234"
}
```

Successful response after the Extension registers the new tab:

```json
{
  "status": "ok",
  "tab_id": 123456789
}
```

Important responses:

- `401`: BackendOS bearer token is missing or invalid.
- `409`: the Extension closed/cancelled the newly opened tab before it
  registered.
- `503`: no Extension is connected to the provisioning SSE stream.
- `504`: the Extension did not complete registration within the bounded wait.

The following routes are Extension-internal implementation details and should
not be called by an external client to create a worker:

- `GET /v1/swarm/sse/events`
- `POST /v1/swarm/tabs/provision_callback`
- `POST /v1/swarm/register`

## Gateway client endpoints

The separate Gateway service exposes:

- `POST /register-worker` — registration-key protected; creates a worker and
  returns the issued client credential/configuration.
- `POST /v1/chat/completions` — issued worker JWT; OpenAI-compatible proxy.
- `POST /enqueue` — issued worker JWT; enqueue a prompt/text/instruction.
- `POST /v1/swarm/external/enqueue` — issued worker JWT; orchestration alias.
- `GET /v1/swarm/external/harvest_poll?job_id=...` — issued worker JWT;
  poll an external job result.
- `GET /v1/health` — gateway/backend connectivity check.

The current Gateway implementation accepts only `deepseek` in
`/register-worker`. A Dashboard provider option must not be treated as
supported by the Gateway until the Gateway server and its OpenAPI contract are
updated together.

The Gateway JWT has a maximum lifetime of 24 hours in the current server code,
and the session store rejects requests after 15 minutes of inactivity. Clients
must be prepared to call `/register-worker` again after an idle-session expiry.

Never place `REGISTRATION_API_KEY`, `BACKEND_OS_MASTER_TOKEN`, `JWT_SECRET`, or
an issued real JWT in source control, sample files, logs, or client bundles.
