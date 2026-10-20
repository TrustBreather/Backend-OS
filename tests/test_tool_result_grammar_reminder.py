import pytest

from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer
from bridge_core.settings_manager import DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER
import bridge_core.pipeline.prompt_builder as prompt_builder


def _tool_result_context(enabled: bool, reminder_prompt: str | None = None) -> PipelineContext:
    ctx = PipelineContext(
        request=None,
        messages=[
            {
                "role": "tool",
                "name": "pwsh",
                "tool_call_id": "call-pwsh",
                "content": '{"result":"ok"}',
            }
        ],
        model="backend-os-tab-7788",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "tool_result_grammar_reminder_enabled": enabled,
            **(
                {"tool_result_grammar_reminder_prompt": reminder_prompt}
                if reminder_prompt is not None
                else {}
            ),
        },
    )
    return MessageNormalizer.format_chat_history(ctx)


@pytest.mark.parametrize("enabled", [False, True])
def test_tool_result_reminder_does_not_change_serialized_result_payload(enabled):
    ctx = _tool_result_context(enabled)

    assert ctx.last_raw == '{"pwsh":[{"result":"ok"}]}'
    assert ctx.tool_result_grammar_reminder_enabled is enabled


@pytest.mark.asyncio
async def test_tool_result_reminder_is_appended_after_native_result_frame(monkeypatch):
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7788})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "tool", "name": "pwsh", "content": "result"}],
        model="backend-os-tab-7788",
        tools=[],
        bridge_settings={
            "inject_line_numbers": True,
            "tool_result_grammar_reminder_enabled": True,
        },
    )
    ctx.last_raw = "⟶tool_result pwsh\nresult=「\nok\n」\n⟵"
    ctx.last_raw_is_native_tool_result_frame = True
    ctx.tool_result_grammar_reminder_enabled = True

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt.startswith("⟶tool_result pwsh\nresult=「\nok\n」\n⟵")
    assert result.final_prompt.endswith(DEFAULT_TOOL_RESULT_GRAMMAR_REMINDER)
    assert "1: ⟶tool_result" not in result.final_prompt


@pytest.mark.asyncio
async def test_custom_tool_result_reminder_prompt_is_used(monkeypatch):
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7790})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = _tool_result_context(True, "Use the active grammar now.")
    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt.endswith("Use the active grammar now.")
    assert "Tool grammar reminder" not in result.final_prompt


@pytest.mark.asyncio
async def test_tool_result_reminder_is_not_added_to_a_normal_user_turn(monkeypatch):
    monkeypatch.setattr(prompt_builder, "initiated_tabs", {7789})
    monkeypatch.setattr(prompt_builder, "tab_tool_signatures", {})
    monkeypatch.setattr(prompt_builder, "second_turn_injected_tabs", set())
    monkeypatch.setattr(prompt_builder, "hijacked_sessions", {})

    ctx = PipelineContext(
        request=None,
        messages=[{"role": "user", "content": "hello"}],
        model="backend-os-tab-7789",
        tools=[],
        bridge_settings={
            "inject_line_numbers": False,
            "tool_result_grammar_reminder_enabled": True,
        },
    )
    ctx.last_raw = "hello"
    MessageNormalizer.format_chat_history(ctx)

    result = await prompt_builder.PromptBuilder.build_final_payload(ctx, client=None)

    assert result.final_prompt == "hello"
    assert "Tool grammar reminder" not in result.final_prompt
