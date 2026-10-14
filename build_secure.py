import os
import sys
import shutil
import pathlib
import subprocess
import glob

def print_header(title):
    print("\n" + "=" * 60)
    print(f" {title}")
    print("=" * 60)

def create_isolated_workspace(src_dir: pathlib.Path, ws_dir: pathlib.Path):
    print_header("Step 1: Creating Isolated Workspace")
    
    if ws_dir.exists():
        print(f"Cleaning existing workspace {ws_dir}...")
        shutil.rmtree(ws_dir, ignore_errors=True)
        
    def ignore_patterns(path, names):
        ignored = {'.git', '.venv', 'venv', 'build', 'dist', 'dist_armored', 'dist_armored_src', '__pycache__', 'obfuscated'}
        return set(names).intersection(ignored)
        
    print(f"Copying source tree to {ws_dir}...")
    shutil.copytree(src_dir, ws_dir, ignore=ignore_patterns)
    print("✅ Workspace created successfully.")

def obfuscate_core_files(ws_dir: pathlib.Path):
    print_header("Step 2: Obfuscating Core Business Logic")
    
    core_files = [
        "launcher.py",
        "app.py",
        "auth_verifier.py",
        "anti_debugging.py",
        "setup_files.py",
        "swarm_engine.py",
        "service_wrapper.py",
        "canonical_pipeline.py",
        "utils/file_actions_helpers.py",
        "safe_mode_support.py",
        "openai_bridge.py",
        "core/config.py",
        "core/security.py",
    ]
    
    # Verify files exist in workspace
    valid_targets = []
    for f in core_files:
        if (ws_dir / f).exists():
            valid_targets.append(f)
        else:
            print(f"⚠️ Warning: Target {f} not found in workspace!")
            
    if not valid_targets:
        print("❌ No files to obfuscate!")
        return False
        
    print(f"Targets: {', '.join(valid_targets)}")
    
    cmd = ["pyarmor", "gen", "-O", "."] + valid_targets
    
    try:
        subprocess.check_call(cmd, cwd=str(ws_dir))
        generated_config = ws_dir / "config.py"
        package_config = ws_dir / "core" / "config.py"
        if generated_config.exists() and package_config.exists():
            shutil.move(str(generated_config), str(package_config))
            print("Moved obfuscated config.py into core/config.py")
        print("✅ Obfuscation complete!")
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ PyArmor failed: {e}")
        return False
        
def patch_build_spec(ws_dir: pathlib.Path):
    print_header("Step 3: Patching build.spec")
    
    spec_path = ws_dir / "build.spec"
    if not spec_path.exists():
        print("❌ build.spec not found in workspace!")
        return False
        
    # Find pyarmor runtime directory
    runtimes = glob.glob(str(ws_dir / "pyarmor_runtime_*"))
    if not runtimes:
        print("❌ No pyarmor_runtime found! Obfuscation might have failed.")
        return False
        
    runtime_name = pathlib.Path(runtimes[0]).name
    print(f"Found PyArmor runtime: {runtime_name}")
    
    spec_content = spec_path.read_text(encoding="utf-8")
    
    # We must append the runtime to hidden_imports
    # Find hidden_imports = [ ... ]
    # Safest way: just add it before the Analysis call
    patch_code = f"\nhidden_imports.append('{runtime_name}')\n"
    
    if "hidden_imports =" in spec_content:
        # Just append our patch code at the end of the file, it modifies the list before Analysis if it's evaluated...
        # Wait, Analysis(..., hiddenimports=hidden_imports + _extra_hiddenimports, ...)
        # It's better to replace `hidden_imports = [` with `hidden_imports = ['{runtime_name}',`
        spec_content = spec_content.replace(
            "hidden_imports = [",
            f"hidden_imports = [\n    '{runtime_name}',"
        )
        spec_path.write_text(spec_content, encoding="utf-8")
        print(f"✅ Patched build.spec to include {runtime_name} in hidden_imports")
        return True
    else:
        print("❌ Could not find 'hidden_imports' in build.spec")
        return False

def build_exe(ws_dir: pathlib.Path):
    print_header("Step 4: Building EXE with PyInstaller")
    
    cmd = [sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", "build.spec"]
    
    try:
        subprocess.check_call(cmd, cwd=str(ws_dir))
        print("✅ PyInstaller build complete!")
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ PyInstaller failed: {e}")
        return False

def finalize_build(src_dir: pathlib.Path, ws_dir: pathlib.Path):
    print_header("Step 5: Finalizing Build")
    
    dist_armored = src_dir / "dist_armored"
    if dist_armored.exists():
        shutil.rmtree(dist_armored)
    dist_armored.mkdir()
    
    # Copy from workspace dist to dist_armored
    ws_dist = ws_dir / "dist"
    if ws_dist.exists():
        for item in ws_dist.iterdir():
            if item.is_file():
                shutil.copy2(item, dist_armored)
            else:
                shutil.copytree(item, dist_armored / item.name)
        
        print(f"✅ Successfully copied final build artifacts to {dist_armored}")
        return True
    else:
        print("❌ Workspace dist directory not found!")
        return False

def main():
    src_dir = pathlib.Path(__file__).parent.absolute()
    ws_dir = src_dir / "dist_armored_src"
    
    create_isolated_workspace(src_dir, ws_dir)
    
    if not obfuscate_core_files(ws_dir):
        sys.exit(1)
        
    if not patch_build_spec(ws_dir):
        sys.exit(1)
        
    if not build_exe(ws_dir):
        sys.exit(1)
        
    if not finalize_build(src_dir, ws_dir):
        sys.exit(1)
        
    print_header("🎉 SECURE BUILD SUCCESSFUL 🎉")
    print(f"Check the 'dist_armored' directory for your obfuscated EXE.")

if __name__ == "__main__":
    main()
