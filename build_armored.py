"""
Production build pipeline: Nuitka + PyArmor + PyInstaller.

Default behavior is fail-closed if Nuitka is not installed, because this script is
intended for the production artifact where app.py is compiled to app.pyd.
Use --allow-no-nuitka only for a PyArmor-only fallback build.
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
from datetime import datetime, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from utils.extension_bundle_contract import (
    find_missing_extension_references,
    find_tree_differences,
)
from utils.electron_bundle_contract import (
    electron_source_root,
    iter_runtime_files as iter_electron_runtime_files,
    validate_electron_source,
    write_bundle_manifest as write_electron_bundle_manifest,
)
from utils.mcp_scanner_bundle_contract import (
    SCANNER_RUNTIME_NODE,
    iter_runtime_files as iter_scanner_runtime_files,
    node_runtime_path,
    scanner_source_root,
    validate_scanner_source,
    write_bundle_manifest as write_scanner_bundle_manifest,
)


EXCLUDED_WORKSPACE_ITEMS = {
    ".git",
    ".venv",
    "venv",
    "build",
    "dist",
    "dist_armored",
    "dist_armored_src",
    "obfuscated",
    "__pycache__",
}

PYARMOR_TARGETS = [
    "launcher.py",
    "auth_verifier.py",
    "anti_debugging.py",
    "setup_files.py",
    "backend_os_supervisor.py",
    "backend_update_manager.py",
    "release_manifest.py",
    "release_trust.py",
    "windows_service/service_wrapper.py",
    "canonical_pipeline.py",
    "utils/file_actions_helpers.py",
    "windows_service/safe_mode_support.py",
    "core/config.py",
]

NUITKA_TARGETS = [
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


def obfuscate_with_pyarmor(ws_dir: pathlib.Path, app_was_compiled: bool) -> bool:
    print_header("Step 3: Obfuscating Python runtime with PyArmor")
    if not check_tool(["pyarmor", "--version"]):
        print("ERROR: pyarmor is not installed or not on PATH.")
        return False

    targets = list(PYARMOR_TARGETS)
    if not app_was_compiled:
        for nt in NUITKA_TARGETS:
            if nt not in targets:
                targets.append(nt)

    missing_targets = [target for target in targets if not (ws_dir / target).exists()]
    if missing_targets:
        print("ERROR: required PyArmor targets missing from build workspace:")
        for target in missing_targets:
            print(f"  - {target}")
        return False

    valid_targets: list[str] = list(targets)

    if not valid_targets:
        print("ERROR: no PyArmor targets found.")
        return False

    run(["pyarmor", "gen", "-O", "."] + valid_targets, cwd=ws_dir)

    generated_config = ws_dir / "config.py"
    package_config = ws_dir / "core" / "config.py"
    if generated_config.exists() and package_config.exists():
        shutil.move(str(generated_config), str(package_config))
        print("Moved obfuscated config.py into core/config.py")

    runtime_dirs = list(ws_dir.glob("pyarmor_runtime_*"))
    if not runtime_dirs:
        print("ERROR: PyArmor runtime directory was not generated.")
        return False

    print(f"PyArmor runtime: {runtime_dirs[0].name}")
    return True


def patch_workspace_spec(ws_dir: pathlib.Path) -> bool:
    print_header("Step 4: Patching workspace build.spec")
    spec_path = ws_dir / "build.spec"
    if not spec_path.exists():
        print("ERROR: build.spec not found in workspace.")
        return False

    runtime_dirs = list(ws_dir.glob("pyarmor_runtime_*"))
    if not runtime_dirs:
        print("ERROR: pyarmor_runtime_* not found in workspace.")
        return False
    runtime_name = runtime_dirs[0].name

    spec = spec_path.read_text(encoding="utf-8")
    if runtime_name not in spec:
        spec = spec.replace(
            "hidden_imports = [",
            f"hidden_imports = [\n    '{runtime_name}',",
            1,
        )
    spec_path.write_text(spec, encoding="utf-8")
    print(f"Patched hidden imports with {runtime_name}")
    return True


def build_with_pyinstaller(ws_dir: pathlib.Path) -> bool:
    print_header("Step 5: Building one-file exe with PyInstaller")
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


def write_release_trust_module(workspace_dir: pathlib.Path, public_key_pem: str) -> None:
    """Inject only the public release key into the isolated artifact workspace."""
    module = "\n".join(
        [
            '"""Generated release-manifest trust policy for this artifact build."""',
            "",
            f"PROOF_PUBLIC_KEYS = ({_python_literal(public_key_pem)},)",
            "REQUIRE_PROOF = True",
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


def _copy_external_release_folder(
    source_root: pathlib.Path,
    destination_root: pathlib.Path,
    files: list[pathlib.Path] | tuple[pathlib.Path, ...],
    *,
    special_file: pathlib.Path | None = None,
) -> None:
    """Copy a validated sidecar allowlist beside the EXE, preserving paths."""

    if destination_root.exists():
        shutil.rmtree(destination_root, ignore_errors=True)
    destination_root.mkdir(parents=True, exist_ok=True)
    special = special_file.resolve() if special_file is not None else None
    for source_file in files:
        source_file = source_file.resolve()
        relative = (
            SCANNER_RUNTIME_NODE
            if special is not None and source_file == special
            else source_file.relative_to(source_root)
        )
        destination_file = destination_root / relative
        destination_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, destination_file)


def _copy_release_sidecars(dist_dir: pathlib.Path) -> bool:
    """Publish Electron and MCP Scanner as cached managed folders."""

    try:
        electron_source = electron_source_root()
        electron_files = tuple(validate_electron_source(electron_source))
        electron_destination = dist_dir / "external_electron"
        _copy_external_release_folder(electron_source, electron_destination, electron_files)
        write_electron_bundle_manifest(
            electron_source,
            electron_destination / "bundle_manifest.json",
        )

        scanner_source = scanner_source_root()
        node_runtime = node_runtime_path()
        scanner_files = tuple(validate_scanner_source(scanner_source, node_runtime))
        scanner_destination = dist_dir / "MCP-Scanner"
        _copy_external_release_folder(
            scanner_source,
            scanner_destination,
            scanner_files,
            special_file=node_runtime,
        )
        write_scanner_bundle_manifest(
            scanner_source,
            node_runtime,
            scanner_destination / "bundle_manifest.json",
        )
        print(f"Copied managed Electron folder to {electron_destination}")
        print(f"Copied managed MCP Scanner folder to {scanner_destination}")
        return True
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"ERROR: Could not copy managed release sidecars: {exc}")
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

    if not _copy_release_sidecars(dist_dst):
        return False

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
        help="Allow PyArmor-only fallback if Nuitka is not installed.",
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

    try:
        release_identity = resolve_release_identity(
            src_dir,
            public_deploy_repo=args.public_deploy_repo,
            public_remote_url=args.public_remote_url,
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

    create_workspace(src_dir, ws_dir)
    write_build_identity_module(ws_dir, release_identity)
    write_release_trust_module(ws_dir, release_proof_public_key)
    app_was_compiled = compile_with_nuitka(ws_dir, allow_no_nuitka=args.allow_no_nuitka)
    if not app_was_compiled and not args.allow_no_nuitka:
        return 1
    if not obfuscate_with_pyarmor(ws_dir, app_was_compiled=app_was_compiled):
        return 1
    if not patch_workspace_spec(ws_dir):
        return 1
    if not build_with_pyinstaller(ws_dir):
        return 1
    if not finalize(src_dir, ws_dir, release_identity):
        return 1

    print_header("Production build complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
