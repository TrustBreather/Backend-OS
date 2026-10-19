"""Shared worker-to-hub handoff prompt and terminal-result contract."""

import json
import re
from dataclasses import dataclass
from typing import Optional

from bridge_core.native_protocol import find_native_tool_block
from bridge_core.native_grammar_profiles import resolve_native_grammar_profile
from bridge_core.parsers import parse_grammar_to_json


_THINK_BLOCK = re.compile(r"<think>[\s\S]*?(?:</think>|$)", re.IGNORECASE)
_XML_HARVEST_BLOCK = re.compile(
    r"<call:swarmExternalHarvest(?:\s+[^>]*)?>([\s\S]*?)</call(?::swarmExternalHarvest)?>",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TerminalHarvest:
    """The only worker-controlled data accepted at the terminal boundary."""

    content: str
    close_after_harvest: bool


def extract_terminal_harvest(
    text: str,
    expected_job_id: str,
    syntax_version: str | None = None,
) -> Optional[TerminalHarvest]:
    """Parse one exact final ``swarmExternalHarvest`` call.

    This is deliberately stricter than generic tool parsing: a worker result
    is terminal only when the entire visible response is the designated
    handoff tool, its job id matches the queued task, and its content is a
    string.  It accepts both supported wire grammars so an in-flight task is
    not invalidated if the dashboard grammar toggle changes after dispatch.
    """
    if not isinstance(text, str) or not expected_job_id:
        return None

    clean_text = _THINK_BLOCK.sub("", text).strip()
    if not clean_text:
        return None

    args = None
    profile = resolve_native_grammar_profile(syntax_version)
    parse_profile = profile
    native_block = find_native_tool_block(
        clean_text,
        profile=profile if syntax_version is not None else None,
    )
    if native_block is None and profile.uses_unicode_frame_boundary:
        # A worker already in flight may still emit the legacy ASCII envelope
        # after the dashboard switches to the experimental frame profile.
        parse_profile = resolve_native_grammar_profile("unicode_batch_v1")
        native_block = find_native_tool_block(clean_text, profile=parse_profile)
    if (
        native_block is not None
        and native_block.start == 0
        and native_block.end == len(clean_text)
        and native_block.tool_name == "swarmExternalHarvest"
    ):
        try:
            body = native_block.body.strip()
            parse_syntax = syntax_version
            if parse_syntax is None and any(
                marker in body for marker in ("＠", "＋", "－", "「", "」")
            ):
                parse_syntax = "unicode_batch_v1"
            if (
                parse_profile.uses_unicode_batch_rules
                and "<![CDATA[" in body
                and "「" not in body
            ):
                parse_syntax = "standard"
            if resolve_native_grammar_profile(parse_syntax).uses_unicode_batch_rules:
                args = json.loads(
                    parse_grammar_to_json(
                        body,
                        syntax_version=parse_syntax,
                        allow_batch=True,
                    )
                )
            else:
                args = json.loads(parse_grammar_to_json(body))
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
    else:
        xml_match = _XML_HARVEST_BLOCK.fullmatch(clean_text)
        if xml_match is None:
            return None
        try:
            args = json.loads(xml_match.group(1).strip())
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    if not isinstance(args, dict) or args.get("job_id") != expected_job_id:
        return None

    content = args.get("content")
    if not isinstance(content, str):
        return None

    # Older in-flight workers did not receive this field.  Treat absence as a
    # non-close request so an upgrade cannot turn a malformed/legacy handoff
    # into a physical tab retirement.
    close_after_harvest = args.get("close_after_harvest", False)
    if not isinstance(close_after_harvest, bool):
        return None
    return TerminalHarvest(
        content=content,
        close_after_harvest=close_after_harvest,
    )


def extract_terminal_harvest_content(
    text: str,
    expected_job_id: str,
    syntax_version: str | None = None,
) -> Optional[str]:
    """Compatibility helper returning only terminal handoff content."""
    handoff = extract_terminal_harvest(
        text,
        expected_job_id,
        syntax_version=syntax_version,
    )
    return handoff.content if handoff is not None else None


def build_worker_handoff_instruction(
    job_id: str,
    use_native_grammar: bool,
    close_after_harvest: bool = False,
    syntax_version: str | None = None,
) -> str:
    """Build the final worker handoff contract for the active tool protocol."""
    job_id = str(job_id)
    close_literal = "true" if close_after_harvest else "false"

    if use_native_grammar:
        profile = resolve_native_grammar_profile(syntax_version)
        if profile.uses_unicode_frame_boundary:
            final_call = (
                f"{profile.tool_open_marker} swarmExternalHarvest\n"
                f"job_id={job_id}\n"
                f"close_after_harvest={close_literal}\n"
                f"content={profile.cdata_open_marker}\n"
                "<final result>\n"
                f"{profile.cdata_close_marker}\n"
                f"{profile.tool_close_marker}"
            )
        else:
            final_call = (
                ":::tool swarmExternalHarvest\n"
                f"job_id={job_id}\n"
                f"close_after_harvest={close_literal}\n"
                "content=<![CDATA[\n"
                "<final result>\n"
                "]]>" + "\n"
                ":::"
            )
    else:
        final_call = (
            f'<call:swarmExternalHarvest>{{"job_id": "{job_id}", '
            f'"close_after_harvest": {close_literal}, '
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
        f"- Echo close_after_harvest={close_literal} exactly. This value was assigned by BackendOS; it does not grant you authority to change tab lifecycle.\n"
        "The following is FORMAT REFERENCE ONLY. Do not emit or copy it during Phase 1; emit it only in Phase 2:\n"
        f"{final_call}"
    )
