"""
Build executable with PyInstaller
Mục đích: Dùng để build bản EXE thông thường (không có PyArmor/Nuitka). Sử dụng cho môi trường dev/test hoặc khi không cần bảo mật source code.
"""
import os
import sys
import subprocess
import shutil
import pathlib
import time

from build_default_settings import write_packaged_settings_default

def check_pyinstaller():
    """Check if PyInstaller is installed"""
    try:
        import PyInstaller
        return True
    except ImportError:
        return False

def install_dependencies():
    """Install build dependencies"""
    print("Installing build dependencies...")
    try:
        subprocess.check_call([
            sys.executable, "-m", "pip", "install", 
            "pyinstaller>=5.13.0",
            "cryptography>=41.0.0"
        ])
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ Failed to install dependencies: {e}")
        return False

def copy_assets_to_dist(script_dir: pathlib.Path, dist_dir: pathlib.Path):
    """Copy batch files, license, extensions, and documents to dist directory"""
    copied = []
    missing = []

    # 1. Batch files
    for runtime_asset in [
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
    ]:
        src = script_dir / runtime_asset
        if src.exists():
            try:
                shutil.copy2(src, dist_dir / runtime_asset)
                copied.append(runtime_asset)
            except Exception as e:
                print(f"⚠️  Warning: Failed to copy {runtime_asset}: {e}")

    # Windows Terminal reads its background image from a user profile, outside
    # the PyInstaller one-file extraction directory. Keep the BackendOS GIF
    # next to the launcher so fresh clients can provision a stable path.
    animation_src = script_dir / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif"
    animation_dst = dist_dir / "assets" / "backendos_terminal_animation" / "07_backendos_terminal_states.gif"
    if animation_src.exists():
        try:
            animation_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(animation_src, animation_dst)
            copied.append("assets/backendos_terminal_animation/07_backendos_terminal_states.gif")
        except Exception as e:
            print(f"⚠️  Warning: Failed to copy BackendOS terminal animation: {e}")

    # Ship safe third-party examples next to the packaged EXE so a fresh
    # client can inspect/upload the plugin manifest without opening the source
    # repository. These files are examples only and never become runtime
    # bridge_settings.json automatically.
    examples_src = script_dir / "examples" / "third_party"
    examples_dst = dist_dir / "examples" / "third_party"
    if examples_src.is_dir():
        try:
            if examples_dst.exists():
                shutil.rmtree(examples_dst)
            examples_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(examples_src, examples_dst)
            copied.append("examples/third_party/")
        except Exception as e:
            print(f"⚠️  Warning: Failed to copy third-party examples: {e}")
    else:
        missing.append("examples/third_party/")

    # Fresh packaged clients inherit the current global bridge policy. The
    # runtime gives a user-owned bridge_settings.json precedence and the helper
    # strips credential fields before writing this fallback snapshot.
    try:
        write_packaged_settings_default(
            script_dir / "bridge_settings.json",
            dist_dir / "bridge_settings.default.json",
        )
        copied.append("bridge_settings.default.json")
    except Exception as e:
        missing.append(f"bridge_settings.default.json ({e})")

    # 3. license.json — REQUIRED at runtime (must live next to the exe)
    license_src = script_dir / "license.json"
    if license_src.exists():
        try:
            shutil.copy2(license_src, dist_dir / "license.json")
            copied.append("license.json")
        except Exception as e:
            print(f"⚠️  Warning: Failed to copy license.json: {e}")
    else:
        missing.append("license.json")
        print("⚠️  Warning: license.json not found in project root — exe will fail license check!")
        print("   Run: python generate_license.py  (or place a valid license.json here)")

    # 4. Public key file (optional — fallback for runtime key loading)
    # pubkey_src = script_dir / "license_public_key.pem"
    # if pubkey_src.exists():
    #     try:
    #         shutil.copy2(pubkey_src, dist_dir / "license_public_key.pem")
    #         copied.append("license_public_key.pem")
    #     except Exception as e:
    #         print(f"⚠️  Warning: Failed to copy license_public_key.pem: {e}")

    # 5. Chrome Extension
    ext_src = script_dir / "extension bus"
    if ext_src.exists() and ext_src.is_dir():
        ext_dst = dist_dir / "extension bus"
        try:
            if ext_dst.exists():
                shutil.rmtree(ext_dst)
            shutil.copytree(ext_src, ext_dst)
            copied.append("extension bus/")
        except Exception as e:
            print(f"⚠️  Warning: Failed to copy extension bus: {e}")

    if copied:
        print(f"✅ Copied assets: {', '.join(copied)}")
    if missing:
        print(f"❌ Missing required assets: {', '.join(missing)}")
    print()

