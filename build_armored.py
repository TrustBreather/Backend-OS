"""
Build Armored Executable (PyArmor + PyInstaller)
Mục đích: Dùng để build bản EXE có bảo mật source code (obfuscate qua PyArmor và compile qua Nuitka). Sử dụng cho môi trường production.
"""
import os
import sys
import subprocess
import shutil
import pathlib

def clean_build_artifacts():
    """Clean previous build artifacts"""
    for d in ['build', 'dist', 'obfuscated']:
        if os.path.exists(d):
            shutil.rmtree(d, ignore_errors=True)

def obfuscate_scripts():
    """Obfuscate scripts using PyArmor"""
    print("=" * 60)
    print("Obfuscating scripts with PyArmor...")
    print("=" * 60)
    
    # Critical files to protect
    target_files = [
        "launcher.py",
        "app.py",
        "auth_verifier.py",
        "anti_debugging.py",
        "setup_files.py",
        "swarm_engine.py",
        "service_wrapper.py"
    ]
    
    # We use 'pyarmor gen' for PyArmor 8+
    # -O obfuscated : Output directory
    # --recursive : Scan directories found in arguments (we list files explicitly though)
    
    cmd = [
        "pyarmor", "gen",
        "-O", "obfuscated",
        "--recursive"
    ] + target_files
    
    # Also include device_plane folder if needed, but trial version limits size.
    # Let's start with core files.
    
    try:
        subprocess.check_call(cmd)
        print("✅ Obfuscation complete!")
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ Obfuscation failed: {e}")
        return False

def build_exe():
    """Build exe using PyInstaller from obfuscated scripts"""
    print()
    print("=" * 60)
    print("Building Encrypted Executable")
    print("=" * 60)
    
    # We need to copy assets/specs to obfuscated dir or point PyInstaller there.
    # Easiest way: Copy everything needed to 'obfuscated' and build there.
    
    src_dir = pathlib.Path(".")
    dist_base = src_dir / "dist"
    obf_dir = src_dir / "obfuscated"
    
    # Copy spec files
    for f in src_dir.glob("*.spec"):
        shutil.copy2(f, obf_dir)
        
    # Copy data files (openapi.yaml, etc.)
    assets = [
        "openapi.yaml", 
        "GPT_INSTRUCTIONS.txt", 
        "logo_app.png", 
        "license.json", # template/test
        ".env" # if exists (dev)
    ]
    
    for asset in assets:
        if (src_dir / asset).exists():
            shutil.copy2(src_dir / asset, obf_dir)
            
    # Copy directories (PyArmor handles .py code, but we need other assets/folders)
    # BE CAREFUL: PyArmor gen might have verified/copied some, but usually it only outputs .py
    
    # We need to copy 'device_plane', 'schemas', 'playbooks' etc.
    # But we want the obfuscated versions of .py files if PyArmor processed them.
    # For simplicity with Trial, specific files were targeted.
    # We copy the Folders, and then PyArmor's output will overwrite the .py files if they are there?
    # Actually, verify 'obfuscated' folder content.
    
    # Better approach for PyInstaller with PyArmor:
    # 1. Run pyarmor gen -O dist/obf ...
    # 2. PyInstaller builds from that folder.
    
    # Let's copy support dirs first (connectors, etc.)
    for d in ['device_plane', 'schemas', 'playbooks', 'utils', 'tools', 'ui_automation']:
        src = src_dir / d
        dst = obf_dir / d
        if src.exists():
            if dst.exists():
                 shutil.rmtree(dst)
            shutil.copytree(src, dst, dirs_exist_ok=True)
            
    # Now that we copied original sources, we run pyarmor AGAIN to overwrite them?
    # Or just rely on previous 'obfuscate_scripts' content?
    # 'obfuscate_scripts' output to 'obfuscated' folder.
    # If we copytree AFTER, we overwrite obfuscated files with original source!
    # So we must Copy Source First -> Then Obfuscate in place (or into target).
    
    pass 
    # Logic fix:
    # 1. Clean 'obfuscated'
    # 2. Copy ALL needed source/assets to 'obfuscated'
    # 3. Run pyarmor gen on the 'obfuscated' folder
    # 4. Run PyInstaller inside 'obfuscated' folder
    
    return True

