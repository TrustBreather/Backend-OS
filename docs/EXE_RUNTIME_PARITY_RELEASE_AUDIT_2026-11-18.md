# BackendOS EXE Runtime Parity and Cross-Repo Release Audit — 2026-11-18

## Decision

**Release decision: `NO-GO` for a new production EXE from the current workspace.**

The source-level build contracts and the safe bundle validators are mostly
passing, but the release boundary is not yet proven. The two blocking concerns
are:

1. production build input for the Chrome Extension is a different checkout,
   `Chrome_Extension-Branch-for-obf`, and that checkout is heavily dirty; it is
   not the protected clean `Chrome_Extension` repository at its current `main`
   commit;
2. the existing `dist_armored` artifact is old and records a different dirty
   source commit. It does not contain the newly introduced
   `bridge_settings.default.json`, so it cannot prove the current EXE behavior.

The current source runtime and a fresh packaged-user runtime therefore **cannot
yet be claimed equivalent**. The audit found enough evidence to identify the
remaining gates and the exact next verification sequence, but it did not run a
new production build, publish, upgrade, rollback, or clean-machine EXE canary.

## Scope and provenance

Audit date: 2026-11-18 ICT.

Repositories and relevant revisions observed:

| Component | Path | Revision/state | Audit meaning |
|---|---|---|---|
| BackendOS source | `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated` | `6ba0892` on `codex/electron-cdp-browser-host-g0-g2`; dirty user work remains | Current source/build logic, not a clean release input |
| Electron Provider Studio | `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\external_electron` | `5273777` on `main`; clean after the UI commit | Current Electron source input |
| Protected Chrome Extension | `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension` | `64aa3f9` on `main`; clean, ahead of origin | Protected source repository; not the path selected by `build.spec` |
| Production Extension input | `C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension-Branch-for-obf` | `4dc106b` on `feature-deepseek-headless-cookie`; many modified/untracked files | Actual hard-coded production input; provenance is not clean or pinned |
| MCP Scanner | `C:\Users\NCO\OneDrive\Desktop\New folder (22)\MCP-Scanner` | `245b20a` on `main`, clean | Current Scanner source contract input |
| Existing armored artifact | `C:\Users\NCO\OneDrive\Desktop\New folder (22)\backend-os-kernel-integrated\dist_armored` | Manifest source `f3999a0c...`, `source_worktree_dirty=true` | Historical artifact only; not evidence for `6ba0892` |

Pre-existing dirty files were preserved. This audit did not reset, clean,
overwrite, stage, or commit any of them.

## Runtime/build topology

```mermaid
flowchart LR
    B[BackendOS source] --> S[build.spec / build_exe.py]
    B --> A[build_armored.py]
    E[external_electron] --> A
    X[Chrome_Extension-Branch-for-obf/dist] --> A
    M[MCP-Scanner] --> A
    S --> D1[dist/gpt_agent.exe + runtime files]
    A --> D2[dist_armored/gpt_agent.exe + sidecar payload]
    D2 --> L[launcher + setup_files]
    L --> U[User setup directory]
    U --> R[BackendOS + Electron sidecar + Scanner + Extension bus]
```

The intended user precedence for global settings is now:

```text
user bridge_settings.json
    > packaged bridge_settings.default.json
    > DEFAULT_BRIDGE_SETTINGS source fallback
```

The packaged default snapshot is generated from the current global
`bridge_settings.json` by `build_default_settings.py`. It does not read
Electron profiles or the profile store, and removes known credential fields
before writing the snapshot.

## Gate-by-gate accounting

