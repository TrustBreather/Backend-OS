"""Artifact-based BackendOS update manager.

The public repository is an artifact repository, not a source checkout for the
client runtime.  Updates therefore use ``git pull --ff-only`` only to refresh a
dedicated artifact checkout, then verify the published manifest and assemble a
candidate executable in a private staging directory.

The current executable is never replaced by this module directly.  A separate
PowerShell helper waits for the parent process to exit, performs the atomic
swap, restarts the candidate, and restores the previous executable if the
health check fails.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Optional
from urllib.parse import urlparse

from build_identity import RELEASE_NUMBER
from release_manifest import MANIFEST_FORMAT_V2, ManifestProofError, verify_manifest_proof
from release_trust import PROOF_PUBLIC_KEYS, REQUIRE_PROOF


DEFAULT_REPOSITORY_URL = "https://github.com/TrustBreather/Backend-OS.git"
DEFAULT_BRANCH = "main"
MANIFEST_NAME = "manifest.json"
EXPECTED_EXECUTABLE_NAME = "gpt_agent.exe"
MAX_MANIFEST_BYTES = 256 * 1024
MAX_CHUNKS = 128
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024 * 1024
CHUNK_NAME_RE = re.compile(r"^gpt_agent\.exe\.part[0-9]{3,}$", re.IGNORECASE)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
SHA1_RE = re.compile(r"^[0-9a-f]{40}$", re.IGNORECASE)
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
TRACK_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")


class UpdateError(RuntimeError):
    """An update operation failed closed without touching the running EXE."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class UpdateConfig:
    repository_url: str = DEFAULT_REPOSITORY_URL
    branch: str = DEFAULT_BRANCH
    repository_dir: Optional[Path] = None
    runtime_dir: Optional[Path] = None
    current_executable: Optional[Path] = None
    health_url: Optional[str] = None
    health_timeout_sec: int = 60
    git_timeout_sec: int = 120
    parent_exit_grace_sec: int = 2
    parent_force_kill_timeout_sec: int = 10


@dataclass(frozen=True)
class ArtifactChunk:
    filename: str
    byte_count: int
    sha256: str


@dataclass(frozen=True)
class ReleaseManifest:
    original_file: str
    original_bytes: int
    original_sha256: str
    chunk_size_mib: int
    chunks: tuple[ArtifactChunk, ...]
    format: str = "backendos-artifact-v1"
    origin: Optional[str] = None
    base: Optional[str] = None
    sequence: Optional[int] = None
    track: Optional[str] = None
    floor: Optional[int] = None

    @property
    def chunk_count(self) -> int:
        return len(self.chunks)


def _runtime_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _current_executable(config: UpdateConfig) -> Path:
    path = config.current_executable
    if path is None:
        if not getattr(sys, "frozen", False):
            raise UpdateError(
                "UPDATE_PACKAGED_ONLY",
                "Replacing the running executable is supported only in packaged mode.",
            )
        path = Path(sys.executable)
    path = path.expanduser().resolve()
    if path.name.lower() != EXPECTED_EXECUTABLE_NAME:
        raise UpdateError(
            "UPDATE_TARGET_INVALID",
            f"Update target must be {EXPECTED_EXECUTABLE_NAME}, got {path.name!r}.",
        )
    return path


def _config_with_defaults(config: Optional[UpdateConfig]) -> UpdateConfig:
    if config is not None:
        return config

    repository_url = os.getenv("BACKENDOS_UPDATE_REPOSITORY_URL", DEFAULT_REPOSITORY_URL).strip()
    branch = os.getenv("BACKENDOS_UPDATE_BRANCH", DEFAULT_BRANCH).strip()
    repository_dir_raw = os.getenv("BACKENDOS_UPDATE_REPOSITORY_DIR", "").strip()
    runtime_dir = _runtime_directory()
    repository_dir = Path(repository_dir_raw).expanduser() if repository_dir_raw else (
        runtime_dir / "update-artifacts" / "Backend-OS"
    )
    return UpdateConfig(
        repository_url=repository_url,
        branch=branch,
        repository_dir=repository_dir,
        runtime_dir=runtime_dir,
        health_url=os.getenv("BACKENDOS_UPDATE_HEALTH_URL", "").strip() or None,
    )


