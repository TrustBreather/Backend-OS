"""
Advanced Anti-Debugging & Security Checks
"""
import sys
import os
import time
import ctypes
import threading
try:
    from ctypes import wintypes
except ImportError:
    pass

TH32CS_SNAPPROCESS = 0x00000002

class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD if 'wintypes' in globals() else ctypes.c_ulong),
        ("cntUsage", wintypes.DWORD if 'wintypes' in globals() else ctypes.c_ulong),
        ("th32ProcessID", wintypes.DWORD if 'wintypes' in globals() else ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD if 'wintypes' in globals() else ctypes.c_ulong),
        ("cntThreads", wintypes.DWORD if 'wintypes' in globals() else ctypes.c_ulong),
        ("th32ParentProcessID", wintypes.DWORD if 'wintypes' in globals() else ctypes.c_ulong),
        ("pcPriClassBase", wintypes.LONG if 'wintypes' in globals() else ctypes.c_long),
        ("dwFlags", wintypes.DWORD if 'wintypes' in globals() else ctypes.c_ulong),
        ("szExeFile", ctypes.c_char * 260)
    ]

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

def get_running_processes() -> list:
    """Get list of running process names using Windows API"""
    if sys.platform != 'win32':
        return []
        
    try:
        kernel32 = ctypes.windll.kernel32
        hSnapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if hSnapshot == -1:
            return []

        pe = PROCESSENTRY32()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
        processes = []
        
        if kernel32.Process32First(hSnapshot, ctypes.byref(pe)):
            while True:
                try:
                    processes.append(pe.szExeFile.decode('utf-8', 'ignore').lower())
                except:
                    pass
                if not kernel32.Process32Next(hSnapshot, ctypes.byref(pe)):
                    break
        
        kernel32.CloseHandle(hSnapshot)
        return processes
    except:
        return []

def check_blacklisted_processes() -> str:
    """Check for running analysis tools using native API"""
    if sys.platform != 'win32':
        return ""
        
    BLACKLIST = [
        "wireshark.exe", "fiddler.exe", "charles.exe", "httpdebugger.exe", "dnspy.exe", 
        "ilspy.exe", "de4dot.exe", "x64dbg.exe", "x32dbg.exe", "ollydbg.exe", "ida64.exe", 
        "ida32.exe", "cheatengine.exe", "processhacker.exe", "procexp.exe", "procmon.exe",
        "ghidra.exe", "idag.exe"
    ]
    
    try:
        processes = get_running_processes()
        for pname in processes:
            for bad in BLACKLIST:
                if pname == bad or pname.endswith('\\' + bad):
                     return bad.replace('.exe', '')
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
