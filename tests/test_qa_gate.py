import pytest


@pytest.mark.parametrize(
    "checkpoint_text",
    [
        "before\n:::checkpoint\nreview this\n:::",
        "before\n:::tool checkpoint\nintent=<![CDATA[\nreview this\n]]>\n:::",
    ],
)
@pytest.mark.asyncio
async def test_checkpoint_closes_current_sse_and_registers_next_turn_gate(
    checkpoint_text, monkeypatch
):
    from types import SimpleNamespace

    from bridge_core.pipeline.context import PipelineContext
    from bridge_core.pipeline.stream_orchestrator import StreamOrchestrator
    from bridge_core.qa_gate import (
        bind_qa_job,
        claim_for_request,
        clear_gate_state,
        complete_qa_job,
    )
    stream_job_id = (
        "main-stream-native"
        if ":::tool checkpoint" in checkpoint_text
        else "main-stream-legacy"
    )

    class Response:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

        def raise_for_status(self):
            return None

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, path, **_kwargs):
            assert f"/swarm/streams/{stream_job_id}" in path
            text = checkpoint_text
            return Response(
                {
                    "events": [
                        {"kind": "snapshot", "text": text},
                        {"kind": "done", "text": text},
                    ],
                    "next_offset": 1,
                }
            )

        async def post(self, *_args, **_kwargs):
            return Response({"cleared": True})

    async def dispatch(_target_tab_id, parent_job_id, *_args, **_kwargs):
        assert bind_qa_job("qa-for-main-stream", parent_job_id) is True

    request = SimpleNamespace(url=SimpleNamespace(port=3210))
    ctx = PipelineContext(
        request=request,
        body={"conversation_id": "conv-a"},
        stream=True,
        model="backend-os-browser",
        tools=[],
        bridge_settings={
            "use_native_grammar_protocol": True,
            "native_grammar_syntax_version": "beta",
            "qa_daemon_enabled": True,
        },
        request_id="qa-next-turn-test",
        target_tab_id=7001,
        job_id=stream_job_id,
    )

    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.httpx.AsyncClient", Client
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_base_url",
        lambda _port: "http://127.0.0.1:3210",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_app_token",
        lambda: "test-token",
    )
    monkeypatch.setattr(
        "bridge_core.pipeline.stream_orchestrator.get_bridge_settings",
        lambda: ctx.bridge_settings,
    )
    monkeypatch.setattr("bridge_core.watchdog._dispatch_qa_task", dispatch)

    clear_gate_state()
    try:
        response = await StreamOrchestrator.generate_sse(ctx)
        raw = []
        async for item in response.body_iterator:
            raw.append(item.decode() if isinstance(item, bytes) else item)
        await __import__("asyncio").sleep(0)

        payload_text = "".join(raw)
        assert "before" in payload_text
        assert payload_text.count("data: [DONE]") == 1
        assert "QA continuation reached the client" not in payload_text

        assert complete_qa_job("qa-for-main-stream", "[PASS]\nEvidence") is True
        claim = claim_for_request(7001, "id:conv-a")
        assert claim is not None
        assert claim.parent_stream_job_id == stream_job_id
    finally:
        clear_gate_state()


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
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "read",
                        "description": "Read a file.",
                        "parameters": {
                            "type": "object",
                            "properties": {"file_path": {"type": "string"}},
                            "required": ["file_path"],
                        },
                    },
                }
            ],
            bridge_settings={"inject_line_numbers": False},
            last_raw="next turn",
        )
        result = await PromptBuilder.build_final_payload(ctx, object())

        assert result.qa_gate_claim_id
        assert "[CHECKPOINT QA REVIEW]" in result.final_prompt
        assert "[END CHECKPOINT QA REVIEW]" in result.final_prompt
        assert "[BACKENDOS QA ACTION HANDOFF]" not in result.final_prompt
        assert "checkpoint_job_id=" not in result.final_prompt
        assert "qa_job_id=" not in result.final_prompt
        assert "verdict=PASS" not in result.final_prompt
        assert "[AVAILABLE TOOLS]" not in result.final_prompt
        assert "EBNF Grammar:" not in result.final_prompt
        assert "[PASS]" in result.final_prompt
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


def test_main_guidance_exposes_structured_checkpoint_intent_without_lifecycle_flag(
    monkeypatch,
):
    import bridge_core.prompt_formatter as prompt_formatter

    monkeypatch.setattr(
        prompt_formatter,
        "get_bridge_settings",
        lambda: {
            "qa_daemon_enabled": True,
            "use_native_grammar_protocol": True,
            "use_native_grammar_batch_mode": False,
            "native_grammar_syntax_version": "beta",
            "native_hub_agent_enabled": False,
            "native_sub_agent_enabled": False,
            "native_context_compaction_enabled": False,
        },
    )

    guidance = prompt_formatter.build_tool_guidance(
        [],
        include_swarm_tools=True,
        include_worker_handoff=False,
    )

    assert "- checkpoint:" in guidance
    assert "intent (required; string;" in guidance
    assert "multiline text is allowed" in guidance
    assert "does not execute a user tool, delegate work, or close any tab" in guidance
    assert "CheckpointCall" not in guidance
    assert ":::checkpoint" not in guidance
    assert "close_after_harvest" not in guidance


@pytest.mark.asyncio
async def test_dispatcher_acks_gate_only_after_enqueue_success(monkeypatch):
    from types import SimpleNamespace

    from bridge_core.pipeline.context import PipelineContext
    from bridge_core.pipeline.kernel_dispatcher import KernelDispatcher
    from bridge_core.qa_gate import (
        bind_qa_job,
        claim_for_request,
        clear_gate_state,
        complete_qa_job,
        register_checkpoint,
    )

    class Response:
        def __init__(self, status_code, payload=None):
            self.status_code = status_code
            self.payload = payload or {}
            self.text = "enqueue failed"

        def json(self):
            return self.payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    class Client:
        def __init__(self, response):
            self.response = response

        async def post(self, *_args, **_kwargs):
            return self.response

    async def make_context():
        register_checkpoint("checkpoint-dispatch", 17, "tab:17")
        bind_qa_job("qa-dispatch", "checkpoint-dispatch")
        complete_qa_job("qa-dispatch", "[PASS]\nEvidence")
        claim = claim_for_request(17, "tab:17")
        assert claim is not None
        return PipelineContext(
            request=SimpleNamespace(url=SimpleNamespace(port=3210)),
            bridge_settings={},
            request_id="request-dispatch",
            final_prompt="[QA REVIEW]\nuser turn",
            target_tab_id=17,
            actual_enqueue_tab_id=17,
            qa_gate_claim_id=claim.claim_id,
        )

    monkeypatch.setattr(
        "bridge_core.pipeline.kernel_dispatcher.get_app_token", lambda: "token"
    )

    try:
        success_ctx = await make_context()
        result = await KernelDispatcher.enqueue_job(
            success_ctx, Client(Response(200, {"job_id": "main-next"}))
        )
        assert result.job_id == "main-next"
        assert claim_for_request(17, "tab:17") is None

        failure_ctx = await make_context()
        result = await KernelDispatcher.enqueue_job(
            failure_ctx, Client(Response(503))
        )
        assert result.status_code == 500
        retry = claim_for_request(17, "tab:17")
        assert retry is not None
    finally:
        clear_gate_state()