def _validate_config(config: UpdateConfig) -> UpdateConfig:
    parsed = urlparse(config.repository_url)
    if (
        parsed.scheme.lower() != "https"
        or parsed.netloc.lower() != "github.com"
        or parsed.path.rstrip("/").lower() not in {"/trustbreather/backend-os", "/trustbreather/backend-os.git"}
    ):
        raise UpdateError(
            "UPDATE_REPOSITORY_INVALID",
            "The update repository must be the fixed HTTPS TrustBreather/Backend-OS repository.",
        )
    if not BRANCH_RE.fullmatch(config.branch):
        raise UpdateError("UPDATE_BRANCH_INVALID", "The update branch contains unsupported characters.")
    if not 15 <= int(config.health_timeout_sec) <= 300:
        raise UpdateError("UPDATE_TIMEOUT_INVALID", "Health timeout must be between 15 and 300 seconds.")
    if not 15 <= int(config.git_timeout_sec) <= 600:
        raise UpdateError("UPDATE_TIMEOUT_INVALID", "Git timeout must be between 15 and 600 seconds.")
    if not 1 <= int(config.parent_exit_grace_sec) <= 10:
        raise UpdateError("UPDATE_TIMEOUT_INVALID", "Parent exit grace must be between 1 and 10 seconds.")
    if not 2 <= int(config.parent_force_kill_timeout_sec) <= 30:
        raise UpdateError("UPDATE_TIMEOUT_INVALID", "Forced parent exit timeout must be between 2 and 30 seconds.")

    runtime_dir = (config.runtime_dir or _runtime_directory()).expanduser().resolve()
    repository_dir = (config.repository_dir or (runtime_dir / "update-artifacts" / "Backend-OS")).expanduser().resolve()
    return UpdateConfig(
        repository_url=config.repository_url,
        branch=config.branch,
        repository_dir=repository_dir,
        runtime_dir=runtime_dir,
        current_executable=config.current_executable,
        health_url=config.health_url,
        health_timeout_sec=int(config.health_timeout_sec),
        git_timeout_sec=int(config.git_timeout_sec),
        parent_exit_grace_sec=int(config.parent_exit_grace_sec),
        parent_force_kill_timeout_sec=int(config.parent_force_kill_timeout_sec),
    )


