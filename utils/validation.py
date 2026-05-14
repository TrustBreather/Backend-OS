import re
import sys
import os
from typing import List
from fastapi import HTTPException

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

def detect_risky(command: str, patterns: List[str]) -> bool:
    """Detect risky commands using substring match and PowerShell verb equivalents."""
    if not patterns:
        return False
    
    lower = command.lower()
    
    if any(p.lower() in lower for p in patterns):
        return True
    
    ps_verb_map = {
        "rm ": ["remove-item", "remove-itemproperty"],
        "del ": ["remove-item", "delete-item"],
        "rmdir ": ["remove-item", "-itemtype", "directory"],
        "reg ": ["set-itemproperty", "remove-itemproperty", "new-itemproperty"],
        "shutdown": ["stop-computer", "restart-computer"],
        "reboot": ["restart-computer"],
        "format": ["format-volume"],
        "diskpart": ["diskpart"],
        "git push": ["git", "push"],
        "pip install": ["pip", "install", "python", "-m", "pip"],
        "choco ": ["choco", "chocolatey"],
        "winget ": ["winget"],
    }
    
    for pattern, equivalents in ps_verb_map.items():
        if any(p.lower() in pattern.lower() or pattern.lower() in p.lower() for p in patterns):
            if pattern.lower() in lower or any(equiv in lower for equiv in equivalents):
                return True
    
    return False

def validate_windows_reserved(name: str) -> None:
    """
    Block Windows reserved device names to prevent DoS/Hangs.
    Blocks: CON, PRN, AUX, NUL, COM1-9, LPT1-9 (case-insensitive, with extension or not).
    """
    if not name or sys.platform != "win32":
        return
        
    parts = re.split(r'[\\/\s]+', name)
    
    reserved_base = {"CON", "PRN", "AUX", "NUL"}
    for i in range(1, 10):
        reserved_base.add(f"COM{i}")
        reserved_base.add(f"LPT{i}")

    for part in parts:
        s_part = part.strip().upper()
        if not s_part:
            continue
            
        base_name = s_part.split('.')[0]
        if base_name in reserved_base:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid name: '{part.strip()}' is a Windows reserved device name."
            )

def check_network_allowed(job_id: str, command: str) -> None:
    """Check if network access is allowed for this job."""
    from jobs.manager import load_job_meta
    meta = load_job_meta(job_id)
    policy = meta.get("policy", {})
    
    if policy.get("allow_network", True):
        return
    
    lower = command.lower()
    network_patterns = [
        "curl", "wget", "invoke-webrequest", "invoke-restmethod",
        "downloadstring", "downloadfile", "webclient", "httpclient",
        "requests.get", "requests.post", "urllib", "httpx",
        "ping", "nslookup", "tracert", "traceroute",
        "telnet", "nc ", "netcat", "ssh ", "scp ", "ftp"
    ]
    
    if any(pattern in lower for pattern in network_patterns):
        raise HTTPException(
            status_code=403,
            detail=f"Network access denied by policy. Command contains network operation: {command[:100]}"
        )
