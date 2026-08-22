"""
Main launcher with license verification
"""
import os
import sys
import pathlib
import time
import re

# Fix encoding for Windows
if sys.platform == 'win32':
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', line_buffering=True, write_through=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace', line_buffering=True, write_through=True)

def print_startup_logo():
    """Print beautiful ASCII art logo (BANO) with gradient colors on startup"""
    ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

    def _strip_ansi(s: str) -> str:
        return ANSI_RE.sub("", s)

    def _vlen(s: str) -> int:
        return len(_strip_ansi(s))

    def _ljust_vis(s: str, width: int) -> str:
        pad = width - _vlen(s)
        return s + (" " * pad if pad > 0 else "")

    def _center_vis(s: str, width: int) -> str:
        vis = _vlen(s)
        if vis >= width:
            return s
        left = (width - vis) // 2
        right = width - vis - left
        return (" " * left) + s + (" " * right)

    def _safe_print(s: str) -> None:
        """
        Print while tolerating Windows console encodings (e.g., cp1252) that can't encode box-drawing chars.
        """
        try:
            print(s)
        except UnicodeEncodeError:
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            print(s.encode(enc, errors="replace").decode(enc, errors="replace"))

    # Skip banner in CI mode or if NO_BANNER env var is set
    if os.environ.get("CI", "").lower() in ("true", "1") or os.environ.get("NO_BANNER", "").lower() in ("true", "1"):
        return

    # Check if stdout supports colors (not redirected)
    has_color = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
    if os.environ.get("NO_COLOR") is not None:
        has_color = False

    # ANSI color codes
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"

    # Gradient colors (256-color palette)
    COLORS = [
        "\033[38;5;27m",  # Dark blue
        "\033[38;5;33m",  # Medium blue
        "\033[38;5;39m",  # Light blue
        "\033[38;5;45m",  # Cyan
        "\033[38;5;51m",  # Bright cyan
        "\033[38;5;87m",  # Light cyan
    ]

    GREEN = "\033[38;5;82m"

    # Text
    TOOL_NAME = "Backend OS"
    BRAND = "by See2"
    VERSION = os.environ.get("APP_VERSION", "4.0.0")
    SLOGAN = "Fast. Stable. Backend."

    # Box settings (same style as app.py)
    BOX_WIDTH = 85  # content width between borders
    PADDING = "  "  # 2 spaces prefix (matches app.py)
    BORDER_COLOR = "\033[38;5;105m"  # iOS Soft Indigo (Glass/Premium feel)

    def make_box_line(content=""):
        """Create a box line with exact width matching (ANSI-safe)"""
        # trim by visible length if needed (rare here)
        content = content or ""
        # pad by visible length (ignores ANSI)
        content = _ljust_vis(content, BOX_WIDTH)
        # hard cut if still overflow in raw (very rare)
        if _vlen(content) > BOX_WIDTH:
            content = _strip_ansi(content)[:BOX_WIDTH]
        return f"{PADDING}{BOLD}{BORDER_COLOR}║{RESET}{content}{BOLD}{BORDER_COLOR}║{RESET}"

    def make_border_line(char="═", is_top=True):
        """Create top/bottom border line with exact width"""
        border = char * BOX_WIDTH
        if is_top:
            return f"{PADDING}{BOLD}{BORDER_COLOR}╔{border}╗{RESET}"
        return f"{PADDING}{BOLD}{BORDER_COLOR}╚{border}╝{RESET}"

    # BANO (logo) lines with hi-res transparent image
    bano_lines = [
        f"                                ",
        f"                                ",
        f"           \033[38;5;59m▄\033[0m\033[38;5;144m▄\033[0m\033[38;5;59m\033[48;5;223m▀\033[0m\033[38;5;101m\033[48;5;223m▀\033[0m\033[38;5;144m\033[48;5;101m▀\033[0m\033[38;5;102m▀\033[0m\033[38;5;59m▀\033[0m              ",
        f"         \033[38;5;59m▄\033[0m\033[38;5;95m\033[48;5;222m▀\033[0m\033[38;5;186m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;229m▀\033[0m\033[38;5;229m\033[48;5;144m▀\033[0m\033[38;5;95m\033[48;5;59m▀\033[0m\033[38;5;144m▄\033[0m\033[38;5;59m\033[48;5;180m▀\033[0m\033[38;5;102m\033[48;5;138m▀\033[0m\033[38;5;59m\033[48;5;144m▀\033[0m\033[38;5;144m▄\033[0m\033[38;5;59m▄\033[0m   \033[38;5;95m▄\033[0m       {COLORS[0]}  ██████╗  █████╗ ███╗   ██╗ ██████╗       ",
        f"        \033[38;5;59m▄\033[0m\033[38;5;144m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;229m▀\033[0m\033[38;5;144m\033[48;5;180m▀\033[0m\033[38;5;180m\033[48;5;95m▀\033[0m\033[38;5;144m\033[48;5;144m▀\033[0m\033[38;5;138m\033[48;5;144m▀\033[0m\033[38;5;58m\033[48;5;181m▀\033[0m\033[38;5;138m\033[48;5;180m▀\033[0m\033[38;5;187m\033[48;5;138m▀\033[0m\033[38;5;101m\033[48;5;138m▀\033[0m\033[38;5;59m▄\033[0m          {COLORS[1]}  ██╔══██╗██╔══██╗████╗  ██║██╔═══██╗      ",
        f"        \033[38;5;101m\033[48;5;95m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;222m▀\033[0m\033[38;5;223m\033[48;5;229m▀\033[0m\033[38;5;173m\033[48;5;222m▀\033[0m\033[38;5;137m\033[48;5;180m▀\033[0m\033[38;5;180m\033[48;5;222m▀\033[0m\033[38;5;180m\033[48;5;222m▀\033[0m\033[38;5;137m\033[48;5;137m▀\033[0m\033[38;5;95m\033[48;5;138m▀\033[0m\033[38;5;144m\033[48;5;138m▀\033[0m\033[38;5;187m\033[48;5;101m▀\033[0m\033[38;5;102m\033[48;5;144m▀\033[0m\033[38;5;138m▄\033[0m        {COLORS[2]}  ██████╔╝███████║██╔██╗ ██║██║   ██║      ",
        f"        \033[38;5;59m▀\033[0m\033[38;5;222m\033[48;5;143m▀\033[0m\033[38;5;215m\033[48;5;221m▀\033[0m\033[38;5;222m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;222m▀\033[0m\033[38;5;229m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;180m\033[48;5;222m▀\033[0m\033[38;5;137m\033[48;5;222m▀\033[0m\033[38;5;94m\033[48;5;179m▀\033[0m\033[38;5;137m\033[48;5;138m▀\033[0m\033[38;5;180m\033[48;5;101m▀\033[0m\033[38;5;144m\033[48;5;95m▀\033[0m\033[38;5;59m\033[48;5;59m▀\033[0m\033[38;5;59m▄\033[0m      {COLORS[3]}  ██╔══██╗██╔══██║██║╚██╗██║██║   ██║      ",
        f"      \033[38;5;59m\033[48;5;59m▀\033[0m\033[38;5;59m\033[48;5;59m▀\033[0m \033[38;5;59m▀\033[0m\033[38;5;180m\033[48;5;59m▀\033[0m\033[38;5;215m\033[48;5;180m▀\033[0m\033[38;5;215m\033[48;5;221m▀\033[0m\033[38;5;221m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;215m▀\033[0m\033[38;5;222m\033[48;5;221m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;222m▀\033[0m\033[38;5;179m\033[48;5;222m▀\033[0m\033[38;5;179m\033[48;5;215m▀\033[0m\033[38;5;179m\033[48;5;222m▀\033[0m\033[38;5;186m\033[48;5;222m▀\033[0m\033[38;5;222m\033[48;5;143m▀\033[0m\033[38;5;138m▀\033[0m      {COLORS[4]}  ██████╔╝██║  ██║██║ ╚████║╚██████╔╝      ",
        f"           \033[38;5;59m▀\033[0m\033[38;5;137m▀\033[0m\033[38;5;180m\033[48;5;59m▀\033[0m\033[38;5;215m\033[48;5;137m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;179m▀\033[0m\033[38;5;215m\033[48;5;143m▀\033[0m\033[38;5;215m\033[48;5;137m▀\033[0m\033[38;5;179m\033[48;5;95m▀\033[0m\033[38;5;101m▀\033[0m        {COLORS[5]}  ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝ ╚═════╝       ",
        f"             \033[38;5;137m\033[48;5;137m▀\033[0m\033[38;5;95m\033[48;5;101m▀\033[0m\033[38;5;95m\033[48;5;59m▀\033[0m  \033[38;5;59m▄\033[0m\033[38;5;144m▄\033[0m\033[38;5;137m\033[48;5;180m▀\033[0m\033[38;5;137m\033[48;5;95m▀\033[0m\033[38;5;59m▀\033[0m         ",
        f"              \033[38;5;101m▀\033[0m\033[38;5;137m▀\033[0m\033[38;5;137m\033[48;5;59m▀\033[0m\033[38;5;138m\033[48;5;59m▀\033[0m\033[38;5;138m▀\033[0m\033[38;5;101m▀\033[0m\033[38;5;59m▀\033[0m           ",
        f"                                ",
    ]

    # Build lines (no ANSI inside padding stage except the 3 lines below where we handle it safely)
    logo_lines = [
        "",
        make_border_line("═"),
        make_box_line(""),
    ]

    # Add BANO block
    for l in bano_lines:
        logo_lines.append(make_box_line(l))

    logo_lines += [
        make_box_line(""),
    ]

    if has_color:
        title = f"{BOLD}{GREEN}{TOOL_NAME}{RESET} {DIM}{BRAND}{RESET}"
        # Add color to version and slogan so they aren't white
        ver_styled = f"{BOLD}{COLORS[4]}{VERSION}{RESET}"
        slo_styled = f"{BOLD}{COLORS[5]}{SLOGAN}{RESET}"
    else:
        title = f"{TOOL_NAME} {BRAND}"
        ver_styled = VERSION
        slo_styled = SLOGAN

    logo_lines += [
        make_box_line(_center_vis(title, BOX_WIDTH)),
        make_box_line(_center_vis(ver_styled, BOX_WIDTH)),
        make_box_line(_center_vis(slo_styled, BOX_WIDTH)),
        make_box_line(""),
        make_border_line("═", is_top=False),
        "",
    ]

    if has_color:
        _safe_print("")  # Empty line before logo
        for line in logo_lines:
            _safe_print(line)
        _safe_print("")  # Empty line after logo
    else:
        _safe_print("")
        for line in logo_lines:
            _safe_print(line)
        _safe_print("")

