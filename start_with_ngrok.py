#!/usr/bin/env python3
"""
Start server with ngrok and auto-update openapi.yaml
"""
import os
import sys
import subprocess
import time
import pathlib
from pathlib import Path

import atexit

ngrok_process = None

def cleanup():
    """Kill ngrok process on exit"""
    global ngrok_process
    if ngrok_process:
        print("Stopping ngrok...")
        try:
            # Windows: taskkill /T (tree) /F (force) needed to kill subprocesses
            if sys.platform == 'win32':
                subprocess.run(['taskkill', '/F', '/T', '/PID', str(ngrok_process.pid)], 
                             capture_output=True)
            else:
                ngrok_process.terminate()
        except:
            pass
        ngrok_process = None

atexit.register(cleanup)

def get_setup_dir() -> Path:
    """Get setup directory"""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent
    else:
        return Path(__file__).parent

def check_ngrok():
    """Check if ngrok is installed"""
    try:
        result = subprocess.run(
            ['ngrok', 'version'],
            capture_output=True,
            text=True,
            timeout=2
        )
        return result.returncode == 0
    except:
        return False

def start_ngrok(port=3210):
    """Start ngrok tunnel (without PIPE to avoid deadlock)"""
    global ngrok_process
    try:
        print(f"Starting ngrok tunnel to port {port}...")
        
        # Redirect to log file instead of PIPE
        log_dir = get_setup_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        ngrok_log = log_dir / "ngrok.log"
        
        with open(ngrok_log, 'a', encoding='utf-8') as log_file:
            ngrok_process = subprocess.Popen(
                ['ngrok', 'http', str(port)],
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            )
        
        print(f"✓ ngrok started (log: {ngrok_log})")
        return True
    except Exception as e:
        print(f"ERROR: Failed to start ngrok: {e}")
        return False

def main():
    """Main function"""
    print("=" * 60)
    print("GPT Agent - Start with ngrok")
    print("=" * 60)
    print()
    
    # Check ngrok
    if not check_ngrok():
        print("ERROR: ngrok is not installed or not in PATH")
        print()
        print("Please install ngrok:")
        print("  1. Download from https://ngrok.com/download")
        print("  2. Extract ngrok.exe to a folder in PATH")
        print("  3. Or place ngrok.exe in this directory")
        print()
        input("Press Enter to exit...")
        sys.exit(1)
    
    # Start ngrok
    port = int(os.getenv("PORT", "3210"))
    if not start_ngrok(port):
        print("Failed to start ngrok")
        sys.exit(1)
    
    # Wait a bit for ngrok to initialize
    print("Waiting for ngrok to initialize...")
    time.sleep(3)
    
    # Auto-update openapi.yaml
    print()
    print("Updating openapi.yaml with ngrok URL...")
    try:
        from auto_update_ngrok import wait_for_ngrok_and_update
        wait_for_ngrok_and_update()
    except ImportError:
        print("WARNING: auto_update_ngrok.py not found")
        print("   You can manually run: python update_ngrok_url.py")
    
    print()
    print("=" * 60)
    print("Starting GPT Agent Server")
    print("=" * 60)
    print()
    
    # Start server
    try:
        import uvicorn
        from dotenv import load_dotenv
        
        load_dotenv()
        
        host = os.getenv("HOST", "127.0.0.1")
        
        print(f"Server: http://{host}:{port}")
        print(f"API docs: http://{host}:{port}/docs")
        print(f"ngrok: Check ngrok dashboard at http://127.0.0.1:4040")
        print("\nPress Ctrl+C to stop\n")
        
        uvicorn.run(
            "app:app",
            host=host,
            port=port,
            reload=False,
            log_level="info"
        )
    except KeyboardInterrupt:
        print("\n\nServer stopped.")
    except Exception as e:
        print(f"ERROR: {e}")
        import traceback
        traceback.print_exc()
        input("\nPress Enter to exit...")
        sys.exit(1)

if __name__ == "__main__":
    main()

