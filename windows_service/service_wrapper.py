"""
Windows Service wrapper for GPT Agent Backend OS
"""
import os
import sys
import pathlib
import time
import threading
import subprocess

# Windows service imports
try:
    import win32serviceutil
    import win32service
    import win32event
    import servicemanager
    import win32api
    import win32con
    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False
    print("WARNING: pywin32 not available. Service mode will not work.")
    # Create dummy base class to prevent import errors
    class DummyServiceFramework:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("pywin32 is required for service mode")
    win32serviceutil = type('Module', (), {'ServiceFramework': DummyServiceFramework})()

# Only define service class if win32 is available
if WIN32_AVAILABLE:
    class GPTAgentService(win32serviceutil.ServiceFramework):
        """Windows Service for GPT Agent Backend OS"""
        
        _svc_name_ = "GPTAgentService"
        _svc_display_name_ = "GPT Agent Backend OS"
        _svc_description_ = "Backend OS service for ChatGPT Actions integration. Provides remote brain (LLM) + local kernel (agent) capabilities."
        
        def __init__(self, args):
            if not WIN32_AVAILABLE:
                raise RuntimeError("pywin32 is required for service mode")
            
            win32serviceutil.ServiceFramework.__init__(self, args)
            self.hWaitStop = win32event.CreateEvent(None, 0, 0, None)
            self.is_alive = True
            self.server_thread = None
            self.ngrok_process = None
            self.uvicorn_server = None  # Store server instance for graceful shutdown
            self.ngrok_log_file = None  # Store log file handle for cleanup
        
        def SvcStop(self):
            """Stop the service with graceful shutdown"""
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                servicemanager.PYS_SERVICE_STOPPED,
                (self._svc_name_, '')
            )
            self.is_alive = False
            win32event.SetEvent(self.hWaitStop)
            
            # Gracefully shutdown uvicorn server
            if self.uvicorn_server:
                try:
                    servicemanager.LogMsg(
                        servicemanager.EVENTLOG_INFORMATION_TYPE,
                        servicemanager.PYS_SERVICE_STOPPED,
                        ("Shutting down uvicorn server gracefully...", '')
                    )
                    # Signal uvicorn to stop
                    self.uvicorn_server.should_exit = True
                    # Wait up to 10 seconds for graceful shutdown
                    shutdown_timeout = 10
                    start_time = time.time()
                    while self.server_thread and self.server_thread.is_alive() and (time.time() - start_time) < shutdown_timeout:
                        time.sleep(0.1)
                    
                    if self.server_thread and self.server_thread.is_alive():
                        servicemanager.LogMsg(
                            servicemanager.EVENTLOG_WARNING_TYPE,
                            servicemanager.PYS_SERVICE_STOPPED,
                            ("Server thread still alive after timeout, forcing stop", '')
                        )
                except Exception as e:
                    servicemanager.LogErrorMsg(f"Error during server shutdown: {e}")
            
            # Stop ngrok if running
            if self.ngrok_process:
                try:
                    self.ngrok_process.terminate()
                    self.ngrok_process.wait(timeout=5)
                except:
                    try:
                        self.ngrok_process.kill()
                    except:
                        pass
            
            # Close ngrok log file handle
            if self.ngrok_log_file:
                try:
                    self.ngrok_log_file.flush()
                    self.ngrok_log_file.close()
                    self.ngrok_log_file = None
                except:
                    pass
        
    def SvcDoRun(self):
        """Main service execution"""
        servicemanager.LogMsg(
            servicemanager.EVENTLOG_INFORMATION_TYPE,
            servicemanager.PYS_SERVICE_STARTED,
            (self._svc_name_, '')
        )
        
        # Start server in background thread
        self.server_thread = threading.Thread(target=self._run_server, daemon=True)
        self.server_thread.start()
        
        # Start ngrok if available
        self._start_ngrok()
        
        # Wait for stop signal
        win32event.WaitForSingleObject(self.hWaitStop, win32event.INFINITE)
        
    def _run_server(self):
        """Run FastAPI server with graceful shutdown support"""
        try:
            import uvicorn
            from uvicorn import Config, Server
            from dotenv import load_dotenv
            from backend_update_manager import set_shutdown_callback
            
            # Use sys.executable.parent for frozen mode (PyInstaller)
            if getattr(sys, 'frozen', False):
                base_dir = pathlib.Path(sys.executable).parent
            else:
                base_dir = pathlib.Path(__file__).parent.parent
            
            # Load .env file
            load_dotenv(base_dir / ".env")
            
            host = os.getenv("HOST", "127.0.0.1")
            port = int(os.getenv("PORT", "3210"))
            
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                servicemanager.PYS_SERVICE_STARTED,
                (f"Starting server on http://{host}:{port}", '')
            )
            
            # Create uvicorn config and server for programmatic control
            config = Config(
                "app:app",
                host=host,
                port=port,
                reload=False,
                log_level="info"
            )
            self.uvicorn_server = Server(config=config)
            
            # Run server (will respect server.should_exit flag)
            set_shutdown_callback(lambda: setattr(self.uvicorn_server, "should_exit", True))
            try:
                self.uvicorn_server.run()
            finally:
                set_shutdown_callback(None)
            
        except Exception as e:
            servicemanager.LogErrorMsg(f"Failed to start server: {e}")
            import traceback
            servicemanager.LogErrorMsg(traceback.format_exc())
    
    def _start_ngrok(self):
        """Start ngrok tunnel if available (with proper output handling)"""
        try:
            # Check if ngrok is available
            result = subprocess.run(
                ['ngrok', 'version'],
                capture_output=True,
                text=True,
                timeout=2
            )
            if result.returncode != 0:
                return
            
            # Start ngrok in background - redirect to log file to avoid PIPE deadlock
            port = int(os.getenv("PORT", "3210"))
            
            # Create log directory if needed
            log_dir = pathlib.Path(os.getenv("LOG_DIR", pathlib.Path.home() / ".gpt_agent"))
            try:
                log_dir.mkdir(parents=True, exist_ok=True)
                ngrok_log = log_dir / "ngrok.log"
                # Try opening the log file to verify permissions
                self.ngrok_log_file = open(ngrok_log, 'a', encoding='utf-8')
            except PermissionError:
                # Fallback to APPDATA or Temp
                fallback_dir = pathlib.Path(os.environ.get("APPDATA", "C:\\Temp")) / "GPTAgent"
                fallback_dir.mkdir(parents=True, exist_ok=True)
                ngrok_log = fallback_dir / "ngrok.log"
                self.ngrok_log_file = open(ngrok_log, 'a', encoding='utf-8')
            
            self.ngrok_process = subprocess.Popen(
                ['ngrok', 'http', str(port)],
                stdout=self.ngrok_log_file,
                stderr=subprocess.STDOUT,  # Merge stderr to stdout
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            )
            
            # Start watchdog thread to monitor ngrok and update URL
            self.ngrok_watchdog = threading.Thread(
                target=self._ngrok_watchdog,
                daemon=True,
                args=(port,)
            )
            self.ngrok_watchdog.start()
            
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                servicemanager.PYS_SERVICE_STARTED,
                (f"ngrok tunnel started for port {port}, log: {ngrok_log}", '')
            )
        except Exception as e:
            # ngrok not available or failed - not critical
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_WARNING_TYPE,
                servicemanager.PYS_SERVICE_STARTED,
                (f"ngrok not started: {e}", '')
            )
    
    def _ngrok_watchdog(self, port: int):
        """Watchdog thread: monitor ngrok process and update public URL"""
        import time
        
        # Try to import requests, fail gracefully if not available
        try:
            import requests
            requests_available = True
        except ImportError:
            requests_available = False
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_WARNING_TYPE,
                servicemanager.PYS_SERVICE_STARTED,
                ("ngrok watchdog: requests module not available, URL updates disabled", '')
            )
        
        # Wait for ngrok to be ready
        time.sleep(3)
        
        while self.is_alive:
            try:
                # Check if process is still alive
                if self.ngrok_process and self.ngrok_process.poll() is not None:
                    # Process died, try to restart
                    servicemanager.LogMsg(
                        servicemanager.EVENTLOG_WARNING_TYPE,
                        servicemanager.PYS_SERVICE_STARTED,
                        ("ngrok process died, attempting restart", '')
                    )
                    self._start_ngrok()
                    break
                
                # Try to get public URL from ngrok API (only if requests available)
                if requests_available:
                    try:
                        response = requests.get(
                            "http://127.0.0.1:4040/api/tunnels",
                            timeout=2
                        )
                        if response.status_code == 200:
                            tunnels = response.json().get("tunnels", [])
                            if tunnels:
                                public_url = tunnels[0].get("public_url", "")
                                if public_url:
                                    # Update openapi.yaml if possible
                                    self._update_openapi_url(public_url)
                    except Exception as e:
                        # Best-effort, don't crash
                        # Only log if it's not a connection error (normal when ngrok not running)
                        if "Connection" not in str(e):
                            servicemanager.LogErrorMsg(f"ngrok watchdog URL fetch error: {e}")
                
                # Check every 30 seconds
                time.sleep(30)
            except Exception as e:
                servicemanager.LogErrorMsg(f"ngrok watchdog error: {e}")
                time.sleep(30)
    
    def _update_openapi_url(self, public_url: str):
        """Update openapi.yaml with current ngrok URL (best-effort)"""
        try:
            if getattr(sys, 'frozen', False):
                base_dir = pathlib.Path(sys.executable).parent
            else:
                base_dir = pathlib.Path(__file__).parent.parent
            openapi_path = base_dir / "openapi.yaml"
            if not openapi_path.exists():
                return
            
            # Read current content
            with open(openapi_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # Update server URL (simple regex replace)
            import re
            pattern = r'(\s+url:\s+)(https?://[^\s]+)'
            replacement = f'\\1{public_url}'
            new_content = re.sub(pattern, replacement, content)
            
            if new_content != content:
                # Write back
                with open(openapi_path, 'w', encoding='utf-8') as f:
                    f.write(new_content)
                
                servicemanager.LogMsg(
                    servicemanager.EVENTLOG_INFORMATION_TYPE,
                    servicemanager.PYS_SERVICE_STARTED,
                    (f"Updated openapi.yaml with URL: {public_url}", '')
                )
        except Exception as e:
            # Best-effort, don't crash service
            pass

def is_admin():
    try:
        import ctypes
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False

def main():
    """Main entry point for service"""
    if not WIN32_AVAILABLE:
        print("ERROR: pywin32 is required for service mode")
        print("Install with: pip install pywin32")
        sys.exit(1)
    
    if len(sys.argv) > 1 and sys.argv[1] in ("install", "remove", "start", "stop"):
        if not is_admin():
            print("ERROR: Administrator privileges are required to manage services.")
            print("Please run this script from an elevated command prompt (Run as Administrator).")
            sys.exit(1)
            
    if len(sys.argv) == 1:
        # Running as service
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(GPTAgentService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        # Command line: install, remove, start, stop, restart, debug
        win32serviceutil.HandleCommandLine(GPTAgentService)

if __name__ == '__main__':
    main()

