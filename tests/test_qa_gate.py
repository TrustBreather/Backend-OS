import pytest


@pytest.mark.asyncio
async def test_prompt_builder_merges_ready_gate_only_for_matching_next_turn(monkeypatch):
    from bridge_core.pipeline.context import PipelineContext
    from bridge_core.pipeline.prompt_builder import PromptBuilder
    from bridge_core.qa_gate import (
        bind_qa_job,
        clear_gate_state,
        complete_qa_job,
        register_checkpoint,
    )
    import bridge_core.pipeline.prompt_builder as prompt_builder

    try:
        register_checkpoint("checkpoint-3", 17, "id:conversation-a")
        bind_qa_job("qa-3", "checkpoint-3")
        complete_qa_job("qa-3", "[PASS]\nEvidence: exact parent")
        async def fake_get_target_tab_id(*_args, **_kwargs):
            return 17

        monkeypatch.setattr(prompt_builder, "get_target_tab_id", fake_get_target_tab_id)
        prompt_builder.initiated_tabs.add(17)

        ctx = PipelineContext(
            request=object(),
            body={"conversation_id": "conversation-a"},
            messages=[{"role": "user", "content": "next turn"}],
            bridge_settings={"inject_line_numbers": False},
            last_raw="next turn",
        )
        result = await PromptBuilder.build_final_payload(ctx, object())

        assert result.qa_gate_claim_id
        assert "BACKENDOS QA REVIEW" in result.final_prompt
        assert "next turn" in result.final_prompt
    finally:
        clear_gate_state()


def test_gate_claim_requires_exact_tab_and_conversation_key():
    from bridge_core.qa_gate import (
        bind_qa_job,
        claim_for_request,
        clear_gate_state,
        complete_qa_job,
        register_checkpoint,
    )

    try:
        gate_id = register_checkpoint("checkpoint-1", 17, "id:conversation-a")
        bind_qa_job("qa-1", "checkpoint-1")
        assert complete_qa_job("qa-1", "[PASS]\nEvidence: exact tab") is True

        assert claim_for_request(18, "id:conversation-a") is None
        assert claim_for_request(17, "id:conversation-b") is None
        claim = claim_for_request(17, "id:conversation-a")
        assert claim is not None
        assert claim.gate_id == gate_id
        assert claim.qa_job_id == "qa-1"
        assert claim.verdict == "PASS"
    finally:
        clear_gate_state()


def test_gate_claim_can_be_released_for_enqueue_retry_and_acked():
    from bridge_core.qa_gate import (
        ack_claim,
        bind_qa_job,
        claim_for_request,
        clear_gate_state,
        complete_qa_job,
        register_checkpoint,
        release_claim,
    )

    try:
        register_checkpoint("checkpoint-2", 17, "tab:17")
        bind_qa_job("qa-2", "checkpoint-2")
        complete_qa_job("qa-2", "[FAIL]\nFix issue")

        first = claim_for_request(17, "tab:17")
        assert first is not None
        assert claim_for_request(17, "tab:17") is None
        assert release_claim(first.claim_id) is True

        retry = claim_for_request(17, "tab:17")
        assert retry is not None
        assert ack_claim(retry.claim_id) is True
        assert claim_for_request(17, "tab:17") is None
    finally:
        clear_gate_state()


def test_duplicate_registration_does_not_cancel_bound_gate():
    from bridge_core.qa_gate import (
        bind_qa_job,
        cancel_unbound_checkpoint,
        claim_for_request,
        clear_gate_state,
        complete_qa_job,
        register_checkpoint,
    )

    try:
        register_checkpoint("checkpoint-live", 17, "tab:17")
        assert bind_qa_job("qa-live", "checkpoint-live") is True
        assert register_checkpoint("checkpoint-duplicate", 17, "tab:17") != ""
        assert cancel_unbound_checkpoint("checkpoint-duplicate") is True
        assert complete_qa_job("qa-live", "[PASS]\nEvidence") is True
        claim = claim_for_request(17, "tab:17")
        assert claim is not None
        assert claim.qa_job_id == "qa-live"
    finally:
        clear_gate_state()


def test_pending_report_is_not_claimed_before_qa_finishes():
    from bridge_core.qa_gate import (
        bind_qa_job,
        claim_for_request,
        clear_gate_state,
        complete_qa_job,
        register_checkpoint,
    )

    try:
        register_checkpoint("checkpoint-pending", 17, "id:conversation-a")
        bind_qa_job("qa-pending", "checkpoint-pending")
        assert claim_for_request(17, "id:conversation-a") is None
        assert complete_qa_job("qa-pending", "[BLOCKED]\nEvidence unavailable") is True
        claim = claim_for_request(17, "id:conversation-a")
        assert claim is not None
        assert claim.verdict == "BLOCKED"
    finally:
        clear_gate_state()


def test_ready_reports_are_claimed_in_checkpoint_order():
    from bridge_core.qa_gate import (
        ack_claim,
        bind_qa_job,
        claim_for_request,
        clear_gate_state,
        complete_qa_job,
        register_checkpoint,
    )

    try:
        register_checkpoint("checkpoint-old", 17, "tab:17")
        bind_qa_job("qa-old", "checkpoint-old")
        register_checkpoint("checkpoint-new", 17, "tab:17")
        bind_qa_job("qa-new", "checkpoint-new")

        # A newer report cannot leapfrog an older pending checkpoint.
        assert complete_qa_job("qa-new", "[PASS]\nnew evidence") is True
        assert claim_for_request(17, "tab:17") is None

        assert complete_qa_job("qa-old", "[FAIL]\nold evidence") is True
        first = claim_for_request(17, "tab:17")
        assert first is not None
        assert first.qa_job_id == "qa-old"
        assert ack_claim(first.claim_id) is True

        second = claim_for_request(17, "tab:17")
        assert second is not None
        assert second.qa_job_id == "qa-new"
    finally:
        clear_gate_state()


def test_gate_report_verdicts_are_preserved_for_pass_fail_and_blocked():
    from bridge_core.qa_gate import (
        bind_qa_job,
        claim_for_request,
        clear_gate_state,
        complete_qa_job,
        register_checkpoint,
    )

    try:
        for index, verdict in enumerate(("PASS", "FAIL", "BLOCKED")):
            register_checkpoint(f"checkpoint-{index}", 20 + index, f"tab:{20 + index}")
            bind_qa_job(f"qa-{index}", f"checkpoint-{index}")
            assert complete_qa_job(f"qa-{index}", f"[{verdict}]\nEvidence") is True
            claim = claim_for_request(20 + index, f"tab:{20 + index}")
            assert claim is not None
            assert claim.verdict == verdict
    finally:
        clear_gate_state()


def test_conversation_key_prefers_explicit_or_metadata_identity_then_tab():
    from bridge_core.qa_gate import derive_conversation_key

    assert derive_conversation_key({"conversation_id": "conv-a"}, 17) == "id:conv-a"
    assert derive_conversation_key(
        {"conversation_id": None, "metadata": {"session_id": "sess-a"}}, 17
    ) == "id:sess-a"
    assert derive_conversation_key({}, 17) == "tab:17"
