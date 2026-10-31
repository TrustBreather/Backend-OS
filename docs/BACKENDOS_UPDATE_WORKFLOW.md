# BackendOS artifact update workflow

BackendOS updates are artifact updates. The public `TrustBreather/Backend-OS`
repository is not merged into the user's source tree.

## Developer release

Run the existing sequential build batch:

```text
C:\Users\NCO\OneDrive\Desktop\Backend-OS_deploy\Backend-OS_run-sequential-sync-build-copy-split-git-push.bat
```

The release pipeline performs the following gates:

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

The legacy public manifest currently binds the assembled executable to its
parts through byte counts and SHA-256 values. It does **not** yet contain a
signed proof or an explicit artifact commit binding. Therefore the current
workflow proves artifact consistency, but it does not by itself prove that the
manifest was authored by the release signer or that the public branch commit
is the intended release commit.

The following controls are intentionally tracked as open release work and must
not be described as implemented until independently verified:

- signed release manifest with a dedicated release verification key;
- immutable manifest/parts fetch at one Git commit;
- manifest commit equals the resolved public commit and embedded build identity;
- Authenticode publisher verification for the assembled executable;
- release key rotation and revocation policy;
- downgrade protection through a minimum supported release policy.

The source-level runtime license/tamper hardening is a separate control. It
does not make the current unsigned legacy artifact manifest a trust anchor.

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

## Failure semantics

The update fails closed when Git is unavailable, the checkout is dirty, the
manifest is malformed, a chunk hash is wrong, the candidate hash is wrong, the
recorded old PID cannot be stopped, the managed-bundle refresh fails, or the new
process fails health. The currently running executable is left untouched until
all staged checks have passed.