| Gate | Result | Evidence / limitation |
|---|---|---|
| Backend settings fallback preserves existing source behavior | `VERIFIED` | Existing settings/cache/host-routing tests pass; source fallback remains Extension-first when no packaged snapshot is present |
| Build-time global settings snapshot | `VERIFIED` at source/test level | `build_default_settings.py` preserves current policy and strips `vision_fallback_api_key` in a temp-output test |
| Snapshot included by normal `build_exe.py` | `VERIFIED` by source inspection | `copy_assets_to_dist()` writes `bridge_settings.default.json` after PyInstaller completes |
| Snapshot included by armored build | `VERIFIED` by source inspection | `build_armored.finalize()` writes it and `setup_files.MANAGED_RUNTIME_FILES` preserves it during managed refresh |
| New EXE actually contains the snapshot | `NOT RUN` | No new EXE was built in this audit |
| Existing `dist_armored` contains current snapshot | `FAIL` | `dist_armored/bridge_settings.default.json` is absent because artifact predates this change |
| Electron source allowlist | `VERIFIED` for current source | `validate_electron_source()` and Electron bundle contract tests pass; source manifest logic is content-addressed |
| MCP Scanner source allowlist | `VERIFIED` for current source | Scanner source/manifest contract tests pass |
| Extension manifest/resource references | `VERIFIED` for both inspected Extension trees | `find_missing_extension_references()` returned zero for protected source and obfuscated `dist`; asset-tree diff was empty |
| Extension production provenance | `BLOCKED` | `build.spec`/`build_armored.py` hard-code the dirty obf checkout, not the protected clean Extension repo |
| Extension simulation runner | `FAIL` | `tests/run-tests.js` printed `22 Failed` for all three providers but ends with `process.exit(0)`; it cannot be accepted as release evidence |
| Extension focused Node tests | `VERIFIED` within test scope | Protected clean checkout: 19 selected manifest/provider/dashboard tests passed |
| Existing sidecar manifest self-consistency | `VERIFIED` for old artifact only | Existing Electron and Scanner materialized manifests self-verify; this proves artifact integrity, not source parity |
| Existing artifact source parity | `FAIL` | Existing artifact records source `f3999a0c...`, dirty worktree, while current source is `6ba0892` |
| Release identity / public deploy proof | `NOT RUN` | No `--public-deploy-repo` release build was run; no new release identity was generated |
| Clean install / first launch / upgrade / rollback | `NOT RUN` | No clean-machine or isolated fresh-user EXE simulation was executed |
| Current dev runtime = fresh packaged-user runtime | `NOT VERIFIED` | Different source revisions, dirty Extension input, compiled-vs-source boundary, and no new artifact canary prevent this claim |

## BackendOS build/spec trace

### Normal PyInstaller path

`build_exe.py` invokes `PyInstaller --clean --noconfirm build.spec`, then copies
runtime assets into `dist`. The current source contract confirms:

- `build.spec` uses `launcher_entry.py` as the entrypoint;
- `bridge_core`, `core`, `api`, `jobs`, `mcp_core`, `swarm`, and `utils` Python
  modules are enumerated into hidden imports;
- external Electron and MCP Scanner source folders are validated before the
  build continues;
- the Extension tree is not copied by the normal `copy_assets_to_dist()` path;
  the user-facing normal build relies on the generated/managed bundle flow;
- `bridge_settings.default.json` is generated after the EXE build from the
  current global settings and is not the raw user settings file.

### Armored/production path

`build_armored.py` performs additional boundaries:

- resolves release identity and can verify a clean public deploy clone;
- injects only an Ed25519 public release-proof key into the isolated build
  workspace;
- compiles an allowlisted set of modules with Nuitka;
- runs PyInstaller for the one-file EXE;
- builds Electron and MCP Scanner as executable sidecars with manifests;
- copies the obfuscated Extension `dist` tree into `dist_armored/extension bus`;
- writes `release_identity.json` and `build_manifest.json`;
- writes the sanitized global settings default snapshot.

Important limitation: `_source_worktree_dirty()` records dirty state in release
identity but does not reject a dirty BackendOS source tree. A production gate
must therefore reject `source_worktree_dirty=true` before publication even
though the script can technically continue.

## Electron cross-repo trace