def workflow():
    obf_dir = pathlib.Path("obfuscated")
    if obf_dir.exists():
        shutil.rmtree(obf_dir)
    obf_dir.mkdir()
    
    print("Step 1: Preparing build workspace...")
    # Copy everything except excluded dirs
    src_dir = pathlib.Path(".")
    
    # Simple whitelist copy of what's needed for build
    items_to_copy = [
        "launcher.py", "app.py", "auth_verifier.py", "anti_debugging.py",
        "setup_files.py", "swarm_engine.py", "service_wrapper.py",
        "file_actions_helpers.py", "canonical_pipeline.py",
        "device_plane", "schemas", "playbooks", "utils", "verbs", "ui_automation",
        "instruction_for_swarm.txt", "instruction_for_worker.txt", "logo_app.png",
        "openapi_dispatch_endpoint_only.yaml", "openapi_worker_only1.yaml",
        "build.spec", "version_info.txt", # Only copying the main spec for now
        "safe_mode_support.py",
        "openai_bridge.py",
        "SETUP_README.md",
        "SWARM_AI_GUIDANCE.md",
        "openclaw.json",
        "extension bus"
    ]
    
    for item in items_to_copy:
        s = src_dir / item
        d = obf_dir / item
        if s.exists():
            if s.is_dir():
                shutil.copytree(s, d)
            else:
                shutil.copy2(s, d)
                
    print("Step 2: Obfuscating code...")
    # Trial License limit: Can't obfuscate big scripts (>32KB usually).
    # app.py is ~380KB, so we skip it.
    # We focus on protecting the Launcher, Auth Verifier, and Anti-Debugging logic.
    
    # We list files explicitly. pyarmor gen will output them to '.' (current dir)
    # and generate the runtime package there.
    targets = [
        "launcher.py", 
        "auth_verifier.py", 
        "anti_debugging.py", 
        "setup_files.py",
        "service_wrapper.py",
        "swarm_engine.py",
        "canonical_pipeline.py",
        "file_actions_helpers.py",
        
        # Device Plane Core
        "device_plane/device_manager.py",
        
        # Connector Runtime
        "device_plane/connector_runtime/executor.py",
        "device_plane/connector_runtime/adapter.py",
        
        # Evidence & Validation
        "device_plane/evidence/validator.py",
        "device_plane/evidence/contract_validator.py",
        
        # Utilities
        "device_plane/utils/connector_manifest.py",
        "device_plane/utils/playbook_executor.py",
        "device_plane/utils/verb_executor.py",
        
        # Safe Mode
        "safe_mode_support.py",
        
        # OpenAI Bridge (Security Layer)
        "openai_bridge.py"
    ]
    
    cmd = ["pyarmor", "gen", "-O", "."] + targets
    try:
        subprocess.check_call(cmd, cwd=str(obf_dir))
    except subprocess.CalledProcessError:
        print("Obfuscation failed in workspace.")
        return False
        
    # Also need to install pyarmor_runtime in the build?
    # PyInstaller needs 'pyarmor_runtime' package.
    # PyArmor 8 generates 'pyarmor_runtime_000000' folder.
    # We must ensuring this is included.
    
    print("Step 2.5: Compiling app.py with Nuitka (Hybrid Protection)...")
    nuitka_cmd = [
        sys.executable, "-m", "nuitka",
        "--module",
        "app.py",
        "--output-dir=."
    ]
    try:
        # Check if nuitka is installed first
        subprocess.check_call([sys.executable, "-m", "nuitka", "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.check_call(nuitka_cmd, cwd=str(obf_dir))
        
        # Find the .pyd file and rename to app.pyd
        pyd_files = list(obf_dir.glob("app.*.pyd"))
        if pyd_files:
            target_pyd = obf_dir / "app.pyd"
            if target_pyd.exists():
                target_pyd.unlink()
            shutil.move(str(pyd_files[0]), str(target_pyd))
            print("✅ app.py compiled to app.pyd")
            # Remove the source file to ensure it's not bundled as source
            (obf_dir / "app.py").unlink()
            
            # Patch build.spec to remove app.py from datas
            spec_file = obf_dir / "build.spec"
            if spec_file.exists():
                spec_content = spec_file.read_text(encoding='utf-8')
                # Comment out ('app.py', '.')
                spec_content = spec_content.replace("('app.py', '.'),", "# ('app.py', '.'), # Removed for Hybrid/Nuitka build")
                spec_file.write_text(spec_content, encoding='utf-8')
                print("✅ build.spec patched for Hybrid/Nuitka build")
        else:
            print("⚠️  Warning: Nuitka failed to produce .pyd file. Falling back to source app.py")
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("⚠️  Warning: Nuitka not found or failed. Falling back to source app.py")

    print("Step 3: Building EXE...")
    # build.spec needs to be patched to include pyarmor runtime?
    # Or simply running PyInstaller in the folder where 'pyarmor_runtime_xxxx' exists is enough
    # if the script imports it?
    # PyArmor 8 injects imports automatically? No.
    # We rely on PyArmor's behavior. 
    # Actually, simpler: Use 'pyarmor gen --pack dist/outfile script.py' ?
    # But we have complex spec file.
    
    # Standard way:
    # 1. Obfuscate
    # 2. Add 'pyarmor_runtime' to hiddenimports or datas in spec?
    #    Actually PyInstaller usually picks it up if it's in the path.
    
    # Verify app.py exists
    if not (obf_dir / "app.py").exists():
        print("❌ ERROR: app.py missing from build workspace!")
        return False
        
    cmd_build = [sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", "build.spec"]
    try:
        subprocess.check_call(cmd_build, cwd=str(obf_dir))
        
        # Move dist content back to root dist
        dist_src = obf_dir / "dist"
        dist_dst = src_dir / "dist_armored"
        if dist_dst.exists():
            shutil.rmtree(dist_dst)
        shutil.copytree(dist_src, dist_dst)
        
        print(f"✅ Armored build complete! Output: {dist_dst}")
        return True
    except subprocess.CalledProcessError as e:
        print(f"Build failed: {e}")
        return False

if __name__ == "__main__":
    workflow()