def get_setup_dir():
    """Get setup directory"""
    if getattr(sys, 'frozen', False):
        return pathlib.Path(sys.executable).parent
    else:
        return pathlib.Path(__file__).parent

def main():
    """Main entry point with authentication"""
    print("\033[38;5;141m" + "=" * 60 + "\033[0m")
    print("GPT Agent Launcher")
    print("\033[38;5;141m" + "=" * 60 + "\033[0m")
    print()
    
    # Import auth verifier
    try:
        from auth_verifier import check_license
    except ImportError as e:
        print(f"[ERROR] Cannot import auth_verifier: {e}")
        print("Please ensure auth_verifier.py is in the same directory.")
        input("\nPress Enter to exit...")
        sys.exit(1)
    
    # Security checks (anti-debugging, integrity)
    try:
        from anti_debugging import perform_security_checks
        is_secure, security_message = perform_security_checks()
        if not is_secure:
            print()
            print("\033[38;5;141m" + "=" * 60 + "\033[0m")
            print("[ERROR] SECURITY CHECK FAILED")
            print("\033[38;5;141m" + "=" * 60 + "\033[0m")
            print()
            print(f"Error: {security_message}")
            print()
            print("Application cannot run due to security restrictions.")
            print()
            input("Press Enter to exit...")
            sys.exit(1)
    except ImportError:
        # anti_debugging module not available
        if os.environ.get("DEBUG", "False").lower() not in ("true", "1", "t", "y", "yes") and getattr(sys, 'frozen', False):
            print()
            print("\033[38;5;141m" + "=" * 60 + "\033[0m")
            print("[CRITICAL ERROR] SECURITY MODULE MISSING")
            print("\033[38;5;141m" + "=" * 60 + "\033[0m")
            print()
            print("The anti_debugging module could not be loaded.")
            print("Running without security modules in Production is not allowed.")
            print()
            input("Press Enter to exit...")
            sys.exit(1)
        pass
    except Exception as e:
        # Security check failed - be strict
        print()
        print("\033[38;5;141m" + "=" * 60 + "\033[0m")
        print("[ERROR] SECURITY CHECK FAILED")
        print("\033[38;5;141m" + "=" * 60 + "\033[0m")
        print()
        print(f"Error: {e}")
        print()
        print("Application cannot run due to security restrictions.")
        print()
        input("Press Enter to exit...")
        sys.exit(1)
    
    # Start background monitor (fails silently if module missing or error)
    try:
        from anti_debugging import start_security_monitor
        start_security_monitor()
    except Exception:
        pass
    
    # Check license
    print("Verifying license...")
    is_valid, message = check_license()
    
    if not is_valid:
        print()
        print("\033[38;5;141m" + "=" * 60 + "\033[0m")
        print("❌ LICENSE VERIFICATION FAILED")
        print("\033[38;5;141m" + "=" * 60 + "\033[0m")
        print()
        print(f"Error: {message}")
        print()
        license_path = get_setup_dir() / "license.json"
        print(f"Expected license file: {license_path}")
        print()
        print("Please ensure license.json file exists and is valid.")
        print("Contact support if you need a license.")
        print()
        input("Press Enter to exit...")
        sys.exit(1)
    
    print(f"✅ {message}")
    print()
    
    # Setup files if needed (do this first so logo appears cleanly)
    # Use same directory as exe (or script if not frozen)
    if getattr(sys, 'frozen', False):
        setup_dir = pathlib.Path(sys.executable).parent.resolve()
    else:
        setup_dir = pathlib.Path(__file__).parent.resolve()
    
    env_file = setup_dir / ".env"
    
    if not env_file.exists():
        print("Setup files not found. Generating...")
        print()
        try:
            from setup_files import setup_all_files
            if not setup_all_files():
                print("❌ Failed to generate setup files")
                input("\nPress Enter to exit...")
                sys.exit(1)
        except ImportError as e:
            print(f"❌ ERROR: Cannot import setup_files: {e}")
            input("\nPress Enter to exit...")
            sys.exit(1)
        print()
    
    # Extract DeepSeek-Headless if it's bundled and missing
    deepseek_dir = setup_dir / "DeepSeek-Headless"
    if not deepseek_dir.exists():
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            zip_path = pathlib.Path(meipass) / "DeepSeek-Headless.zip"
            if zip_path.exists():
                print("Extracting Headless Proxy... This may take a moment.")
                try:
                    import zipfile
                    with zipfile.ZipFile(zip_path, 'r') as zf:
                        zf.extractall(deepseek_dir)
                    print("✅ Headless Proxy extracted successfully.")
                except Exception as e:
                    print(f"⚠️ Failed to extract Headless Proxy: {e}")
        print()

    # Clear screen and display startup logo after successful authentication and setup

    if sys.platform == 'win32':
        os.system('cls')
    else:
        os.system('clear')
    
    # Flush output to ensure logo displays immediately
    sys.stdout.flush()
    
    # Display startup logo
    print_startup_logo()
    
    # Flush again after logo
    sys.stdout.flush()
    
    # Note: ngrok should be started separately using start_ngrok.bat
    # This avoids conflicts and allows better control
    print("ℹ️  Note: To use ngrok, start it separately:")
    print("   - Double-click: start_ngrok.bat")
    print("   - Or command: ngrok http <PORT>")
    print("   - Then run: python auto_update_ngrok.py")
    print()
    
    # Start server
    print("\033[38;5;141m" + "=" * 60 + "\033[0m")
    print("Starting GPT Agent Server")
    print("\033[38;5;141m" + "=" * 60 + "\033[0m")
    print()
    
    try:
        import uvicorn
        from dotenv import load_dotenv
        import socket
        
        # Load .env file
        load_dotenv()
        
        host = os.getenv("HOST", "127.0.0.1")
        env_port = int(os.getenv("PORT", "3210"))
        
        # --- Auto Port Switching Logic ---
        def find_available_port(start_port, max_attempts=10):
            """Find first available port starting from start_port"""
            for port in range(start_port, start_port + max_attempts):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    try:
                        sock.bind((host, port))
                        return port
                    except OSError:
                        continue
            return None

        port = find_available_port(env_port)
        
        if port is None:
            print(f"❌ ERROR: Could not find available port in range {env_port}-{env_port+9}")
            print("Please check if another instance is running.")
            input("\nPress Enter to exit...")
            sys.exit(1)
            
        if port != env_port:
            print(f"⚠️  Port {env_port} is busy. Switched to available port: {port}")
            print(f"ℹ️  Please update your ngrok config to point to port {port}")
        
        # ---------------------------------
        
        print(f"Starting server on http://{host}:{port}")
        print(f"API docs: http://{host}:{port}/docs")
        print(f"Health check: http://{host}:{port}/health")
        print("\nPress Ctrl+C to stop the server\n")
        
        # Import app to ensure it's available
        # Launch DeepSeek Headless proxy if it exists
        deepseek_proxy_process = None
        deepseek_proxy_path = setup_dir / "DeepSeek-Headless"
        if deepseek_proxy_path.exists():
            print("\033[38;5;141m" + "=" * 60 + "\033[0m")
            print("Starting DeepSeek Headless Proxy")
            print("\033[38;5;141m" + "=" * 60 + "\033[0m")
            print()
            import subprocess
            try:
                proxy_exe = deepseek_proxy_path / "deepseek-proxy.exe"
                if proxy_exe.exists():
                    cmd = [str(proxy_exe)]
                else:
                    node_exe = deepseek_proxy_path / "node" / "node.exe"
                    if not node_exe.exists():
                        node_exe = "node"
                    cmd = [str(node_exe), "src/index.js"]
                
                proxy_env = os.environ.copy()
                proxy_env["PORT"] = "3215"
                deepseek_proxy_process = subprocess.Popen(
                    cmd,
                    cwd=str(deepseek_proxy_path),
                    env=proxy_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == 'win32' else 0
                )
                print("✅ Headless Proxy running in background on port 3215.\n")
            except Exception as e:
                print(f"⚠️ Failed to start Headless Proxy: {e}")

        try:
            uvicorn.run(
                "app:app",
                host=host,
                port=port,
                reload=False,  # Disabled for exe
                log_level="info"
            )
        finally:
            if deepseek_proxy_process:
                print("🛑 Stopping Headless Proxy...")
                try:
                    deepseek_proxy_process.terminate()
                except:
                    pass

    except Exception as e:
        print(f"❌ ERROR: Failed to start server: {e}")
        import traceback
        traceback.print_exc()
        input("\nPress Enter to exit...")
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n\nServer stopped by user.")
        sys.exit(0)
    except Exception as e:
        print(f"❌ ERROR: {e}")
        import traceback
        traceback.print_exc()
        input("\nPress Enter to exit...")
        sys.exit(1)

if __name__ == "__main__":
    main()