def _run_process(command: list[str], *, cwd: Optional[Path], timeout: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise UpdateError("UPDATE_GIT_UNAVAILABLE", "Git is not installed or not available on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError("UPDATE_GIT_TIMEOUT", "The artifact repository operation timed out.") from exc
    except OSError as exc:
        raise UpdateError("UPDATE_PROCESS_FAILED", f"Could not start the update process: {exc}") from exc


def _run_git(args: list[str], *, cwd: Path, timeout: int) -> str:
    result = _run_process(["git", "-C", str(cwd), *args], cwd=None, timeout=timeout)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-1000:]
        raise UpdateError("UPDATE_GIT_FAILED", f"git {' '.join(args[:2])} failed: {detail}")
    return result.stdout.strip()


def _canonical_repository_url(value: str) -> str:
    parsed = urlparse(value.strip())
    path = parsed.path.rstrip("/").lower()
    if path.endswith(".git"):
        path = path[:-4]
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"


def _ensure_artifact_repository(config: UpdateConfig) -> tuple[Path, str]:
    repository_dir = config.repository_dir
    assert repository_dir is not None
    repository_dir.parent.mkdir(parents=True, exist_ok=True)

    if not repository_dir.exists():
        result = _run_process(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--branch",
                config.branch,
                config.repository_url,
                str(repository_dir),
            ],
            cwd=repository_dir.parent,
            timeout=config.git_timeout_sec,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()[-1000:]
            raise UpdateError("UPDATE_GIT_FAILED", f"Could not clone the artifact repository: {detail}")
    elif not (repository_dir / ".git").exists():
        raise UpdateError("UPDATE_REPOSITORY_INVALID", "The artifact directory exists but is not a Git checkout.")

    configured_remote = _run_git(["config", "--get", "remote.origin.url"], cwd=repository_dir, timeout=config.git_timeout_sec)
    if _canonical_repository_url(configured_remote) != _canonical_repository_url(config.repository_url):
        raise UpdateError("UPDATE_REMOTE_MISMATCH", "The artifact checkout remote is not the trusted Backend-OS repository.")

    status = _run_git(["status", "--porcelain", "--untracked-files=normal"], cwd=repository_dir, timeout=config.git_timeout_sec)
    if status:
        raise UpdateError("UPDATE_REPOSITORY_DIRTY", "The artifact checkout has local changes; refusing to pull over them.")

    _run_git(["pull", "--ff-only", "origin", config.branch], cwd=repository_dir, timeout=config.git_timeout_sec)
    head = _run_git(["rev-parse", "HEAD"], cwd=repository_dir, timeout=config.git_timeout_sec)
    if not re.fullmatch(r"[0-9a-f]{40}", head, re.IGNORECASE):
        raise UpdateError("UPDATE_GIT_FAILED", "The artifact checkout returned an invalid HEAD commit.")
    return repository_dir, head.lower()


def _resolve_chunk_path(repository_dir: Path, filename: str) -> Path:
    if not CHUNK_NAME_RE.fullmatch(filename):
        raise UpdateError("UPDATE_MANIFEST_INVALID", f"Unsupported chunk filename: {filename!r}")
    path = (repository_dir / filename).resolve()
    if path.parent != repository_dir.resolve():
        raise UpdateError("UPDATE_MANIFEST_INVALID", "A chunk escaped the artifact repository directory.")
    return path


def _manifest_proof_policy() -> tuple[bool, tuple[str, ...]]:
    """Return build-injected production policy without using a runtime env flag."""
    if not PROOF_PUBLIC_KEYS and not getattr(sys, "frozen", False):
        candidate = Path(__file__).resolve().parent / "license_public_key.pem"
        if candidate.is_file():
            try:
                pem = candidate.read_text(encoding="utf-8")
                return bool(REQUIRE_PROOF), (pem,)
            except OSError:
                pass
    return bool(REQUIRE_PROOF), tuple(PROOF_PUBLIC_KEYS)


def _parse_chunks(
    chunks_payload: Any,
    *,
    name_field: str,
    digest_field: str,
) -> tuple[ArtifactChunk, ...]:
    if not isinstance(chunks_payload, list) or not 1 <= len(chunks_payload) <= MAX_CHUNKS:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest segments list is invalid.")

    chunks: list[ArtifactChunk] = []
    seen: set[str] = set()
    total_bytes = 0
    for item in chunks_payload:
        if not isinstance(item, dict):
            raise UpdateError("UPDATE_MANIFEST_INVALID", "A manifest segment entry is not an object.")
        filename = item.get(name_field)
        byte_count = item.get("bytes")
        sha256 = str(item.get(digest_field, "")).upper()
        if not isinstance(filename, str) or not CHUNK_NAME_RE.fullmatch(filename):
            raise UpdateError("UPDATE_MANIFEST_INVALID", "A manifest segment name is invalid.")
        normalized_name = filename.casefold()
        if normalized_name in seen:
            raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest contains duplicate segments.")
        if type(byte_count) is not int or not 1 <= byte_count <= MAX_ARTIFACT_BYTES:
            raise UpdateError("UPDATE_MANIFEST_INVALID", "A manifest segment byte count is invalid.")
        if not SHA256_RE.fullmatch(sha256):
            raise UpdateError("UPDATE_MANIFEST_INVALID", "A manifest segment digest is invalid.")
        seen.add(normalized_name)
        total_bytes += byte_count
        chunks.append(ArtifactChunk(filename, byte_count, sha256))
    return tuple(chunks)


def _parse_v1_manifest(payload: dict[str, Any]) -> ReleaseManifest:
    original_file = payload.get("original_file")
    original_bytes = payload.get("original_bytes")
    original_sha256 = str(payload.get("original_sha256", "")).upper()
    chunk_size_mib = payload.get("chunk_size_mib")
    if original_file != EXPECTED_EXECUTABLE_NAME:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest does not describe gpt_agent.exe.")
    if type(original_bytes) is not int or not 1 <= original_bytes <= MAX_ARTIFACT_BYTES:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest original_bytes value is invalid.")
    if not SHA256_RE.fullmatch(original_sha256):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest original_sha256 value is invalid.")
    if type(chunk_size_mib) is not int or not 1 <= chunk_size_mib <= 1024:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest chunk_size_mib value is invalid.")
    chunks = _parse_chunks(payload.get("chunks"), name_field="file", digest_field="sha256")
    if type(payload.get("chunk_count")) is not int or payload["chunk_count"] != len(chunks):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest chunk_count does not match chunks.")
    if sum(chunk.byte_count for chunk in chunks) != original_bytes:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "Chunk byte counts do not equal original_bytes.")
    return ReleaseManifest(original_file, original_bytes, original_sha256, chunk_size_mib, chunks)


