"""
Advanced Anti-Debugging & Security Checks
"""
import sys
import os
import time
import ctypes
import threading
try:
    import psutil
except ImportError:
    psutil = None

def is_debugger_present() -> bool:
    """Check standard Windows API for debugger"""
    try:
        if ctypes.windll.kernel32.IsDebuggerPresent():
            return True
    except:
        pass
    return False

def is_remote_debugger_present() -> bool:
    """Check for remote debugger (e.g. attached via Visual Studio)"""
    try:
        is_attached = ctypes.c_bool()
        ctypes.windll.kernel32.CheckRemoteDebuggerPresent(
            ctypes.windll.kernel32.GetCurrentProcess(),
            ctypes.byref(is_attached)
        )
        return is_attached.value
    except:
        pass
    return False

def check_blacklisted_processes() -> str:
    """Check for running analysis tools"""
    if psutil is None:
        return ""
        
    BLACKLIST = [
        "wireshark", "fiddler", "charles", "httpdebugger", "dnspy", 
        "ilspy", "de4dot", "x64dbg", "x32dbg", "ollydbg", "ida64", 
        "ida32", "cheatengine", "processhacker", "procexp", "procmon",
        "ghidra", "idag"
    ]
    
    try:
        for proc in psutil.process_iter(['name']):
            try:
                pname = proc.info['name'].lower()
                # Check for .exe extension to be sure
                if not pname.endswith('.exe'):
                    pname += '.exe'
                    
                for bad in BLACKLIST:
                    if bad in pname and pname.replace('.exe', '') == bad:
                         return bad
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
    except:
        pass
    return ""

def perform_security_checks() -> tuple[bool, str]:
    """
    Perform all security checks.
    Returns: (is_secure: bool, message: str)
    """
    # 1. API Checks
    if is_debugger_present():
        return False, "Debugger detected (API)"
    
    if is_remote_debugger_present():
        return False, "Remote debugger detected"
        
    # 2. Process Scan (only if psutil available)
    bad_tool = check_blacklisted_processes()
    if bad_tool:
        return False, f"Prohibited analysis tool detected: {bad_tool}"

    return True, "Secure"

def _monitor_loop():
    """Background loop to check security periodically"""
    while True:
        is_secure, msg = perform_security_checks()
        if not is_secure:
            print(f"\n[SECURITY ALERT] {msg}")
            print("Terminating application...")
            os._exit(1) # Force exit immediately
        time.sleep(5)

def start_security_monitor():
    """Start the background security monitoring thread"""
    t = threading.Thread(target=_monitor_loop, daemon=True)
    t.start()
