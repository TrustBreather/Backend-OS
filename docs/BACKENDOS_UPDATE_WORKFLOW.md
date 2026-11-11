# BackendOS artifact update workflow

BackendOS updates are artifact updates. The public `TrustBreather/Backend-OS`
repository is not merged into the user's source tree.

## Developer release

Legacy v1 publishing used the following sequential batch; **do not use it
for a signed v2 release**, because it does not sign the manifest:

```text
C:\Users\NCO\OneDrive\Desktop\Backend-OS_deploy\Backend-OS_run-sequential-sync-build-copy-split-git-push.bat
```

The legacy release pipeline performs the following gates:

1. Synchronize and obfuscate the Extension source.
2. Build `gpt_agent.exe`.
3. Copy the EXE to the artifact checkout and verify the copy SHA-256.
4. Split the EXE and generate `manifest.json`.
5. Verify every part and remove stale generated parts.
6. Stage exactly the manifest-listed part files and commit/push.
7. Read the public GitHub manifest back and compare it with the local manifest.

The release identity is `manifest.json.original_sha256`; no commit hash is
hardcoded into Popup or Dashboard.

### Current integrity status

The first signed release uses one compatibility manifest (`backendos-artifact-v2`).
It keeps signed legacy `original_*`/`chunks` mirrors so already-installed v1
clients can parse the first v2 publication, while new clients validate the
neutral v2 representation and its embedded `proof.data`. The proof is an
Ed25519 signature over canonical JSON excluding only the `proof` field. No key
selector or private key is published in the manifest.

The manifest records signed build provenance as `origin` (source commit) and
`base` (public commit observed before the release). It deliberately does not
claim that `origin` equals the final Git artifact commit: putting a final commit
hash inside content that itself creates that commit is self-referential. The
client instead fetches all release files from one local Git checkout snapshot;
the publish verifier checks public `main` after push through fixed HTTPS.

`release_identity.json` is a build-local input to the signer for v2. The
publisher removes it from the public artifact checkout before staging the v2
release, so public release metadata remains the single signed `manifest.json`.

### Signing setup before the first v2 release

The existing `license_public_key.pem` remains the public trust anchor for both
the license verifier and release-proof verifier. Its fingerprint is audited
against the embedded license key; it is not supplied through a runtime env var.
The signing private key remains outside the repository and outside `.env`.
Only process-scoped private-key/track paths are needed:

```text
BACKENDOS_PROOF_PRIVATE_KEY=<matching offline private PEM path>
BACKENDOS_PROOF_TRACK=stable
```

`build_armored.bat` reads and injects the existing `license_public_key.pem`
automatically. After a successful build, run the tracked
`scripts\release\publish_signed_release.bat` instead of the legacy public
split/push launcher. It runs `split.py`, creates the one signed manifest,
verifies it with the matching public key, stages only release files, pushes,
then verifies the public manifest and public HTTPS main head. The signer rejects
`source_worktree_dirty=true`.

The source-level runtime license/tamper hardening remains a separate control.
It does not replace the signed release manifest or artifact hash checks.

## User update

The packaged client includes `update_backend.bat`. Running it is the explicit
user consent to update. The script calls the local authenticated endpoint:

```text
POST http://127.0.0.1:<PORT>/v1/update/apply
```

Popup and Dashboard show a confirmation before this request: the current
BackendOS process will be stopped, `gpt_agent.exe` and the BackendOS-owned
Extension bundle replaced, and the new EXE started. Cancelling the
confirmation sends no update request.

The backend then:

1. Clones or `git pull --ff-only`s a dedicated HTTPS artifact checkout.
2. Rejects a dirty or diverged artifact checkout.
3. Validates `manifest.json`, chunk names, sizes, and SHA-256 values.
4. Assembles a candidate executable in `.backendos-update/release-*`.
5. Starts an external PowerShell helper. After the update API response has a
   short grace window to return, the helper force-terminates only the recorded
   old BackendOS PID if it is still alive.
6. Moves the current EXE into the private `.backendos-update/release-*`
   staging directory and atomically swaps in the verified candidate.
7. Starts the candidate with a private PyInstaller extraction directory,
   rather than an arbitrary shared `%TEMP%`, then checks the local `/health`
   endpoint.
8. During an update launch, the candidate atomically refreshes the complete
   BackendOS-owned `extension bus` and shipped runtime launchers. Successful
   health checks delete the temporary backup. On a failed health check, the
   old EXE is restored and the failed candidate/logs remain only in its private
   release directory for diagnosis.

User-owned files such as `.env`, `license.json`, `bridge_settings.json`, data,
and logs are not part of the artifact checkout and are not overwritten.

Every ordinary packaged EXE launch also refreshes the BackendOS-owned bundle,
so manually replacing `gpt_agent.exe` repairs stale Extension files on the next
open. A normal launch warns and keeps the existing bundle if that refresh fails;
an updater-launched candidate fails closed and rolls back instead.

## Packaged Electron lane

The production build uses Model B: the release contains one `gpt_agent.exe`.
Electron and MCP Scanner are carried inside a lazy payload in the EXE's Python
archive, then materialized as managed folders beside the EXE after the license
gate. They are not PyInstaller `datas`, so the bootloader does not extract the
1+ GB sidecar payload before BackendOS can start.
The Electron allowlist includes only the host source, pinned provider assets,
the `kimetra` runtime, Electron's installed runtime, and the selected
`codex-chatgpt-web` 6.1.17 vendor tree. The Scanner allowlist includes its
built `dist` tree, production dependency closure, and the exact `node.exe`
runtime used to launch it. Repository metadata, development toolchains, tests,
caches, scratch files, and unused vendor snapshots are excluded.

After build, the EXE contains the validated allowlisted trees as a lazy
`managed_sidecar_payload` module. The first packaged launch decodes that
payload only after the license/setup gate, atomically creates
`external_electron\` and `MCP-Scanner\` beside the EXE, performs a full
verification, and writes a local managed-sidecar attestation under
`.gpt-agent\`. Subsequent launches use the adjacent folders plus the
attestation and a fast file inventory check, so they do not decode/copy or
re-hash the entire sidecar trees again. An update launch or inventory mismatch
forces full verification; an edited or stale sidecar then fails closed. The
packaged setup template defaults both
`MCP_SCANNER_AUTO_START=1` and `BACKENDOS_ELECTRON_AUTO_START=1`. The packaged
BackendOS process calls the existing lifecycle supervisor internally, so the
packaged path does not depend on system Python, Node, or an external
MCP-Scanner checkout. Source launches retain the existing explicit
`backend_os_supervisor.py` flow.

MCP Scanner is started on its local authenticated endpoint at
`127.0.0.1:38450` using the generated `MCP_SCANNER_AUTH_TOKEN`. If the
materialized Scanner bundle, embedded Node runtime, or health endpoint is
missing, packaged startup fails visibly instead of claiming that Scanner is
available.

The release manifest signs the single EXE image, which includes the lazy
sidecar payload. The materialized `external_electron\` and `MCP-Scanner\`
folders are a verified local cache; they are not separate public release
inputs.

## Failure semantics

The update fails closed when Git is unavailable, the checkout is dirty, the
manifest is malformed, a chunk hash is wrong, the candidate hash is wrong, the
recorded old PID cannot be stopped, the managed-bundle refresh fails, or the new
process fails health. The currently running executable is left untouched until
all staged checks have passed.
