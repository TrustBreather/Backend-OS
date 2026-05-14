from typing import Optional, Dict, Any, List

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
    else:
        # Failure: summarize error
        prefix = f"Command failed (code {exit_code})"
        if error_code:
            prefix += f" with error {error_code}"
            
        if stderr.strip():
            err_line = stderr.strip().splitlines()[0]
            return f"{prefix}: {err_line[:150]}"
        elif stdout.strip():
            out_line = stdout.strip().splitlines()[-1] # Take last line of output as context
            return f"{prefix}. Last output: {out_line[:150]}"
        return f"{prefix} with no error output."

def format_tool_result_text(job_id: str, action: str, response: Dict[str, Any]) -> str:
    """Format API response to TOOL_RESULT text block for GPT."""
    status = response.get("status", "UNKNOWN")
    exit_code = response.get("exit_code")
    error_code = response.get("error_code")
    suggested_next = response.get("suggested_next", "continue")
    
    lines = [
        "[TOOL_RESULT]",
        f"job_id={job_id}",
        f"status={status}",
        f"action={action}",
    ]
    
    if exit_code is not None:
        lines.append(f"exit_code={exit_code}")
    if error_code:
        lines.append(f"error_code={error_code}")
        
    lines.append(f"suggested_next={suggested_next}")
    lines.append("[/TOOL_RESULT]")
    
    return "\n".join(lines)
