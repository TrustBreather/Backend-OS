"""
Production build pipeline: Nuitka + PyInstaller.

Default behavior is fail-closed if Nuitka is not installed, because this script is
intended for the production artifact where the decision/lifecycle modules are
compiled to native extension modules. There is no PyArmor fallback: a
production build without Nuitka is rejected.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from utils.extension_bundle_contract import (
    find_missing_extension_references,
    find_tree_differences,
)
from utils.electron_bundle_contract import (
    ELECTRON_EXECUTABLE,
    ELECTRON_EXECUTABLE_PACKAGE,
    electron_source_root,
    validate_electron_source,
)
from utils.mcp_scanner_bundle_contract import (
    SCANNER_RUNTIME_NODE,
    SCANNER_EXECUTABLE,
    SCANNER_EXECUTABLE_PACKAGE,
    node_runtime_path,
    scanner_source_root,
    validate_scanner_source,
)
from utils.sidecar_payload import (
    build_executable_sidecar_payload_archive,
    write_payload_module,
)
from utils.managed_sidecar_bundle import write_executable_bundle_manifest
from build_default_settings import write_packaged_settings_default


EXCLUDED_WORKSPACE_ITEMS = {
    ".git",
    ".agents",
    ".codegraph",
    ".gpt-agent",
    ".venv",
    "venv",
    "node_modules",
    ".pytest_cache",
    "logs",
    "scratch",
    "build",
    "dist",
    "dist_armored",
    "dist_armored_src",
    "obfuscated",
    "__pycache__",
}

NUITKA_TARGETS = [
    # BackendOS entry/auth/lifecycle modules are compiled with Nuitka as native
    # extension modules; PyArmor is not part of the production lane.
    "launcher.py",
    "auth_verifier.py",
    "anti_debugging.py",
    "setup_files.py",
    "backend_os_supervisor.py",
    "backend_update_manager.py",
    "release_manifest.py",
    "windows_service/service_wrapper.py",
    "canonical_pipeline.py",
    "utils/file_actions_helpers.py",
    "windows_service/safe_mode_support.py",
    "core/config.py",
    "app.py",
    "swarm_engine.py",
    "openai_bridge.py",
    "core/security.py",
    # Stable proprietary parser/grammar and recovery boundaries.
    "bridge_core/aecon.py",
    "bridge_core/parsers.py",
    "bridge_core/native_protocol.py",
    "bridge_core/native_grammar_profiles.py",
    "bridge_core/tool_calls/codec.py",
    "bridge_core/tool_calls/resolution.py",
    "bridge_core/prompt_formatter.py",
    "bridge_core/pipeline/draft_recovery.py",
    "bridge_core/pipeline/deepseek_foreign_tool_recovery.py",
    # Authentication/OAuth implementation is protected for integrity; secrets
    # themselves must remain outside the artifact.
    "bridge_core/auth.py",
    "mcp_oauth.py",
]

ROOT_ASSETS = [
    "start_backend.bat",
    "start_tunnel.bat",
    "tunnel_status.bat",
    "start_all.bat",
    "stop_all.bat",
    "backend_instance_guard.py",
    "update_tunnel_config.py",
    "update_tailscale_env.py",
    "backend_update_helper.ps1",
    "update_backend.ps1",
    "update_backend.bat",
    "provision_backendos_terminal.ps1",
    "setup_backendos.bat",
    "backend_os_supervisor.py",
    "start_external_electron.bat",
    "README_MCP.md",
]

ROOT_DATA_DIRS = [
    "examples/third_party",
]

DEFAULT_PUBLIC_REMOTE_URL = "https://github.com/TrustBreather/Backend-OS.git"

# Runtime config is generated after license verification from safe templates.
# Never carry a developer's .env or credential-bearing client config into the
# release artifact.
PRESERVED_RUNTIME_FILES = ()


def print_header(title: str) -> None:
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def run(cmd: list[str], cwd: pathlib.Path | None = None) -> None:
    print(f"Running: {' '.join(cmd)}")
    subprocess.check_call(cmd, cwd=str(cwd) if cwd else None)


def check_tool(cmd: list[str]) -> bool:
    try:
        subprocess.check_call(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def _git_output(repository_dir: pathlib.Path, *args: str) -> str:
    """Run a read-only git query and return normalized stdout."""

    return subprocess.check_output(
        ["git", "-C", str(repository_dir), *args],
        text=True,
        stderr=subprocess.PIPE,
    ).strip()


def _remote_head(remote_url: str) -> str:
    result = subprocess.check_output(
        ["git", "ls-remote", remote_url, "refs/heads/main"],
        text=True,
        stderr=subprocess.PIPE,
    ).strip()
    fields = result.split()
    if len(fields) < 1 or not re.fullmatch(r"[0-9a-fA-F]{40}", fields[0]):
        raise RuntimeError(
            f"Public remote did not return a valid main commit: {remote_url}"
        )
    return fields[0].lower()


def _python_literal(value) -> str:
    if value is None:
        return "None"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return repr(value)


def create_workspace(src_dir: pathlib.Path, ws_dir: pathlib.Path) -> None:
    print_header("Step 1: Creating isolated build workspace")
    if ws_dir.exists():
        print(f"Cleaning existing workspace: {ws_dir}")
        shutil.rmtree(ws_dir, ignore_errors=True)

    def ignore_patterns(_path: str, names: list[str]) -> set[str]:
        return set(names).intersection(EXCLUDED_WORKSPACE_ITEMS)

    shutil.copytree(src_dir, ws_dir, ignore=ignore_patterns, dirs_exist_ok=True)
    print(f"Workspace ready: {ws_dir}")


def compile_with_nuitka(ws_dir: pathlib.Path, allow_no_nuitka: bool) -> bool:
    print_header("Step 2: Compiling core modules with Nuitka")
    if not check_tool([sys.executable, "-m", "nuitka", "--version"]):
        if allow_no_nuitka:
            print("WARNING: Nuitka is not installed. Continuing with source fallback.")
            return False
        print("ERROR: Nuitka is not installed.")
        print("Install it first, then rerun: python -m pip install nuitka")
        return False

    for target in NUITKA_TARGETS:
        workspace_target_path = ws_dir / target
        if not workspace_target_path.exists():
            print(f"ERROR: required Nuitka target missing from build workspace: {target}")
            return False

        print(f"Compiling {target}...")
        run(
            [
                sys.executable,
                "-m",
                "nuitka",
                "--module",
                target,
                "--output-dir=.",
                "--remove-output",
                "--assume-yes-for-downloads",
            ],
            cwd=ws_dir,
        )

        # Nuitka emits a module target's artifact using the file stem at the
        # workspace root (e.g. `security.cp312-win_amd64.pyd` for
        # `core/security.py`). Move it back under the package directory so
        # PyInstaller can resolve the compiled module as `core.security`.
        relative_target_path = pathlib.Path(target)
        module_stem = relative_target_path.stem
        pyd_files = sorted(
            ws_dir.glob(f"{module_stem}*.pyd"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not pyd_files:
            print(f"ERROR: Nuitka completed but no {module_stem}*.pyd was produced.")
            return False

        target_pyd = ws_dir / relative_target_path.with_suffix(".pyd")
        target_pyd.parent.mkdir(parents=True, exist_ok=True)
        if target_pyd.exists():
            target_pyd.unlink()
        shutil.move(str(pyd_files[0]), str(target_pyd))
        workspace_target_path.unlink()
        print(f"Nuitka module ready: {target_pyd}")

    missing_outputs = [
        str(ws_dir / pathlib.Path(target).with_suffix(".pyd"))
        for target in NUITKA_TARGETS
        if not (ws_dir / pathlib.Path(target).with_suffix(".pyd")).exists()
    ]
    if missing_outputs:
        print(f"ERROR: production build missing compiled native outputs: {missing_outputs}")
        return False
        
    return True


def build_with_pyinstaller(ws_dir: pathlib.Path) -> bool:
    print_header("Step 3: Building one-file exe with PyInstaller")
    try:
        run([sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", "build.spec"], cwd=ws_dir)
        return True
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: PyInstaller failed: {exc}")
        return False


def _source_commit(src_dir: pathlib.Path) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(src_dir), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _source_worktree_dirty(src_dir: pathlib.Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(src_dir), "status", "--porcelain", "--untracked-files=all"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return bool(result.stdout.strip())
    except (OSError, subprocess.CalledProcessError):
        return True


def _source_only_identity(src_dir: pathlib.Path) -> dict:
    return {
        "format": "backendos-release-identity-v1",
        "release_number": None,
        "public_base_revision": None,
        "public_base_commit": "unknown",
        "public_remote_url": None,
        "source_commit": _source_commit(src_dir),
        "source_worktree_dirty": _source_worktree_dirty(src_dir),
    }


def resolve_release_identity(
    src_dir: pathlib.Path,
    public_deploy_repo: pathlib.Path | None = None,
    public_remote_url: str = DEFAULT_PUBLIC_REMOTE_URL,
) -> dict:
    """Resolve the next public release number without mutating either repository.

    The deploy clone must be clean and exactly at the public main HEAD. This
    prevents a stale local revision count from being injected into the artifact.
    The resulting release number is the candidate N+1; the commit created by a
    later deploy commit is intentionally not guessed here.
    """

    identity = _source_only_identity(src_dir)
    if public_deploy_repo is None:
        return identity

    public_deploy_repo = public_deploy_repo.resolve()
    if not (public_deploy_repo / ".git").exists():
        raise RuntimeError(f"Public deploy repository is missing: {public_deploy_repo}")

    status = _git_output(public_deploy_repo, "status", "--porcelain", "--untracked-files=all")
    if status:
        raise RuntimeError(
            "Public deploy repository must be clean before calculating N+1: "
            f"{public_deploy_repo}"
        )

    branch = _git_output(public_deploy_repo, "rev-parse", "--abbrev-ref", "HEAD")
    if branch != "main":
        raise RuntimeError(
            f"Public deploy repository must be on main, not {branch!r}: {public_deploy_repo}"
        )

    if _git_output(public_deploy_repo, "rev-parse", "--is-shallow-repository").lower() == "true":
        raise RuntimeError("Public deploy repository must have complete history to calculate revision count.")

    origin_url = _git_output(public_deploy_repo, "config", "--get", "remote.origin.url")
    normalized_origin = origin_url.lower().replace("git@github.com:", "https://github.com/").removesuffix(".git")
    normalized_expected = public_remote_url.lower().removesuffix(".git")
    if normalized_origin != normalized_expected:
        raise RuntimeError(
            f"Public deploy origin mismatch: expected {public_remote_url}, got {origin_url}"
        )

    remote_head = _remote_head(public_remote_url)
    local_head = _git_output(public_deploy_repo, "rev-parse", "HEAD").lower()
    if local_head != remote_head:
        raise RuntimeError(
            "Public deploy clone is stale or ahead of the public remote: "
            f"local={local_head}, remote={remote_head}"
        )

    public_revision = int(_git_output(public_deploy_repo, "rev-list", "--count", "HEAD"))
    identity.update(
        {
            "release_number": public_revision + 1,
            "public_base_revision": public_revision,
            "public_base_commit": remote_head,
            "public_remote_url": public_remote_url,
        }
    )
    return identity


def write_build_identity_module(workspace_dir: pathlib.Path, identity: dict) -> None:
    release_number = identity.get("release_number")
    display_version = f"Release {release_number}" if release_number is not None else "v4.5"
    module = "\n".join(
        [
            '"""Generated by build_armored.py for this isolated artifact build."""',
            "",
            f"DISPLAY_VERSION = {_python_literal(display_version)}",
            f"RELEASE_NUMBER = {_python_literal(release_number)}",
            f"PUBLIC_BASE_REVISION = {_python_literal(identity.get('public_base_revision'))}",
            f"PUBLIC_BASE_COMMIT = {_python_literal(identity.get('public_base_commit'))}",
            f"SOURCE_COMMIT = {_python_literal(identity.get('source_commit'))}",
            f"SOURCE_WORKTREE_DIRTY = {_python_literal(identity.get('source_worktree_dirty'))}",
            "",
        ]
    )
    (workspace_dir / "build_identity.py").write_text(module, encoding="utf-8")


def load_release_proof_public_key(path: pathlib.Path) -> str:
    """Load one explicit Ed25519 public key for the isolated production build."""
    try:
        pem = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Could not read release proof public key: {path}") from exc
    try:
        key = serialization.load_pem_public_key(pem.encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Release proof public key must be PEM encoded") from exc
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise ValueError("Release proof public key must be Ed25519")
    return key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")


def write_release_trust_module(
    workspace_dir: pathlib.Path,
    public_key_pem: str,
    require_proof: bool = False,
) -> None:
    """Inject only the public release key into the isolated artifact workspace.

    REQUIRE_PROOF defaults to False so clients can update from both legacy v1
    and signed v2 manifests without failing with HTTP 503 if an unsigned manifest
    is published. If a signed v2 manifest is present, its Ed25519 signature is
    still cryptographically verified against PROOF_PUBLIC_KEYS.
    """
    module = "\n".join(
        [
            '"""Generated release-manifest trust policy for this artifact build."""',
            "",
            f"PROOF_PUBLIC_KEYS = ({_python_literal(public_key_pem)},)",
            f"REQUIRE_PROOF = {require_proof!r}",
            "",
        ]
    )
    (workspace_dir / "release_trust.py").write_text(module, encoding="utf-8")


def write_release_identity_file(dist_dir: pathlib.Path, identity: dict) -> None:
    (dist_dir / "release_identity.json").write_text(
        json.dumps(identity, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def write_artifact_manifest(
    dist_dir: pathlib.Path,
    src_dir: pathlib.Path,
    release_identity: dict | None = None,
) -> bool:
    """Write an inventory for post-build inspection and signing."""

    try:
        def sha256_file(path: pathlib.Path) -> str:
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest()

        files = {}
        for path in sorted(dist_dir.rglob("*")):
            if not path.is_file() or path.name == "build_manifest.json":
                continue
            relative = path.relative_to(dist_dir).as_posix()
            files[relative] = {
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }

        release_identity = release_identity or _source_only_identity(src_dir)
        manifest = {
            "format": "backendos-artifact-manifest-v1",
            "source_commit": _source_commit(src_dir),
            "source_worktree_dirty": _source_worktree_dirty(src_dir),
            "release_identity": release_identity,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "files_excluding_manifest": files,
        }
        (dist_dir / "build_manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"Artifact manifest: {dist_dir / 'build_manifest.json'} ({len(files)} files)")
        return True
    except (OSError, ValueError) as exc:
        print(f"ERROR: Could not write artifact manifest: {exc}")
        return False


def _validate_extension_bundle(extension_root: pathlib.Path, label: str) -> bool:
    """Fail closed when the packaged Extension has dangling local references."""

    missing = find_missing_extension_references(extension_root)
    if missing:
        print(f"ERROR: {label} is incomplete:")
        for item in missing:
            print(f"  - {item}")
        return False
    print(f"Verified complete Chrome Extension bundle: {extension_root}")
    return True


DEFAULT_JS_OBFUSCATOR_ROOT = pathlib.Path(
    r"C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension-Branch-for-obf"
)


def _copy_for_mutation(source: pathlib.Path, destination: pathlib.Path) -> None:
    """Copy a staging input; never hardlink files that obfuscation will mutate."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _obfuscator_config(workspace_dir: pathlib.Path, *, string_array: bool = True) -> pathlib.Path:
    config_path = workspace_dir / (
        ".js-obfuscator-config.json"
        if string_array
        else ".js-obfuscator-config-vendor.json"
    )
    config_path.write_text(
        json.dumps(
            {
                "compact": True,
                "controlFlowFlattening": False,
                "deadCodeInjection": False,
                "debugProtection": False,
                "disableConsoleOutput": False,
                "identifierNamesGenerator": "hexadecimal",
                "renameGlobals": False,
                "selfDefending": False,
                "sourceMap": False,
                "stringArray": string_array,
                "stringArrayEncoding": ["base64"],
                "stringArrayThreshold": 0.75,
                "target": "node",
                "transformObjectKeys": False,
                "unicodeEscapeSequence": False,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return config_path


def _obfuscate_javascript_tree(root: pathlib.Path, config_path: pathlib.Path, node_path: pathlib.Path) -> None:
    obfuscator_root = pathlib.Path(
        os.environ.get("BACKENDOS_JS_OBFUSCATOR_ROOT", str(DEFAULT_JS_OBFUSCATOR_ROOT))
    ).resolve()
    cli = obfuscator_root / "node_modules" / "javascript-obfuscator" / "bin" / "javascript-obfuscator"
    if not cli.is_file():
        raise RuntimeError(f"javascript-obfuscator CLI is missing: {cli}")
    if not root.is_dir():
        return

    # One CLI process per file is prohibitively slow for the vendored runtime.
    # The CLI supports directory input/output and preserves relative paths;
    # replace only the JS files admitted by this contract after the whole tree
    # succeeds, so a partial obfuscation cannot become the build input.
    temporary_root = root.parent / f".{root.name}.obfuscated-{uuid.uuid4().hex}"
    result = subprocess.run(
        [
            str(node_path),
            str(cli),
            str(root),
            "--output",
            str(temporary_root),
            "--config",
            str(config_path),
            "--exclude",
            "node_modules/**",
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode != 0 or not temporary_root.is_dir():
        shutil.rmtree(temporary_root, ignore_errors=True)
        detail = (result.stdout or "").strip()[-1600:]
        raise RuntimeError(f"JavaScript obfuscation failed for {root}: {detail}")

    try:
        source_files = tuple(
            source_file
            for source_file in sorted(root.rglob("*"))
            if source_file.is_file()
            and source_file.suffix.lower() in {".js", ".cjs", ".mjs"}
            and "node_modules" not in source_file.parts
        )
        missing = [
            source_file.relative_to(root).as_posix()
            for source_file in source_files
            if not (temporary_root / source_file.relative_to(root)).is_file()
        ]
        if missing:
            raise RuntimeError(
                f"JavaScript obfuscation produced an incomplete tree for {root}: "
                + ", ".join(missing[:20])
            )
        for source_file in source_files:
            generated = temporary_root / source_file.relative_to(root)
            os.chmod(source_file, source_file.stat().st_mode | 0o200)
            os.replace(generated, source_file)
    finally:
        shutil.rmtree(temporary_root, ignore_errors=True)


def _prepare_obfuscated_sidecar_sources(workspace_dir: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """Stage only runtime files, obfuscating JS before payload generation."""

    staging_root = workspace_dir / ".sidecar-staging"
    if staging_root.exists():
        shutil.rmtree(staging_root, ignore_errors=True)
    electron_source = electron_source_root()
    scanner_source = scanner_source_root()
    node_source = node_runtime_path()
    electron_stage = staging_root / "external_electron"
    scanner_stage = staging_root / "MCP-Scanner"
    for source_file in validate_electron_source(electron_source):
        _copy_for_mutation(source_file, electron_stage / source_file.relative_to(electron_source))
    # Keep lockfiles in the build staging tree for dependency provenance and
    # validation, but the runtime iterator deliberately excludes them from the
    # client payload.
    _copy_for_mutation(
        electron_source / "package-lock.json",
        electron_stage / "package-lock.json",
    )
    for source_file in validate_scanner_source(scanner_source, node_source):
        relative = (
            SCANNER_RUNTIME_NODE
            if source_file.resolve() == node_source.resolve()
            else source_file.relative_to(scanner_source)
        )
        _copy_for_mutation(source_file, scanner_stage / relative)
    _copy_for_mutation(
        scanner_source / "package-lock.json",
        scanner_stage / "package-lock.json",
    )

    config_path = _obfuscator_config(workspace_dir)
    _obfuscate_javascript_tree(electron_stage / "src", config_path, node_source)
    _obfuscate_javascript_tree(scanner_stage / "dist", config_path, node_source)
    validate_electron_source(electron_stage)
    validate_scanner_source(scanner_stage, scanner_stage / SCANNER_RUNTIME_NODE)
    return electron_stage, scanner_stage, scanner_stage / SCANNER_RUNTIME_NODE


def _npx_command() -> list[str]:
    configured = str(os.environ.get("BACKENDOS_NPX", "")).strip()
    if configured and pathlib.Path(configured).is_file():
        return [configured]
    discovered = shutil.which("npx.cmd" if os.name == "nt" else "npx") or shutil.which("npx")
    if discovered:
        return [discovered]
    node = node_runtime_path()
    if (node.parent / "npx.cmd").is_file():
        return [str(node.parent / "npx.cmd")]
    npm_cli = node.parent / "node_modules" / "npm" / "bin" / "npx-cli.js"
    if npm_cli.is_file():
        return [str(node), str(npm_cli)]
    raise RuntimeError("npx is required to build executable sidecars")


def _copy_tree(source: pathlib.Path, destination: pathlib.Path) -> None:
    if not source.is_dir():
        raise RuntimeError(f"Required sidecar build directory is missing: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, dirs_exist_ok=True)


def _build_electron_executable_sidecar(
    workspace_dir: pathlib.Path,
    electron_source: pathlib.Path,
    output_root: pathlib.Path,
) -> pathlib.Path:
    """Build Electron as an executable plus ASAR/unpacked runtime resources."""

    image_root = output_root / "external_electron"
    app_root = workspace_dir / ".sidecar-executable-build" / "electron-app"
    if app_root.exists():
        shutil.rmtree(app_root, ignore_errors=True)
    app_root.mkdir(parents=True, exist_ok=True)
    image_root.mkdir(parents=True, exist_ok=True)

    # The host code and ordinary assets are packed into ASAR. The optional
    # codex-chatgpt-web compatibility runtime is deliberately not part of the
    # armored release bundle; the source checkout remains available for its
    # development/fixture lane.
    shutil.copy2(electron_source / "package.json", app_root / "package.json")
    # The shell CSS/HTML and main process resolve branded artwork from the
    # sibling ``asset`` directory. It must be inside app.asar alongside src;
    # copying only the JS/runtime trees makes source runs look correct while
    # packaged windows silently fall back to missing-image URLs.
    for relative in ("src", "asset", "runtime_assets", "node_modules/kimetra"):
        _copy_tree(electron_source / relative, app_root / relative)

    electron_dist = electron_source / "node_modules" / "electron" / "dist"
    electron_binary = electron_dist / "electron.exe"
    if not electron_binary.is_file():
        raise RuntimeError(f"Electron runtime executable is missing: {electron_binary}")
    for item in electron_dist.iterdir():
        if item.name == "resources":
            continue
        if item.name == "electron.exe":
            shutil.copy2(item, image_root / ELECTRON_EXECUTABLE)
        elif item.is_dir():
            _copy_tree(item, image_root / item.name)
        else:
            shutil.copy2(item, image_root / item.name)

    asar_path = image_root / "resources" / "app.asar"
    asar_path.parent.mkdir(parents=True, exist_ok=True)
    npx = _npx_command()
    run(
        [*npx, "--yes", "@electron/asar@3.2.18", "pack", str(app_root), str(asar_path)],
        cwd=workspace_dir,
    )
    if not asar_path.is_file():
        raise RuntimeError(f"Electron ASAR build produced no archive: {asar_path}")

    write_executable_bundle_manifest(
        image_root,
        package=ELECTRON_EXECUTABLE_PACKAGE,
        executable=ELECTRON_EXECUTABLE,
        metadata={
            "image_layout": "electron-asar-only-v1",
            "app_archive": "resources/app.asar",
            "vendor_runtime_bundled": False,
        },
    )
    return image_root


def _build_scanner_executable_sidecar(
    workspace_dir: pathlib.Path,
    scanner_source: pathlib.Path,
    node_runtime: pathlib.Path,
    output_root: pathlib.Path,
) -> pathlib.Path:
    """Build MCP Scanner's own code into a Node SEA executable.

    Native/large dependency resources remain beside the SEA under ``resources``;
    the Scanner ``dist`` tree itself is bundled into the executable and is not
    shipped as readable files.
    """

    image_root = output_root / "MCP-Scanner"
    build_root = workspace_dir / ".sidecar-executable-build" / "scanner"
    if build_root.exists():
        shutil.rmtree(build_root, ignore_errors=True)
    image_root.mkdir(parents=True, exist_ok=True)

    resources_root = image_root / "resources"
    dependencies_root = resources_root / "node_modules"
    for candidate in sorted((scanner_source / "node_modules").rglob("*")):
        if not candidate.is_file():
            continue
        relative = candidate.relative_to(scanner_source / "node_modules")
        target = dependencies_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(candidate, target)

    entry_source = build_root / "sea-entry.cjs"
    entry_source.parent.mkdir(parents=True, exist_ok=True)
    cli_path = (scanner_source / "dist" / "cli" / "index.js").resolve()
    entry_source.write_text(
        "\n".join(
            [
                'const path = require("node:path");',
                'const Module = require("node:module");',
                'const sidecarRoot = path.dirname(process.execPath);',
                'const dependencyRoot = path.join(sidecarRoot, "resources", "node_modules");',
                'process.env.NODE_PATH = [dependencyRoot, process.env.NODE_PATH].filter(Boolean).join(path.delimiter);',
                'Module._initPaths();',
                'process.chdir(sidecarRoot);',
                f'require({json.dumps(str(cli_path))});',
                "",
            ]
        ),
        encoding="utf-8",
    )

    bundled_script = build_root / "scanner-main.cjs"
    npx = _npx_command()
    run(
        [
            *npx,
            "--yes",
            "esbuild@0.25.11",
            str(entry_source),
            "--bundle",
            "--platform=node",
            "--format=cjs",
            f"--outfile={bundled_script}",
            "--external:onnxruntime-node",
            "--external:onnxruntime-web",
            "--external:sharp",
        ],
        cwd=workspace_dir,
    )
    if not bundled_script.is_file():
        raise RuntimeError(f"MCP Scanner esbuild produced no bundle: {bundled_script}")

    sea_blob = build_root / "sea-prep.blob"
    sea_config = build_root / "sea-config.json"
    sea_config.write_text(
        json.dumps(
            {
                "main": str(bundled_script),
                "output": str(sea_blob),
                "disableExperimentalSEAWarning": True,
                "useSnapshot": False,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    run([str(node_runtime), "--experimental-sea-config", str(sea_config)], cwd=workspace_dir)
    if not sea_blob.is_file():
        raise RuntimeError(f"Node SEA preparation produced no blob: {sea_blob}")

    scanner_executable = image_root / SCANNER_EXECUTABLE
    shutil.copy2(node_runtime, scanner_executable)
    run(
        [
            *npx,
            "--yes",
            "postject@1.0.0-alpha.6",
            str(scanner_executable),
            "NODE_SEA_BLOB",
            str(sea_blob),
            "--sentinel-fuse",
            "NODE_SEA_FUSE_fce680ab2cc467b6e072b8b5df1996b2",
        ],
        cwd=workspace_dir,
    )
    if not scanner_executable.is_file():
        raise RuntimeError(f"Node SEA injection produced no executable: {scanner_executable}")

    write_executable_bundle_manifest(
        image_root,
        package=SCANNER_EXECUTABLE_PACKAGE,
        executable=SCANNER_EXECUTABLE,
        metadata={
            "image_layout": "node-sea-resources-v1",
            "dependency_root": "resources/node_modules",
            "entrypoint": "embedded:dist/cli/index.js",
        },
    )
    return image_root


def _build_executable_sidecars(
    workspace_dir: pathlib.Path,
    electron_source: pathlib.Path,
    scanner_source: pathlib.Path,
    node_runtime: pathlib.Path,
) -> tuple[pathlib.Path, pathlib.Path]:
    """Build both executable sidecar images and return their roots."""

    output_root = workspace_dir / ".sidecar-executable-build" / "output"
    if output_root.exists():
        shutil.rmtree(output_root, ignore_errors=True)
    output_root.mkdir(parents=True, exist_ok=True)
    electron_bundle = _build_electron_executable_sidecar(
        workspace_dir,
        electron_source,
        output_root,
    )
    scanner_bundle = _build_scanner_executable_sidecar(
        workspace_dir,
        scanner_source,
        node_runtime,
        output_root,
    )
    print(
        "Built executable sidecars: "
        f"{electron_bundle / ELECTRON_EXECUTABLE}, "
        f"{scanner_bundle / SCANNER_EXECUTABLE}"
    )
    return electron_bundle, scanner_bundle


def _write_managed_sidecar_payload(workspace_dir: pathlib.Path) -> bool:
    """Generate a lazy PYZ module containing executable sidecar images."""

    archive_path = workspace_dir / ".managed_sidecar_payload.zip"
    module_path = workspace_dir / "managed_sidecar_payload.py"
    try:
        electron_source, scanner_source, node_runtime = _prepare_obfuscated_sidecar_sources(workspace_dir)
        electron_bundle, scanner_bundle = _build_executable_sidecars(
            workspace_dir,
            electron_source,
            scanner_source,
            node_runtime,
        )
        metadata = build_executable_sidecar_payload_archive(
            electron_bundle,
            scanner_bundle,
            archive_path,
        )
        write_payload_module(archive_path, module_path)
        archive_path.unlink(missing_ok=True)
        print(
            "Generated lazy sidecar payload module: "
            f"{module_path} ({metadata['bytes']} payload bytes)"
        )
        return True
    except (OSError, RuntimeError, ValueError) as exc:
        archive_path.unlink(missing_ok=True)
        print(f"ERROR: Could not generate managed sidecar payload: {exc}")
        return False


def finalize(
    src_dir: pathlib.Path,
    ws_dir: pathlib.Path,
    release_identity: dict | None = None,
) -> bool:
    print_header("Step 6: Finalizing dist_armored")
    dist_src = ws_dir / "dist"
    dist_dst = src_dir / "dist_armored"
    if not dist_src.exists():
        print("ERROR: workspace dist directory missing.")
        return False

    # Release builds intentionally do not carry user-owned runtime config or
    # API tokens from a previous output directory. setup_files.py creates the
    # runtime files from bundled safe templates after license verification.
    preserved_runtime = {}
    if dist_dst.exists():
        for name in PRESERVED_RUNTIME_FILES:
            runtime_file = dist_dst / name
            if runtime_file.is_file():
                preserved_runtime[name] = runtime_file.read_bytes()

    if dist_dst.exists():
        shutil.rmtree(dist_dst, ignore_errors=True)
    shutil.copytree(dist_src, dist_dst, dirs_exist_ok=True)

    for name, content in preserved_runtime.items():
        (dist_dst / name).write_bytes(content)
    if preserved_runtime:
        print(f"Preserved runtime config files: {', '.join(sorted(preserved_runtime))}")

    for name in ROOT_ASSETS:
        asset = src_dir / name
        if asset.exists():
            shutil.copy2(asset, dist_dst / name)

    try:
        write_packaged_settings_default(
            src_dir / "bridge_settings.json",
            dist_dst / "bridge_settings.default.json",
        )
        print("Wrote sanitized bridge_settings.default.json for fresh clients.")
    except (OSError, ValueError, TypeError) as exc:
        print(f"ERROR: Could not write bridge settings default snapshot: {exc}")
        return False

    for relative_dir in ROOT_DATA_DIRS:
        source_dir = src_dir / relative_dir
        if not source_dir.is_dir():
            print(f"ERROR: required fresh-client example directory is missing: {source_dir}")
            return False
        destination_dir = dist_dst / relative_dir
        if destination_dir.exists():
            shutil.rmtree(destination_dir, ignore_errors=True)
        destination_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source_dir, destination_dir)
        print(f"Copied third-party examples to {destination_dir}")

    animation_src = src_dir / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif"
    animation_dst = dist_dst / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif"
    if animation_src.exists():
        animation_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(animation_src, animation_dst)
        print(f"Copied BackendOS terminal animation to {animation_dst}")

    ext_src = pathlib.Path(
        r"C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension-Branch-for-obf\dist"
    )
    if not ext_src.exists() or not any(ext_src.iterdir()):
        print(f"ERROR: obfuscated Chrome Extension dist is missing: {ext_src}")
        return False
    asset_tree_differences = find_tree_differences(
        ext_src.parent / "assets", ext_src / "assets"
    )
    if asset_tree_differences:
        print("ERROR: obfuscated Chrome Extension asset tree is incomplete:")
        for item in asset_tree_differences:
            print(f"  - {item}")
        return False
    if not _validate_extension_bundle(ext_src, "obfuscated Chrome Extension dist"):
        return False
    ext_dst = dist_dst / "extension bus"
    if ext_dst.exists():
        shutil.rmtree(ext_dst, ignore_errors=True)
    shutil.copytree(ext_src, ext_dst, dirs_exist_ok=True)
    final_asset_tree_differences = find_tree_differences(
        ext_src / "assets", ext_dst / "assets"
    )
    if final_asset_tree_differences:
        print("ERROR: final fresh-client asset tree differs from the obfuscated source:")
        for item in final_asset_tree_differences:
            print(f"  - {item}")
        return False
    if not _validate_extension_bundle(ext_dst, "final fresh-client Extension bundle"):
        return False

    release_identity = release_identity or _source_only_identity(src_dir)
    write_release_identity_file(dist_dst, release_identity)

    if not write_artifact_manifest(dist_dst, src_dir, release_identity):
        return False

    print(f"Production output: {dist_dst}")
    exe = dist_dst / "gpt_agent.exe"
    if exe.exists():
        print(f"EXE: {exe} ({exe.stat().st_size} bytes)")
    return True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build production armored executable.")
    parser.add_argument(
        "--allow-no-nuitka",
        action="store_true",
        help="Allow a non-production source fallback if Nuitka is not installed.",
    )
    parser.add_argument(
        "--public-deploy-repo",
        type=pathlib.Path,
        help="Clean local clone of the public Backend-OS deployment repository.",
    )
    parser.add_argument(
        "--public-remote-url",
        default=DEFAULT_PUBLIC_REMOTE_URL,
        help="Public repository URL used to verify the current main commit.",
    )
    parser.add_argument(
        "--proof-public-key",
        type=pathlib.Path,
        help="Optional Ed25519 public key path; defaults to license_public_key.pem.",
    )
    parser.add_argument(
        "--require-proof",
        action="store_true",
        default=False,
        help="Enforce strict Ed25519 proof requirement on updates (default: False; allows v1 fallback).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    src_dir = pathlib.Path(__file__).parent.resolve()
    
    # Load .env file automatically
    env_file = src_dir / ".env"
    if env_file.exists():
        with open(env_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ[k.strip()] = v.strip().strip('"').strip("'")

    ws_dir = src_dir / "dist_armored_src"

    public_deploy_repo = args.public_deploy_repo
    if public_deploy_repo is None:
        enable_val = os.environ.get("BACKENDOS_ENABLE_PUBLIC_DEPLOY", os.environ.get("BACKENDOS_PUBLIC_DEPLOY", "")).strip().lower()
        env_repo = os.environ.get("BACKENDOS_PUBLIC_DEPLOY_REPO", "").strip()

        # If repo is explicitly toggled off
        if env_repo in ("0", "false", "no", "off"):
            enable_val = "0"
            env_repo = ""
        elif env_repo in ("1", "true", "yes", "on"):
            enable_val = "1"
            env_repo = r"C:\Users\NCO\OneDrive\Desktop\Backend-OS_deploy\Backend-OS"

        # Explicitly disabled by toggle flag 0
        if enable_val in ("0", "false", "no", "off"):
            public_deploy_repo = None
        elif enable_val in ("1", "true", "yes", "on") or env_repo:
            target_repo = env_repo or r"C:\Users\NCO\OneDrive\Desktop\Backend-OS_deploy\Backend-OS"
            public_deploy_repo = pathlib.Path(target_repo)

    public_remote_url = args.public_remote_url
    if public_remote_url == DEFAULT_PUBLIC_REMOTE_URL:
        env_url = os.environ.get("BACKENDOS_PUBLIC_REMOTE_URL", "").strip()
        if env_url:
            public_remote_url = env_url

    try:
        release_identity = resolve_release_identity(
            src_dir,
            public_deploy_repo=public_deploy_repo,
            public_remote_url=public_remote_url,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"ERROR: Could not resolve release identity: {exc}")
        return 1

    proof_public_key_path = args.proof_public_key or (src_dir / "license_public_key.pem")
    try:
        release_proof_public_key = load_release_proof_public_key(proof_public_key_path)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 1

    release_number = release_identity.get("release_number")
    if release_number is None:
        print("Build identity: source/dev fallback (v4.5)")
    else:
        print(
            "Build identity: candidate Release "
            f"{release_number} from public base "
            f"{release_identity['public_base_revision']} @ "
            f"{release_identity['public_base_commit']}"
        )

    require_proof = args.require_proof
    if not require_proof:
        env_require_proof = os.environ.get("BACKENDOS_REQUIRE_PROOF", "").strip().lower()
        if env_require_proof in ("1", "true", "yes", "on"):
            require_proof = True

    create_workspace(src_dir, ws_dir)
    write_build_identity_module(ws_dir, release_identity)
    write_release_trust_module(ws_dir, release_proof_public_key, require_proof=require_proof)
    if not _write_managed_sidecar_payload(ws_dir):
        return 1
    app_was_compiled = compile_with_nuitka(ws_dir, allow_no_nuitka=args.allow_no_nuitka)
    if not app_was_compiled and not args.allow_no_nuitka:
        return 1
    if not build_with_pyinstaller(ws_dir):
        return 1
    if not finalize(src_dir, ws_dir, release_identity):
        return 1

    print_header("Production build complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