def _parse_v2_manifest(payload: dict[str, Any], public_keys: tuple[str, ...]) -> ReleaseManifest:
    expected_fields = {
        "format", "origin", "base", "sequence", "track", "floor", "image", "segments", "proof",
        # Retained inside the same signed manifest solely so installed legacy
        # clients can parse the first v2 release and update themselves.
        "original_file", "original_bytes", "original_sha256", "chunk_size_mib", "chunk_count", "chunks",
    }
    if set(payload) != expected_fields:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The v2 manifest fields are unsupported or incomplete.")
    origin = payload.get("origin")
    base = payload.get("base")
    sequence = payload.get("sequence")
    track = payload.get("track")
    floor = payload.get("floor")
    image = payload.get("image")
    if not isinstance(origin, str) or not SHA1_RE.fullmatch(origin):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest origin is invalid.")
    if not isinstance(base, str) or not SHA1_RE.fullmatch(base):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest base is invalid.")
    if type(sequence) is not int or sequence < 1:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest sequence is invalid.")
    if not isinstance(track, str) or not TRACK_RE.fullmatch(track):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest track is invalid.")
    if type(floor) is not int or not 1 <= floor <= sequence:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest floor is invalid.")
    if not isinstance(image, dict) or set(image) != {"name", "bytes", "digest"}:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest image is invalid.")
    original_file = image.get("name")
    original_bytes = image.get("bytes")
    original_sha256 = str(image.get("digest", "")).upper()
    if original_file != EXPECTED_EXECUTABLE_NAME:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest image does not describe gpt_agent.exe.")
    if type(original_bytes) is not int or not 1 <= original_bytes <= MAX_ARTIFACT_BYTES:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest image byte count is invalid.")
    if not SHA256_RE.fullmatch(original_sha256):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The manifest image digest is invalid.")
    chunks = _parse_chunks(payload.get("segments"), name_field="name", digest_field="digest")
    if sum(chunk.byte_count for chunk in chunks) != original_bytes:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "Segment byte counts do not equal image bytes.")
    legacy = _parse_v1_manifest(payload)
    if (
        legacy.original_file != original_file
        or legacy.original_bytes != original_bytes
        or legacy.original_sha256 != original_sha256
        or legacy.chunks != chunks
    ):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "Legacy compatibility fields do not match the signed v2 image.")
    try:
        verify_manifest_proof(payload, public_keys)
    except ManifestProofError as exc:
        raise UpdateError("UPDATE_MANIFEST_PROOF_INVALID", str(exc)) from exc
    return ReleaseManifest(
        original_file,
        original_bytes,
        original_sha256,
        0,
        chunks,
        format=MANIFEST_FORMAT_V2,
        origin=origin.lower(),
        base=base.lower(),
        sequence=sequence,
        track=track,
        floor=floor,
    )


