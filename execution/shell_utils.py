import os
import sys
from typing import Optional

# Ensure parent root is reachable for sibling imports
root_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if root_path not in sys.path:
    sys.path.append(root_path)

# Seamlessly proxy to centralized utils to avoid import mismatches across agents
from utils.path_utils import resolve_job_path, resolve_job_cwd, validate_path_security
from utils.validation import detect_risky, check_network_allowed, validate_windows_reserved

__all__ = [
    "resolve_job_path", "resolve_job_cwd", "validate_path_security",
    "detect_risky", "check_network_allowed", "validate_windows_reserved",
    "summarize_output", "map_error_code"
]

def summarize_output(stdout: str, stderr: str, exit_code: int, error_code: Optional[str] = None) -> str:
    """Generate a concise summary of command output for GPT."""
    if exit_code == 0:
        if stdout.strip():
            lines = stdout.strip().splitlines()
            if len(lines) == 1:
                return f"Command succeeded: {lines[0][:150]}"
            else:
                return f"Command succeeded. Output: {lines[0][:100]}... ({len(lines)} lines)"
        return "Command succeeded with no output."
    
    if error_code:
        error_context = {
            "COMMAND_NOT_FOUND": "Command not found or not in PATH",
            "PERMISSION_DENIED": "Permission denied",
            "FILE_NOT_FOUND": "File or directory not found",
            "FILE_EXISTS": "File already exists",
            "MISSING_DEPENDENCY": "Missing required dependency or module",
            "TIMEOUT": "Command timed out",
        }.get(error_code, "Command failed")
        
        if stderr.strip():
            first_error = stderr.strip().splitlines()[0][:150]
            return f"{error_context}: {first_error}"
        elif stdout.strip():
            first_line = stdout.strip().splitlines()[0][:150]
            return f"{error_context}: {first_line}"
        return error_context
    
    if stderr.strip():
        first = stderr.strip().splitlines()[0][:200]
        return f"Command failed (exit {exit_code}): {first}"
    if stdout.strip():
        first = stdout.strip().splitlines()[0][:200]
        return f"Command failed (exit {exit_code}): {first}"
    return f"Command failed with exit code {exit_code}"

def map_error_code(exit_code: int, stderr: str) -> Optional[str]:
    """Map command output to standardized error codes."""
    if exit_code == 0:
        return None
    
    s = (stderr or "").lower()
    
    if "not recognized as an internal or external command" in s or "'" in s and "is not recognized" in s:
        return "COMMAND_NOT_FOUND"
    if "access is denied" in s or "permission denied" in s:
        return "PERMISSION_DENIED"
    if "cannot find the file" in s or "the system cannot find" in s:
        return "FILE_NOT_FOUND"
    if "already exists" in s or "file exists" in s or "cannot create a file when that file already exists" in s:
        return "FILE_EXISTS"
    
    if "modulenotfounderror" in s or "no module named" in s or "importerror" in s:
        return "MISSING_DEPENDENCY"
    if "syntaxerror" in s or "indentationerror" in s:
        return "SYNTAX_ERROR"
    if "filenotfounderror" in s or "file not found" in s:
        return "FILE_NOT_FOUND"
    
    if "cannot find path" in s:
        return "FILE_NOT_FOUND"
    if "access denied" in s:
        return "PERMISSION_DENIED"
    
    if "not found" in s:
        return "FILE_NOT_FOUND"
    if "denied" in s or "forbidden" in s:
        return "PERMISSION_DENIED"
    
    return "UNKNOWN"
