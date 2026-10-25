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
import shutil
import subprocess
import sys
from datetime import datetime, timezone

from utils.extension_bundle_contract import (
    find_missing_extension_references,
    find_tree_differences,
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
    "backend_update_manager.py",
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
    "bridge_core/tool_call_resolution.py",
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
    "README_MCP.md",
]

ROOT_DATA_DIRS = [
    "examples/third_party",
]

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


def write_artifact_manifest(dist_dir: pathlib.Path, src_dir: pathlib.Path) -> bool:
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

        manifest = {
            "format": "backendos-artifact-manifest-v1",
            "source_commit": _source_commit(src_dir),
            "source_worktree_dirty": _source_worktree_dirty(src_dir),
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


def finalize(src_dir: pathlib.Path, ws_dir: pathlib.Path) -> bool:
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

    if not write_artifact_manifest(dist_dst, src_dir):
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

    create_workspace(src_dir, ws_dir)
    app_was_compiled = compile_with_nuitka(ws_dir, allow_no_nuitka=args.allow_no_nuitka)
    if not app_was_compiled and not args.allow_no_nuitka:
        return 1
    if not obfuscate_with_pyarmor(ws_dir, app_was_compiled=app_was_compiled):
        return 1
    if not patch_workspace_spec(ws_dir):
        return 1
    if not build_with_pyinstaller(ws_dir):
        return 1
    if not finalize(src_dir, ws_dir):
        return 1

    print_header("Production build complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
