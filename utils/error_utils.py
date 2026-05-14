from typing import Dict, Any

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
    
    # Add context-specific guidance
    if context:
        suggestions = context.get("suggestions", [])
        if suggestions:
            base_message += f" Suggestions: {', '.join(suggestions)}"
    
    return base_message
