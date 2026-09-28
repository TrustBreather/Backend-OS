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
        "[WORKER MODE — CRITICAL]\n"
        "TWO PHASES — NEVER MIX THEM.\n"
        "PHASE 1 — WORK: Use work tools as needed; there is no one-tool-per-turn restriction. "
        "A work response may contain multiple work-tool calls. Do not emit progress prose. "
        "Do not emit swarmExternalHarvest or any harvest syntax in this phase.\n"
        "- NEVER call or request multiple tools in parallel with swarmExternalHarvest; multiple work-tool calls are allowed.\n"
        "PHASE 2 — SUBMIT: After all work and verification are complete and their results have returned, "
        "use a later response to emit exactly one swarmExternalHarvest call. That response must contain "
        "the harvest call only: no other tool call and no normal text.\n"
        f"- Use this exact job_id and never change it: {job_id}\n"
        "The following is FORMAT REFERENCE ONLY. Do not emit or copy it during Phase 1; emit it only in Phase 2:\n"
        f"{final_call}"
    )