def parse_release_manifest_payload(
    payload: Any,
    *,
    public_keys: Optional[tuple[str, ...]] = None,
    require_proof: Optional[bool] = None,
) -> ReleaseManifest:
    """Parse one legacy or signed v2 manifest under an explicit trust policy."""
    if not isinstance(payload, dict):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The artifact manifest must be a JSON object.")
    configured_required, configured_keys = _manifest_proof_policy()
    effective_keys = configured_keys if public_keys is None else tuple(public_keys)
    effective_required = configured_required if require_proof is None else bool(require_proof)
    if payload.get("format") == MANIFEST_FORMAT_V2:
        return _parse_v2_manifest(payload, effective_keys)
    if "format" in payload and payload["format"] not in (None, "backendos-artifact-v1"):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "Unsupported release manifest format.")
    if effective_required:
        raise UpdateError("UPDATE_MANIFEST_PROOF_REQUIRED", "A signed v2 artifact manifest is required.")
    return _parse_v1_manifest(payload)


def decode_manifest_json(raw: bytes, *, max_bytes: int = MAX_MANIFEST_BYTES) -> dict[str, Any]:
    """Decode bounded JSON, rejecting ambiguous duplicate keys at every depth."""
    if len(raw) > max_bytes:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The artifact manifest is unexpectedly large.")

    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for name, value in pairs:
            if name in result:
                raise ValueError(f"Duplicate JSON member: {name}")
            result[name] = value
        return result

    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The artifact manifest is not valid unambiguous UTF-8 JSON.") from exc
    if not isinstance(payload, dict):
        raise UpdateError("UPDATE_MANIFEST_INVALID", "The artifact manifest must be a JSON object.")
    return payload


def load_release_manifest(
    repository_dir: Path,
    *,
    public_keys: Optional[tuple[str, ...]] = None,
    require_proof: Optional[bool] = None,
) -> ReleaseManifest:
    manifest_path = repository_dir / MANIFEST_NAME
    try:
        raw = manifest_path.read_bytes()
    except OSError as exc:
        raise UpdateError("UPDATE_MANIFEST_MISSING", f"Could not read {MANIFEST_NAME}: {exc}") from exc
    payload = decode_manifest_json(raw)
    return parse_release_manifest_payload(payload, public_keys=public_keys, require_proof=require_proof)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        raise UpdateError("UPDATE_FILE_READ_FAILED", f"Could not read {path.name}: {exc}") from exc
    return digest.hexdigest().upper()


def _verify_chunk(path: Path, chunk: ArtifactChunk) -> None:
    try:
        actual_bytes = path.stat().st_size
    except OSError as exc:
        raise UpdateError("UPDATE_CHUNK_MISSING", f"Missing artifact chunk {chunk.filename}: {exc}") from exc
    if actual_bytes != chunk.byte_count:
        raise UpdateError(
            "UPDATE_CHUNK_INVALID",
            f"Chunk {chunk.filename} has {actual_bytes} bytes; expected {chunk.byte_count}.",
        )
    actual_sha256 = sha256_file(path)
    if actual_sha256 != chunk.sha256:
        raise UpdateError(
            "UPDATE_CHUNK_INVALID",
            f"Chunk {chunk.filename} SHA-256 mismatch.",
        )