def build_exe():
    """Build executable using PyInstaller"""
    print("=" * 60)
    print("Building GPT Agent Executable")
    print("=" * 60)
    print()
    
    # Check PyInstaller
    if not check_pyinstaller():
        print("PyInstaller not found. Installing...")
        if not install_dependencies():
            print("❌ Failed to install PyInstaller")
            return False
    
    # Get paths
    script_dir = pathlib.Path(__file__).parent
    spec_file = script_dir / "build.spec"
    hdid_spec_file = script_dir / "build_get_hdid.spec"
    auto_update_spec_file = script_dir / "build_update_tunnel_config.spec"
    install_service_spec_file = script_dir / "build_install_service.spec"
    uninstall_service_spec_file = script_dir / "build_uninstall_service.spec"
    dist_dir = script_dir / "dist"
    
    # Build main executable
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--clean",
        "--noconfirm",
        str(spec_file)
    ]
    
    print(f"Building gpt_agent.exe...")
    print(f"Running: {' '.join(cmd)}")
    print()
    
    try:
        subprocess.check_call(cmd, cwd=str(script_dir))
        print("✅ gpt_agent.exe built successfully!")
        print()
    except subprocess.CalledProcessError as e:
        print()
        print("=" * 60)
        print("❌ Build failed")
        print("=" * 60)
        print(f"Error: {e}")
        return False
    
    # Build get_hdid.exe
    if hdid_spec_file.exists():
        cmd_hdid = [
            sys.executable, "-m", "PyInstaller",
            "--clean",
            "--noconfirm",
            str(hdid_spec_file)
        ]
        
        print(f"Building get_hdid.exe...")
        print(f"Running: {' '.join(cmd_hdid)}")
        print()
        
        try:
            subprocess.check_call(cmd_hdid, cwd=str(script_dir))
            print("✅ get_hdid.exe built successfully!")
            print()
        except subprocess.CalledProcessError as e:
            print(f"⚠️  Warning: Failed to build get_hdid.exe: {e}")
            print("   (You can still use get_hdid.py as Python script)")
            print()
    
    # Build update_tunnel_config.exe (P0 - Critical)
    if auto_update_spec_file.exists():
        cmd_auto_update = [
            sys.executable, "-m", "PyInstaller",
            "--clean",
            "--noconfirm",
            str(auto_update_spec_file)
        ]
        
        print(f"Building update_tunnel_config.exe...")
        print(f"Running: {' '.join(cmd_auto_update)}")
        print()
        
        try:
            subprocess.check_call(cmd_auto_update, cwd=str(script_dir))
            print("✅ update_tunnel_config.exe built successfully!")
            print()
        except subprocess.CalledProcessError as e:
            print(f"⚠️  Warning: Failed to build update_tunnel_config.exe: {e}")
            print("   (Batch files will fallback to Python script if available)")
            print()
    
    # Build install_service.exe (P1 - Important)
    if install_service_spec_file.exists():
        cmd_install = [
            sys.executable, "-m", "PyInstaller",
            "--clean",
            "--noconfirm",
            str(install_service_spec_file)
        ]
        
        print(f"Building install_service.exe...")
        print(f"Running: {' '.join(cmd_install)}")
        print()
        
        try:
            subprocess.check_call(cmd_install, cwd=str(script_dir))
            print("✅ install_service.exe built successfully!")
            print()
        except subprocess.CalledProcessError as e:
            print(f"⚠️  Warning: Failed to build install_service.exe: {e}")
            print("   (You can still use install_service.py as Python script)")
            print()
    
    # Build uninstall_service.exe (P1 - Important)
    if uninstall_service_spec_file.exists():
        cmd_uninstall = [
            sys.executable, "-m", "PyInstaller",
            "--clean",
            "--noconfirm",
            str(uninstall_service_spec_file)
        ]
        
        print(f"Building uninstall_service.exe...")
        print(f"Running: {' '.join(cmd_uninstall)}")
        print()
        
        try:
            subprocess.check_call(cmd_uninstall, cwd=str(script_dir))
            print("✅ uninstall_service.exe built successfully!")
            print()
        except subprocess.CalledProcessError as e:
            print(f"⚠️  Warning: Failed to build uninstall_service.exe: {e}")
            print("   (You can still use uninstall_service.py as Python script)")
            print()
    
    # Copy assets to dist
    if dist_dir.exists():
        print("Copying assets to dist...")
        copy_assets_to_dist(script_dir, dist_dir)
    
    print("=" * 60)
    print("✅ Build completed successfully!")
    print("=" * 60)
    print()
    print(f"Executable locations:")
    print(f"  - {dist_dir / 'gpt_agent.exe'}")
    if hdid_spec_file.exists():
        print(f"  - {dist_dir / 'get_hdid.exe'}")
    if auto_update_spec_file.exists():
        print(f"  - {dist_dir / 'update_tunnel_config.exe'}")
    if install_service_spec_file.exists():
        print(f"  - {dist_dir / 'install_service.exe'}")
    if uninstall_service_spec_file.exists():
        print(f"  - {dist_dir / 'uninstall_service.exe'}")
    print()
    print("Batch files (for user convenience):")
    if dist_dir.exists():
        if (dist_dir / "start_tunnel.bat").exists():
            print(f"  - {dist_dir / 'start_tunnel.bat'}")
        if (dist_dir / "start_all.bat").exists():
            print(f"  - {dist_dir / 'start_all.bat'}")
    print()
    return True

def main():
    """Main build function"""
    start_time = time.time()
    if build_exe():
        elapsed = time.time() - start_time
        print(f"Total build time: {elapsed:.2f} seconds")
        print("Next steps:")
        print(r"1. Test the executable: dist\gpt_agent.exe")
        print("2. Distribute the entire 'dist' folder to users")
        print("3. Users need to provide license.json file for authentication")
        return True
    else:
        elapsed = time.time() - start_time
        print(f"Total time before failure: {elapsed:.2f} seconds")
        print("Build failed. Please check the errors above.")
        return False

if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)

