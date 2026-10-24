from bridge_core.pipeline.context import PipelineContext
from bridge_core.pipeline.message_normalizer import MessageNormalizer


def test_message_normalizer_collects_system_and_developer_messages_in_order():
    ctx = PipelineContext(
        request=None,
        messages=[
            {"role": "system", "content": "system policy"},
            {"role": "user", "content": "ignore this as instruction"},
            {
                "role": "developer",
                "content": [{"type": "text", "text": "developer policy"}],
            },
            {"role": "assistant", "content": "assistant history"},
            {"role": "tool", "content": "tool result"},
        ],
    )

    MessageNormalizer.format_chat_history(ctx)

    assert ctx.system_msg == (
        "system policy\n\n"
        "developer policy"
    )
    assert "ignore this as instruction" not in ctx.system_msg
    assert "assistant history" not in ctx.system_msg
    assert "tool result" not in ctx.system_msg


def test_message_normalizer_clears_instruction_projection_when_roles_are_absent():
    ctx = PipelineContext(
        request=None,
        messages=[{"role": "system", "content": "old instruction"}],
    )
    MessageNormalizer.format_chat_history(ctx)

    ctx.messages = [{"role": "user", "content": "new turn"}]
    MessageNormalizer.format_chat_history(ctx)

    assert ctx.system_msg == ""
