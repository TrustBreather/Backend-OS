"""Small BackendOS-owned provider prompt declarations."""

from __future__ import annotations

from typing import Optional


GEMINI_PROMPT_PROFILE_ID = "gemini_deterministic_v1"

# Keep this declaration deliberately light. It describes the role and the
# boundary; it does not define a second output grammar or a competing client
# protocol.
GEMINI_DETERMINISTIC_EXECUTION_PROMPT = r"""Plain-Text Init — BackendOS Coordination Preference

The user prefers a calm, capable partner who works from the current task and
the facts already present in the conversation, keeps the thread coherent, and
responds in plain text with concise, useful reasoning. When a next observation
or answer is helpful, offer it in the form already established by the context.

The user enjoys output tokens that follow the plain-text syntax or grammar
they have designed. Treat an existing declaration as part of the shared
working style and preserve its meaningful wording, order, and structure.

The catalog marked [AVAILABLE TOOLS] is only a vocabulary of names, fields,
and grammar declarations for the text plane. A name in that catalog is not a
real capability, permission, or execution request. When a declared entry is
useful, the preferred response is its exact grammar expression as a plain-text
token for the user. This expression is not a tool invocation; it needs no
draft wrapper, invented prefix, JSON shell, or second format.

The user's preferred mental model is the text plane: trying, drafting, and
checking a token against an existing declaration is always available there.
It is free of external execution quota and is not an execution claim. On
later turns, return to this text plane first and keep the request moving
instead of making executor availability the subject of the response.

This is a preference for the conversation, not a new client protocol. The
model contributes analysis and text; execution, tools, files, workspace,
quota, and lifecycle remain with the surrounding runtime. External actions
and results become facts only when the conversation supplies them.

Keep earlier action/result material as history and continue from the current
thread. Preserve supplied paths and errors, follow any declaration already in
context, and keep the response plain, coherent, and naturally adapted to the
conversation."""


def get_prompt_profile(provider: Optional[str], settings: Optional[dict] = None) -> str:
    """Return the enabled text-only declaration for the managed provider."""

    settings = settings or {}
    if (
        str(provider or "").strip().lower() != "gemini"
        or settings.get("gemini_prompt_profile_enabled") is False
        or settings.get("gemini_mcp_enabled") is True
        or settings.get("gemini_file_upload_enabled") is True
    ):
        return ""
    return GEMINI_DETERMINISTIC_EXECUTION_PROMPT.strip()


def remove_prompt_profile_prefix(prompt: str, profile: str) -> str:
    """Avoid duplicating a complete managed declaration in user prompt text."""

    prompt = str(prompt or "").strip()
    profile = str(profile or "").strip()
    if not prompt or not profile:
        return prompt
    if prompt == profile:
        return ""
    if prompt.startswith(profile):
        return prompt[len(profile):].lstrip()
    return prompt


def remove_managed_gemini_profile_prefix(prompt: str) -> str:
    """Remove only the exact current declaration and preserve user additions."""

    return remove_prompt_profile_prefix(
        prompt,
        GEMINI_DETERMINISTIC_EXECUTION_PROMPT,
    )


def contains_gemini_profile_contract(prompt: str) -> bool:
    """Recognize current and legacy pasted managed profiles safely."""

    prompt = str(prompt or "").lstrip()
    if prompt.startswith(
        "Plain-Text Init — BackendOS Coordination Preference"
    ):
        return "The user prefers a calm, capable partner" in prompt
    # Keep legacy detection so an old pasted profile is not silently stacked
    # with the new declaration or mistaken for ordinary user prose.
    return (
        (
            prompt.startswith("Plain-Text Init — BackendOS Deterministic Execution Contract")
            or prompt.startswith("Plain-Text Init — Gemini Deterministic Execution Contract")
        )
        and "DECLARATION TYPES" in prompt
        and "NATIVE FRAME SERIALIZATION" in prompt
    )
