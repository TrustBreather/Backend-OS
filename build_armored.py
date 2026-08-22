"""
Production build pipeline: Nuitka + PyArmor + PyInstaller.

Default behavior is fail-closed if Nuitka is not installed, because this script is
intended for the production artifact where app.py is compiled to app.pyd.
Use --allow-no-nuitka only for a PyArmor-only fallback build.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import subprocess
import sys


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
    "service_wrapper.py",
    "canonical_pipeline.py",
    "file_actions_helpers.py",
    "safe_mode_support.py",
    "core/config.py",
]

NUITKA_TARGETS = [
    "app.py",
    "swarm_engine.py",
    "openai_bridge.py",
]

ROOT_ASSETS = [
    "start_ngrok.bat",
    "start_all.bat",
    "DEEPSEEK_HEADLESS_GUIDE.md",
    "README_MCP.md",
]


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
        target_path = ws_dir / target
        if not target_path.exists():
            print(f"WARNING: {target} missing from build workspace. Skipping.")
            continue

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

        base_name = target.split(".")[0]
        pyd_files = sorted(ws_dir.glob(f"{base_name}*.pyd"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not pyd_files:
            print(f"ERROR: Nuitka completed but no {base_name}*.pyd was produced.")
            return False

        target_pyd = ws_dir / f"{base_name}.pyd"
        if target_pyd.exists():
            target_pyd.unlink()
        shutil.move(str(pyd_files[0]), str(target_pyd))
        target_path.unlink()
        print(f"Nuitka module ready: {target_pyd}")
        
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

    valid_targets: list[str] = []
    for target in targets:
        if (ws_dir / target).exists():
            valid_targets.append(target)
        else:
            print(f"WARNING: PyArmor target missing, skipped: {target}")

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


def build_node_proxy(src_dir: pathlib.Path, ws_dir: pathlib.Path) -> bool:
    print_header("Step 5.5: Building DeepSeek Headless proxy with pkg")
    deepseek_src = src_dir / "DeepSeek-Headless"
    if not deepseek_src.exists():
        print("WARNING: DeepSeek-Headless source not found. Skipping.")
        return True
    
    npx_cmd = "npx.cmd" if sys.platform == "win32" else "npx"
    try:
        # Instead of pkg, use javascript-obfuscator to protect source
        run([npx_cmd, "-y", "javascript-obfuscator", "src", "--output", "obfuscated_src"], cwd=deepseek_src)
        
        # Bundle DeepSeek Headless proxy into a zip file in workspace (for PyInstaller embedding)
        import zipfile
        zip_path = ws_dir / "DeepSeek-Headless.zip"
        if zip_path.exists():
            zip_path.unlink()
        
        print(f"Zipping DeepSeek-Headless into {zip_path.name}...")
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
            # Helper function to add a directory to the zip file
            def zip_dir(path: pathlib.Path, arcname: str):
                if not path.exists(): return
                if path.is_file():
                    zf.write(path, arcname)
                    return
                for root, dirs, files in os.walk(path):
                    root_path = pathlib.Path(root)
                    for file in files:
                        file_path = root_path / file
                        rel_path = file_path.relative_to(path)
                        zf.write(file_path, f"{arcname}/{rel_path}")

            # Essential files and dirs
            for item in ["package.json", "00_login.bat", "01_start.bat", "02_stop.bat", "node_modules", "scripts"]:
                zip_dir(deepseek_src / item, item)
            
            # Obfuscated source as 'src'
            zip_dir(deepseek_src / "obfuscated_src", "src")
            
            # Configs
            if (deepseek_src / ".env.example").exists():
                zf.write(deepseek_src / ".env.example", ".env.example")
                zf.write(deepseek_src / ".env.example", ".env")
            if (deepseek_src / "config.json").exists():
                zf.write(deepseek_src / "config.json", "config.json")
                
        return True
    except subprocess.CalledProcessError as exc:
        print(f"ERROR: Node.js obfuscation failed: {exc}")
        return False


def finalize(src_dir: pathlib.Path, ws_dir: pathlib.Path) -> bool:
    print_header("Step 6: Finalizing dist_armored")
    dist_src = ws_dir / "dist"
    dist_dst = src_dir / "dist_armored"
    if not dist_src.exists():
        print("ERROR: workspace dist directory missing.")
        return False

    if dist_dst.exists():
        shutil.rmtree(dist_dst, ignore_errors=True)
    shutil.copytree(dist_src, dist_dst, dirs_exist_ok=True)

    for name in ROOT_ASSETS:
        asset = src_dir / name
        if asset.exists():
            shutil.copy2(asset, dist_dst / name)

    ext_src = pathlib.Path(
        r"C:\Users\NCO\OneDrive\Desktop\tools\BackendOS_Contract_Parts\Chrome_Extension-Branch-for-obf\dist"
    )
    if ext_src.exists():
        ext_dst = dist_dst / "extension bus"
        if ext_dst.exists():
            shutil.rmtree(ext_dst, ignore_errors=True)
        shutil.copytree(ext_src, ext_dst, dirs_exist_ok=True)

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
    ws_dir = src_dir / "dist_armored_src"

    create_workspace(src_dir, ws_dir)
    app_was_compiled = compile_with_nuitka(ws_dir, allow_no_nuitka=args.allow_no_nuitka)
    if not app_was_compiled and not args.allow_no_nuitka:
        return 1
    if not obfuscate_with_pyarmor(ws_dir, app_was_compiled=app_was_compiled):
        return 1
    if not patch_workspace_spec(ws_dir):
        return 1
    if not build_node_proxy(src_dir, ws_dir):
        return 1
    if not build_with_pyinstaller(ws_dir):
        return 1
    if not finalize(src_dir, ws_dir):
        return 1

    print_header("Production build complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
