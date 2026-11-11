# Signed public release manifest v2

## Scope

This contract prepares BackendOS for a single signed `manifest.json` in the
public artifact repository. It is an artifact provenance control, not a
customer-license file and not a substitute for the local license verifier.

Private Ed25519 signing material must remain outside this repository, the
artifact checkout, `.env`, and build output. The production artifact receives
only the matching public verification key through an isolated build workspace.

## One-file format

The signed v2 manifest has these neutral fields:

```json
{
  "format": "backendos-artifact-v2",
  "origin": "40-char-source-commit",
  "base": "40-char-public-base-commit",
  "sequence": 78,
  "track": "stable",
  "floor": 77,
  "image": {"name": "gpt_agent.exe", "bytes": 1, "digest": "..."},
  "segments": [{"name": "gpt_agent.exe.part001", "bytes": 1, "digest": "..."}],
  "original_file": "gpt_agent.exe",
  "original_bytes": 1,
  "original_sha256": "...",
  "chunk_size_mib": 23,
  "chunk_count": 1,
  "chunks": [{"file": "gpt_agent.exe.part001", "bytes": 1, "sha256": "..."}],
  "proof": {"data": "base64-ed25519-signature"}
}
```

`original_*` and `chunks` remain only as a signed migration bridge for existing
clients that understand the legacy manifest. The v2 parser rejects any mismatch
between those fields and `image`/`segments`.

By default `floor = max(1, sequence - 1)`, allowing the previous release to
upgrade. The operator may explicitly lower the signed floor for older clients.
Legacy clients ignore this floor; it is enforced by v2-aware clients only.

The signature covers canonical UTF-8 JSON with sorted keys and compact
separators after omitting only `proof`, prefixed by the fixed domain marker
`BACKENDOS_RELEASE_MANIFEST_V2`. `proof` contains only `data`; it does not
expose a key identifier. New clients try their small embedded public-key ring
during verification.

This deployment intentionally reuses the existing license public/private key
pair at the user's request. The domain marker prevents a release proof from
being interpreted as a license payload signature, but compromise of the shared
private key would still affect both protocols. No private key is ever embedded
or committed.

## Build and publish sequence

1. Keep the existing `license_public_key.pem` unchanged. It remains the public
   trust anchor used by the license verifier and the release-proof verifier.
2. Keep the matching private key outside the repository.
3. The build reads `license_public_key.pem` automatically and sets
   `REQUIRE_PROOF=True` in the packaged trust module.
4. Set only `BACKENDOS_PROOF_PRIVATE_KEY` and invoke the tracked
   `scripts\release\publish_signed_release.bat`. Its first step checks the
   public checkout, base commit, clean source provenance, and signing keys
   **before copying** anything.
5. The batch copies and hash-verifies the built artifact and build-local
   `release_identity.json` in the public artifact checkout.
6. The publisher runs `split.py`, signs the
   one v2 manifest, verifies parts/signature locally, removes the build-local
   `release_identity.json`, stages only the manifest and artifact parts,
   commits, pushes, and verifies public GitHub content over HTTPS.

The production build output consists of `gpt_agent.exe`, the allowlisted
`external_electron` folder, and the allowlisted `MCP-Scanner` folder including
its `node.exe` runtime. Each sidecar folder has a root `bundle_manifest.json`;
the client verifies them once, caches a local attestation, and starts quickly
on later launches. They are not embedded into the one-file Python EXE.

The current signed-v2 publisher still signs and publishes the EXE image and
its split segments only. Do not publish a folder-mode build through that
publisher until its signed sidecar metadata/staging path is enabled; otherwise
an update could replace the EXE without transporting the matching sidecar
folders. This is an explicit release gate, not a silent fallback.

Do not run the signer with a private key stored in `.env`. Do not commit the
private key or copy it into the public artifact checkout.

## Verification outcomes

| Case | Expected outcome |
|---|---|
| Legacy v1 manifest in source compatibility mode | Accepted |
| Legacy v1 manifest in packaged production mode | Rejected |
| Signed v2 manifest with matching proof | Accepted |
| Modified image, segment, provenance, or policy after signing | Rejected |
| Proof made by an unknown key | Rejected |
| Dirty source provenance | Publisher rejects before commit/push |
| Legacy/v2 mirror mismatch | Rejected |

## Limits

The v2 manifest makes a patched or substituted artifact fail the official
release verification chain while the verifier remains intact. It does not make
client-only software invulnerable to a local administrator replacing the entire
binary and its verifier. Authenticode, clean-install provenance, and a rebuilt
artifact matrix remain separate release gates.