def _assemble_candidate(repository_dir: Path, manifest: ReleaseManifest, staging_dir: Path) -> Path:
    candidate = staging_dir / EXPECTED_EXECUTABLE_NAME
    try:
        with candidate.open("wb") as output:
            for chunk in manifest.chunks:
                source = _resolve_chunk_path(repository_dir, chunk.filename)
                _verify_chunk(source, chunk)
                with source.open("rb") as input_handle:
                    shutil.copyfileobj(input_handle, output, length=1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
    except UpdateError:
        raise
    except OSError as exc:
        raise UpdateError("UPDATE_ASSEMBLE_FAILED", f"Could not assemble the candidate executable: {exc}") from exc

    actual_bytes = candidate.stat().st_size
    actual_sha256 = sha256_file(candidate)
    if actual_bytes != manifest.original_bytes or actual_sha256 != manifest.original_sha256:
        raise UpdateError("UPDATE_CANDIDATE_INVALID", "Assembled candidate does not match manifest.")
    return candidate


def _health_url(config: UpdateConfig) -> str:
    value = config.health_url or f"http://127.0.0.1:{os.getenv('PORT', '3210')}/health"
    parsed = urlparse(value)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise UpdateError("UPDATE_HEALTH_URL_INVALID", "Update health checks must target the local backend.")
    return value


def _helper_source() -> Path:
    if getattr(sys, "frozen", False):
        bundled = Path(getattr(sys, "_MEIPASS", "")) / "backend_update_helper.ps1"
        if bundled.is_file():
            return bundled
    source = Path(__file__).resolve().with_name("backend_update_helper.ps1")
    if source.is_file():
        return source
    raise UpdateError("UPDATE_HELPER_MISSING", "The bundled update helper is missing.")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise UpdateError("UPDATE_STATE_WRITE_FAILED", f"Could not write update state: {exc}") from exc


def _cleanup_old_staging(runtime_dir: Path) -> None:
    update_root = runtime_dir / ".backendos-update"
    if not update_root.exists():
        return
    cutoff = time.time() - 24 * 60 * 60
    for candidate in update_root.glob("release-*"):
        try:
            if candidate.is_dir() and candidate.stat().st_mtime < cutoff:
                shutil.rmtree(candidate)
        except OSError:
            # A concurrent helper may still own this directory. It is safe to
            # leave it for the next bounded cleanup pass.
            continue


def _current_sha256(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    return sha256_file(path)


def _verify_release_transition(manifest: ReleaseManifest) -> None:
    """Reject signed downgrades or unsupported upgrades before staging a candidate.

    The installed executable's build identity is the local version anchor;
    an untrusted remote manifest must never define that anchor itself.
    """
    if manifest.format != MANIFEST_FORMAT_V2:
        return
    if manifest.track != "stable":
        raise UpdateError("UPDATE_RELEASE_TRACK_UNSUPPORTED", "Only signed stable releases may update this client.")
    if type(RELEASE_NUMBER) is not int or RELEASE_NUMBER < 1:
        if _manifest_proof_policy()[0]:
            raise UpdateError("UPDATE_LOCAL_REVISION_UNKNOWN", "Packaged release identity is unavailable.")
        return  # Source/dev compatibility mode has no packaged release identity.
    if manifest.sequence < RELEASE_NUMBER:
        raise UpdateError("UPDATE_DOWNGRADE_REJECTED", "A signed artifact release is older than the installed release.")
    if RELEASE_NUMBER < manifest.floor:
        raise UpdateError("UPDATE_CLIENT_BELOW_FLOOR", "The installed release is below the minimum supported upgrade floor.")


def _verify_same_release_identity(manifest: ReleaseManifest, current_sha256: Optional[str]) -> None:
    """A numbered v2 release cannot silently replace different installed bytes."""
    if (
        manifest.format == MANIFEST_FORMAT_V2
        and type(RELEASE_NUMBER) is int
        and RELEASE_NUMBER > 0
        and manifest.sequence == RELEASE_NUMBER
        and current_sha256 is not None
        and current_sha256 != manifest.original_sha256
    ):
        raise UpdateError(
            "UPDATE_RELEASE_IDENTITY_CONFLICT",
            "The signed release number matches the installed version but the executable SHA-256 differs.",
        )


def _verify_signed_checkout(repository_dir: Path, head: str, manifest: ReleaseManifest, *, timeout: int) -> None:
    """Bind a signed v2 release to one immutable Git commit snapshot.

    A depth-one clone has no traversable HEAD^, but its commit object still
    records the direct parent.  Do not replace this with a rev-list heuristic.
    """
    if manifest.format != MANIFEST_FORMAT_V2:
        return
    current_head = _run_git(["rev-parse", "HEAD"], cwd=repository_dir, timeout=timeout).lower()
    if current_head != head:
        raise UpdateError("UPDATE_SNAPSHOT_CHANGED", "Artifact Git HEAD changed during release verification.")
    commit = _run_git(["cat-file", "-p", head], cwd=repository_dir, timeout=timeout)
    headers = commit.split("\n\n", 1)[0].splitlines()
    parents = [line[7:].strip().lower() for line in headers if line.startswith("parent ")]
    if len(parents) != 1 or parents[0] != manifest.base:
        raise UpdateError("UPDATE_MANIFEST_BASE_MISMATCH", "Signed release base is not Git HEAD's direct parent.")
    # Require the manifest and parts to be committed in this same checkout.
    tracked = _run_git(
        ["ls-files", "--error-unmatch", "--", MANIFEST_NAME, *(part.filename for part in manifest.chunks)],
        cwd=repository_dir, timeout=timeout,
    ).splitlines()
    if len(tracked) != len(manifest.chunks) + 1:
        raise UpdateError("UPDATE_SNAPSHOT_INVALID", "Signed release files are not all tracked by Git.")
    if _run_git(["status", "--porcelain", "--untracked-files=normal"], cwd=repository_dir, timeout=timeout):
        raise UpdateError("UPDATE_SNAPSHOT_CHANGED", "Artifact checkout changed during release verification.")


def _base_result(*, head: str, manifest: ReleaseManifest, current_sha256: Optional[str]) -> dict[str, Any]:
    available = current_sha256 != manifest.original_sha256
    return {
        "status": "UPDATE_AVAILABLE" if available else "UP_TO_DATE",
        "available": available,
        "artifact_commit": head,
        "current_sha256": current_sha256,
        "remote_sha256": manifest.original_sha256,
        "remote_bytes": manifest.original_bytes,
        "chunk_count": manifest.chunk_count,
        "manifest_format": manifest.format,
        "manifest_origin": manifest.origin,
        "release_sequence": manifest.sequence,
        "release_track": manifest.track,
    }


def check_update(config: Optional[UpdateConfig] = None) -> dict[str, Any]:
    cfg = _validate_config(_config_with_defaults(config))
    repository_dir, head = _ensure_artifact_repository(cfg)
    manifest = load_release_manifest(repository_dir)
    _verify_release_transition(manifest)
    _verify_signed_checkout(repository_dir, head, manifest, timeout=cfg.git_timeout_sec)
    current_path = _current_executable(cfg) if (getattr(sys, "frozen", False) or cfg.current_executable) else None
    current_sha256 = _current_sha256(current_path) if current_path else None
    _verify_same_release_identity(manifest, current_sha256)
    return _base_result(head=head, manifest=manifest, current_sha256=current_sha256)


def _prepare_candidate(config: UpdateConfig) -> tuple[dict[str, Any], Path]:
    repository_dir, head = _ensure_artifact_repository(config)
    manifest = load_release_manifest(repository_dir)
    _verify_release_transition(manifest)
    _verify_signed_checkout(repository_dir, head, manifest, timeout=config.git_timeout_sec)
    target = _current_executable(config)
    if not target.is_file():
        raise UpdateError("UPDATE_TARGET_MISSING", f"The current executable does not exist: {target}")
    current_sha256 = _current_sha256(target)
    _verify_same_release_identity(manifest, current_sha256)
    result = _base_result(head=head, manifest=manifest, current_sha256=current_sha256)
    if not result["available"]:
        _verify_signed_checkout(repository_dir, head, manifest, timeout=config.git_timeout_sec)
        return result, target

    runtime_dir = config.runtime_dir or target.parent
    staging_root = runtime_dir / ".backendos-update"
    staging_root.mkdir(parents=True, exist_ok=True)
    _cleanup_old_staging(runtime_dir)
    staging_dir = Path(tempfile.mkdtemp(prefix="release-", dir=str(staging_root)))
    try:
        candidate = _assemble_candidate(repository_dir, manifest, staging_dir)
        _verify_signed_checkout(repository_dir, head, manifest, timeout=config.git_timeout_sec)
        helper = _helper_source()
        staged_helper = staging_dir / helper.name
        shutil.copy2(helper, staged_helper)

        # Keep every updater-owned transient file in the private release
        # directory.  In particular, never leave ``gpt_agent.exe.backup.*``
        # beside the user's executable after a successful update.
        backup = staging_dir / f"previous-{EXPECTED_EXECUTABLE_NAME}"
        state_path = staging_dir / "update_state.json"
        result_path = staging_dir / "update_result.json"
        stdout_path = staging_dir / "candidate.stdout.log"
        stderr_path = staging_dir / "candidate.stderr.log"
        state = {
            "schema_version": 1,
            "parent_pid": os.getpid(),
            "target_path": str(target),
            "candidate_path": str(candidate),
            "backup_path": str(backup),
            "expected_sha256": manifest.original_sha256,
            "expected_bytes": manifest.original_bytes,
            "health_url": _health_url(config),
            "health_timeout_sec": config.health_timeout_sec,
            # The helper gives the already-returned API response a short window
            # to leave the process, then terminates exactly this recorded PID.
            # It never kills by image name or a broad process pattern.
            "parent_exit_grace_sec": config.parent_exit_grace_sec,
            "parent_force_kill_timeout_sec": config.parent_force_kill_timeout_sec,
            "candidate_stdout_path": str(stdout_path),
            "candidate_stderr_path": str(stderr_path),
            "refresh_managed_assets": True,
            "state_path": str(state_path),
            "result_path": str(result_path),
        }
        _write_json_atomic(state_path, state)
        result.update({
            "status": "UPDATE_STAGED",
            "staging_dir": str(staging_dir),
            "state_path": str(state_path),
            "candidate_stdout_path": str(stdout_path),
            "candidate_stderr_path": str(stderr_path),
        })
        return result, target
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def apply_update(config: Optional[UpdateConfig] = None) -> dict[str, Any]:
    cfg = _validate_config(_config_with_defaults(config))
    result, target = _prepare_candidate(cfg)
    if result["status"] != "UPDATE_STAGED":
        return result

    state_path = Path(result["state_path"])
    helper_path = state_path.parent / "backend_update_helper.ps1"
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        raise UpdateError("UPDATE_HELPER_UNAVAILABLE", "PowerShell is required for the packaged update helper.")

    command = [
        powershell,
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(helper_path),
        "-StatePath",
        str(state_path),
    ]
    try:
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            command,
            cwd=str(target.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
    except OSError as exc:
        raise UpdateError("UPDATE_HELPER_START_FAILED", f"Could not start the update helper: {exc}") from exc

    return {
        "status": "UPDATE_SCHEDULED",
        "available": True,
        "remote_sha256": result["remote_sha256"],
        "artifact_commit": result["artifact_commit"],
        "state_path": str(state_path),
    }


def update_error_payload(error: UpdateError) -> dict[str, Any]:
    return {
        "status": "FAILED",
        "error_code": error.code,
        "summary": str(error),
        "suggested_next": "retry",
    }
