"""Shared worker-to-hub handoff prompt contract."""


def build_worker_handoff_instruction(job_id: str, use_native_grammar: bool) -> str:
    """Build the final worker handoff contract for the active tool protocol."""
    job_id = str(job_id)

    if use_native_grammar:
        final_call = (
            ":::tool swarmExternalHarvest\n"
            f"job_id={job_id}\n"
            "content=<![CDATA[\n"
            "<final result>\n"
            "]]>" + "\n"
            ":::"
        )
    else:
        final_call = (
            f'<call:swarmExternalHarvest>{{"job_id": "{job_id}", '
            '"content": "<final result>"}}</call:swarmExternalHarvest>'
        )

    return (
        "[CRITICAL WORKER DIRECTIVE]\n"
        "- Do not use normal final text chat. Work on the assigned task using tools "
        "strictly sequentially, one tool call at a time.\n"
        "- NEVER call or request multiple tools in parallel; wait for each tool result "
        "before invoking the next tool.\n"
        "- Finish all task work and verification before reporting back.\n"
        "- Use exactly the job_id provided below; do not invent, regenerate, or modify it.\n"
        "- Your final response must contain exactly one swarmExternalHarvest tool call, "
        "with no normal text before or after it.\n"
        "- swarmExternalHarvest must be the last tool call; do not call any tool after it.\n"
        f"- YOUR JOB ID: {job_id}\n"
        "Emit the final call using the active protocol syntax:\n"
        f"{final_call}"
    )
