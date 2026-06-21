from typing import Dict, Any, List, Optional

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

def map_error_code(exit_code: int, stderr: str) -> Optional[str]:
    """Map shell exit code and stderr patterns to Swarm error codes."""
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
    if "timed out" in s or "timeout" in s:
        return "TIMEOUT"
    
    if "cannot find path" in s or "not found" in s or "no such file" in s:
        return "FILE_NOT_FOUND"
    if "access denied" in s or "denied" in s or "forbidden" in s:
        return "PERMISSION_DENIED"
    
    return "EXECUTION_ERROR"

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
            "SYNTAX_ERROR": "Syntax error",
            "EXECUTION_ERROR": "Execution error",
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