The Electron contract is comparatively strong at source level:

- source root is `BACKENDOS_ELECTRON_SOURCE` when explicitly configured,
  otherwise a hard-coded `external_electron` path;
- required files include `src/main.js`, `src/config.js`, Electron runtime,
  `kimetra`, the selected vendor runtime and provider snapshot;
- development paths such as `.git`, `.gpt-agent`, `scratch`, and `tests` are
  excluded from the runtime allowlist;
- sidecar materialization writes `bundle_manifest.json` and the artifact
  verifier rejects tampering;
- Electron source syntax check and focused UI contracts passed during this
  audit.

The gap is provenance, not the allowlist algorithm: the current source
manifest does not bind the sidecar to a Git commit or clean worktree. A
materialized Electron manifest can prove that the sidecar has not changed
since it was built, but it cannot prove that it was built from the intended
`external_electron` commit unless the outer artifact manifest records and
checks that revision.

## Chrome Extension cross-repo trace

The production path is not currently aligned with the protected repository:

```text
build.spec / build_armored.py
  -> C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension-Branch-for-obf\dist
```

The protected clean repository is:

```text
C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension
```

Observed evidence:

- protected `Chrome_Extension` is clean at `64aa3f9`;
- obfuscation input is on another branch at `4dc106b` and has extensive
  modified/untracked files, including provider, dashboard, generated asset and
  test changes;
- the obfuscated `dist` passes local-reference and asset-tree checks;
- selected hashes show `manifest.json` matches protected source, but the
  obfuscated JS files differ from source by design, so this does not prove the
  obfuscation input corresponds to the current protected commit;
- the production build has no immutable commit/hash assertion tying the obf
  checkout to `Chrome_Extension` `main`.

The clean protected Extension’s selected Node tests passed:

```text
node --test \
  tests/manifest-resource-integrity.test.js \
  tests/provider-entrypoint-smoke.test.js \
  tests/provider-registry.contract.test.js \
  tests/dashboard-provider-availability.test.js
=> 19 passed, 0 failed
```

That is useful source/test evidence, but it is not production-bundle evidence
because the production build selects the other checkout.

### Known simulation-runner defect

`Chrome_Extension/tests/run-tests.js` omits
`providers/runtime/swarm-worker-protocol.js` from its own `getProviderScripts()`
list even though the manifest includes it. The runtime therefore throws:

```text
[SwarmWorkerRuntime] Runtime dependencies missing. Check content_scripts order.
```

The same runner then ends with:

```js
main().catch(console.error).then(() => process.exit(0));
```

As a result, it printed `22 Failed` while returning exit code `0`. This is a
release-verification defect and should be fixed before relying on that runner.

## Security and artifact-boundary review

### Positive evidence

- release proof code injects a public Ed25519 key; the private key is not
  generated into the artifact;
- Electron and Scanner sidecars use content-addressed manifests;
- forbidden development paths are excluded by bundle contracts;
- `build_default_settings.py` recursively removes known API-key, token,
  password, secret, cookie and authorization fields;
- setup token generation keeps GPT, Electron-host and Scanner credentials in
  `.env`/runtime setup rather than in packaged global defaults;
- existing tests cover token persistence rejection and signed release-manifest
  behavior.

### Open security/release concerns

1. **Dirty input is allowed to reach identity/build.** The current release
   identity records dirty state but does not fail closed for the BackendOS
   source or the production Extension checkout.
2. **Extension source selection is hard-coded and ambiguous.** The protected
   clean repo and production obf checkout can silently diverge.
3. **Current EXE artifact is not current.** Existing `dist_armored` is marked
   dirty and predates the default-settings snapshot.
4. **Direct EXE launch has a path-parity risk.** `launcher.py` resolves setup
   files relative to the EXE directory, while `settings_manager.py` resolves
   `bridge_settings.json` from the process current working directory. The
   provided `start_backend.bat` performs `cd /d "%~dp0"`, but a user who
   double-clicks or launches `gpt_agent.exe` from another working directory
   may not read the beside-EXE default settings. This is `NOT VERIFIED` and is
   a concrete runtime-parity concern.
