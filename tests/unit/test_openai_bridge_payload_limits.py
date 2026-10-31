from types import SimpleNamespace

import openai_bridge


def _ctx(final_prompt: str, image_payloads=None):
    return SimpleNamespace(
        final_prompt=final_prompt,
        image_payloads=list(image_payloads or []),
    )


def test_text_budget_counts_all_non_media_bytes(monkeypatch):
    monkeypatch.setattr(openai_bridge, "_MAX_TEXT_PROMPT_BYTES", 8)
    monkeypatch.setattr(openai_bridge, "_MAX_TOTAL_PROMPT_BYTES", 64)

    assert openai_bridge._prompt_payload_exceeds_limits(_ctx("12345678")) is False
    assert openai_bridge._prompt_payload_exceeds_limits(_ctx("123456789")) is True


def test_image_url_bytes_do_not_consume_text_budget(monkeypatch):
    monkeypatch.setattr(openai_bridge, "_MAX_TEXT_PROMPT_BYTES", 40)
    monkeypatch.setattr(openai_bridge, "_MAX_TOTAL_PROMPT_BYTES", 128)
    image_url = "data:image/png;base64," + ("A" * 48)
    marker = f"\n\n[3RD_PARTY_IMAGE: {image_url}]"
    ctx = _ctx(f"1: inspect\n2: {marker.strip()}", [marker])

    total_bytes, text_bytes = openai_bridge._prompt_payload_size_bytes(ctx)

    assert total_bytes > openai_bridge._MAX_TEXT_PROMPT_BYTES
    assert text_bytes <= openai_bridge._MAX_TEXT_PROMPT_BYTES
    assert openai_bridge._prompt_payload_exceeds_limits(ctx) is False


def test_total_multimodal_budget_still_fails_closed(monkeypatch):
    monkeypatch.setattr(openai_bridge, "_MAX_TEXT_PROMPT_BYTES", 64)
    monkeypatch.setattr(openai_bridge, "_MAX_TOTAL_PROMPT_BYTES", 40)
    image_url = "data:image/png;base64," + ("A" * 48)
    marker = f"\n\n[3RD_PARTY_IMAGE: {image_url}]"
    ctx = _ctx(f"inspect{marker}", [marker])

    assert openai_bridge._prompt_payload_exceeds_limits(ctx) is True


def test_stale_image_metadata_cannot_bypass_text_limit(monkeypatch):
    monkeypatch.setattr(openai_bridge, "_MAX_TEXT_PROMPT_BYTES", 8)
    monkeypatch.setattr(openai_bridge, "_MAX_TOTAL_PROMPT_BYTES", 128)
    stale_marker = "\n\n[3RD_PARTY_IMAGE: data:image/png;base64,AAAA]"
    ctx = _ctx("123456789", [stale_marker])

    total_bytes, text_bytes = openai_bridge._prompt_payload_size_bytes(ctx)

    assert total_bytes == text_bytes == 9
    assert openai_bridge._prompt_payload_exceeds_limits(ctx) is True
