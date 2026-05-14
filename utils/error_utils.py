from typing import Dict, Any, List

def get_user_friendly_error(error_code: str, context: Dict[str, Any] = None) -> str:
    """Get user-friendly error message with actionable guidance"""
    if context is None:
        context = {}
    
    messages = {
        "PERMISSION_DENIED": "Permission denied. Try running as administrator or check file permissions.",
        "FILE_NOT_FOUND": f"File not found: {context.get('path', 'unknown')}. Check the path and try again.",
        "JOB_NOT_FOUND": f"Job not found: {context.get('job_id', 'unknown')}. The job may have been deleted or the ID is incorrect.",
        "INVALID_PATH": f"Invalid path: {context.get('path', 'unknown')}. Ensure path is valid and accessible.",
        "TIMEOUT": f"Operation timed out after {context.get('timeout', 'unknown')}s. Try increasing timeout or check system load.",
        "NETWORK_DENIED": "Network access denied by policy. Enable network access in job policy to use network commands.",
        "MISSING_DEPENDENCY": f"Missing dependency: {context.get('dependency', 'unknown')}. Install required package and try again.",
        "SHELL_NOT_FOUND": f"Shell '{context.get('command', 'unknown')}' not found. {context.get('error', '')}",
        "IO_ERROR": f"I/O error: {context.get('error', 'unknown')}. Check disk space and file permissions.",
        "INVALID_INPUT": f"Invalid input: {context.get('field', 'unknown')}. Check input format and try again.",
        "MISSING_FIELD": f"Missing required field: {context.get('field', 'unknown')}. Check request parameters.",
        "UNKNOWN": f"Unexpected error: {context.get('error', 'unknown')}. Check logs for details.",
    }
    
    base_message = messages.get(error_code, f"Error: {error_code}")
    if context:
        suggestions = context.get("suggestions", [])
        if suggestions:
            base_message += f" Suggestions: {', '.join(suggestions)}"
    
    return base_message

def map_exception_to_error_code(e: Exception) -> str:
    """Map exception type to a string error code."""
    from fastapi import HTTPException
    import subprocess
    if isinstance(e, HTTPException):
        return "HTTP_ERROR"
    if isinstance(e, PermissionError):
        return "PERMISSION_DENIED"
    if isinstance(e, FileNotFoundError):
        return "FILE_NOT_FOUND"
    if isinstance(e, (TimeoutError, subprocess.TimeoutExpired)):
        return "TIMEOUT"
    return "UNKNOWN"

def map_error_code(exit_code: int, stderr: str) -> str:
    """Map shell exit code and stderr patterns to Swarm error codes."""
    if exit_code == 0:
        return "OK"
    
    s = (stderr or "").lower()
    if "not recognized" in s or "not found" in s or "no such file" in s:
        return "COMMAND_NOT_FOUND"
    if "permission denied" in s or "access is denied" in s:
        return "PERMISSION_DENIED"
    if "timed out" in s or "timeout" in s:
        return "TIMEOUT"
    if "syntax error" in s:
        return "SYNTAX_ERROR"
    
    return "EXECUTION_ERROR"