5. **The default snapshot is only verified at source/test level.** No new EXE
   was built and no fresh directory was started with the actual artifact.
6. **Simulation failure can be hidden by exit code.** The Extension runner's
   nonzero-failure behavior is not trustworthy until corrected.

## Fresh-user simulation plan and current result

The intended clean-user sequence is:

1. create an empty setup directory containing only the new `gpt_agent.exe`,
   `license.json`, and shipped release files;
2. launch through `start_backend.bat` or `start_all.bat` so CWD is the setup
   directory;
3. verify license/setup generation and generated `.env` token fields;
4. verify `bridge_settings.json` is absent initially and
   `bridge_settings.default.json` is present and loaded;
5. verify Electron and Scanner sidecars are extracted with executable layout
   and matching manifests;
6. verify Extension bus manifest/resources and asset hashes;
7. query `/health` and `/v1/bridge_settings`;
8. start one provider worker per configured route and run one canary task;
9. save one setting, restart, and prove user `bridge_settings.json` overrides
   the packaged default;
10. replace EXE with a newer artifact and verify managed sidecars refresh while
    user config/data/secrets survive;
11. test rollback to the previous EXE and confirm the prior sidecar payload is
    restored or the launch fails closed.

Current result: **`NOT RUN` against a new EXE**. The existing historical
`dist_armored` was inspected only. It contains a 555,587,788-byte EXE,
Electron/Scanner executable sidecar manifests and an Extension bus with zero
missing local references, and those old sidecar manifests self-verify. It also
has no `bridge_settings.default.json`, records source `f3999a0c...`, and marks
the source worktree dirty. Those facts are insufficient to claim a clean-user
parity result for current source `6ba0892`.

## Required pre-build closure sequence

Before production build/publication, the following must be closed:

1. Use an explicit, clean, committed Extension source revision; either build
   from the protected `Chrome_Extension` repo or make the obf checkout a
   reproducible derived input with source commit/hash metadata.
2. Add a fail-closed check that the BackendOS, Electron and Extension build
   inputs are clean or that an explicit dirty-build authorization is recorded.
3. Fix `tests/run-tests.js` to load `swarm-worker-protocol.js` and set
   `process.exitCode=1` when any assertion fails.
4. Build a new artifact and require:
   - `source_worktree_dirty=false`;
   - current source commits recorded for BackendOS, Electron, Extension and
     Scanner;
   - `bridge_settings.default.json` present and secret-free;
   - Electron/Scanner executable manifests valid;
   - Extension manifest/resource/asset checks pass;
   - release proof and artifact manifest present.
5. Run the fresh-user simulation in an isolated directory using the exact EXE,
   exact config and exact sidecars from that build.
6. Only after that can the result be called `integration-ready`; it should not
   be called `public stable` until clean-machine install, networking/soak,
   upgrade and rollback evidence also exist.

## Final acceptance accounting

- `VERIFIED`: source-level BackendOS settings/default snapshot logic and secret
  scrub tests.
- `VERIFIED`: current Electron UI syntax, focused contracts and live dashboard
  rendering.
- `VERIFIED`: protected Extension selected manifest/provider/dashboard tests.
- `VERIFIED`: current source-level Electron/Scanner/Extension reference
  validators return complete/no-missing results for the inspected trees.
- `FAIL`: Extension comprehensive simulation runner reports 22 failures while
  returning exit code 0.
- `BLOCKED`: production Extension provenance is not clean/pinned to the
  protected repo.
- `NOT VERIFIED`: new EXE contents, exact compiled commit parity, clean-user
  startup, network canary, upgrade, rollback and clean-machine install.
- `NO-GO`: release/publication decision until the blocked and failed gates are
  closed.
