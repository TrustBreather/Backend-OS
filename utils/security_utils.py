from fastapi import HTTPException
from typing import Dict, Any
import logging

logger = logging.getLogger(__name__)

def check_network_allowed(job_id: str, command: str) -> None:
    """Check if network access is allowed for this job."""
    from jobs.manager import load_job_meta
    meta = load_job_meta(job_id)
    policy = meta.get("policy", {})
    
    if policy.get("allow_network", True):
        return
    
    # Detect network commands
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
