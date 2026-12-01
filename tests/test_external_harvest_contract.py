import asyncio
import json
import threading
import time

import pytest
from fastapi import BackgroundTasks

from swarm_engine import SwarmEngine, SwarmTab
from api.models import SwarmExternalEnqueueRequest, SwarmExternalHarvestRequest
import swarm.endpoints as swarm_endpoints


def _isolated_engine():
    engine = SwarmEngine.__new__(SwarmEngine)
    engine.lock = threading.RLock()
    engine._pending_task_condition = threading.Condition(engine.lock)
    engine.tabs = {
        7: SwarmTab(
            tab_id=7,
            role="backend-os-browser",
            last_seen=0,
            current_task_payload={"task_id": "sub-good"},
        )
    }
    engine.pending_injections = {7: []}
    engine.external_results = {}
    engine.external_callbacks = {}
    engine.external_webhook_secrets = {}
    engine.external_parent_tabs = {}
    engine.external_job_metadata = {
        "sub-good": {"tab_id": 7, "one_shot": False},
    }
    engine.pending_tab_retirements = {}
    engine.qa_handoffs = []
    engine.hub_tab_id = None
    engine.active_mission = None
    engine.save_state = lambda: None
    return engine


def test_external_harvest_rejects_unknown_job_id():
    engine = _isolated_engine()

    assert engine.submit_external_result(7, "stale", "sub-unknown") is False
    assert engine.external_results == {}


def test_external_harvest_rejects_stale_job_for_current_tab():
    engine = _isolated_engine()
    engine.external_job_metadata["sub-old"] = {"tab_id": 7, "one_shot": False}

    assert engine.submit_external_result(7, "stale", "sub-old") is False
    assert engine.external_results == {}


def test_feedback_only_claim_keeps_a_paced_head_queued_then_claims_feedback():
    engine = _isolated_engine()
    engine.tabs[7].last_seen = time.time()
    engine.pending_injections[7] = [
        {
            "task_id": "req-normal",
            "prompt": "normal prompt",
            "client_pacing_mode": "paced",
            "submit_enabled": False,
        },
        {
            "task_id": "grammar-feedback-12345678",
            "prompt": "correct the prior tool call",
            "client_pacing_mode": "feedback",
            "submit_enabled": False,
        },
    ]

    blocked = engine.get_pending_feedback_task(7)

    assert blocked == {"registered": True, "prompt": None}
    assert [task["task_id"] for task in engine.pending_injections[7]] == [
        "req-normal",
        "grammar-feedback-12345678",
    ]

    normal = engine.get_pending_tasks(7)
    assert normal["task_id"] == "req-normal"
    assert normal["client_pacing_mode"] == "paced"

    feedback = engine.get_pending_feedback_task(7)
    assert feedback["task_id"] == "grammar-feedback-12345678"
    assert feedback["client_pacing_mode"] == "feedback"
    assert engine.tabs[7].current_task_payload["task_id"] == "grammar-feedback-12345678"


def test_pacing_bypass_claim_preserves_fifo_and_claims_continuation_after_paced_head():
    engine = _isolated_engine()
    engine.tabs[7].last_seen = time.time()
    engine.pending_injections[7] = [
        {
            "task_id": "req-fresh-turn",
            "prompt": "fresh user turn",
            "client_pacing_mode": "paced",
            "submit_enabled": False,
        },
        {
            "task_id": "req-tool-continuation",
            "prompt": "tool result continuation",
            "client_pacing_mode": "continuation",
            "submit_enabled": False,
        },
    ]

    blocked = engine.get_pending_pacing_bypass_task(7)
    assert blocked == {"registered": True, "prompt": None}
    assert [task["task_id"] for task in engine.pending_injections[7]] == [
        "req-fresh-turn",
        "req-tool-continuation",
    ]

    fresh = engine.get_pending_tasks(7)
    assert fresh["task_id"] == "req-fresh-turn"
    assert fresh["client_pacing_mode"] == "paced"

    continuation = engine.get_pending_pacing_bypass_task(7)
    assert continuation["task_id"] == "req-tool-continuation"
    assert continuation["client_pacing_mode"] == "continuation"


@pytest.mark.asyncio
async def test_external_feedback_enqueue_preserves_pacing_mode_to_feedback_claim(monkeypatch):
    engine = _isolated_engine()
    engine.tabs[7].last_seen = time.time()
    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)

    request = SwarmExternalEnqueueRequest(
        tab_id=7,
        text="correct the rejected grammar",
        client_job_id="grammar-feedback-87654321",
        grammar_feedback_root_job_id="req-native-grammar-root",
        grammar_feedback_attempt=1,
        submit_enabled=False,
        client_pacing_mode="feedback",
    )
    enqueue = await swarm_endpoints.swarm_external_enqueue(request, authorization="Bearer test")
    feedback = await swarm_endpoints.swarm_pending_feedback_task(7, authorization="Bearer test")

    assert enqueue["status"] == "ok"
    assert engine.external_job_metadata["grammar-feedback-87654321"]["client_pacing_mode"] == "feedback"
    assert engine.external_job_metadata["grammar-feedback-87654321"][
        "grammar_feedback_root_job_id"
    ] == "req-native-grammar-root"
    assert engine.external_job_metadata["grammar-feedback-87654321"][
        "grammar_feedback_attempt"
    ] == 1
    assert feedback["task_id"] == "grammar-feedback-87654321"
    assert feedback["client_pacing_mode"] == "feedback"
    assert feedback["prompt"] == "correct the rejected grammar"


def test_external_enqueue_deduplicates_a_concurrent_grammar_feedback_attempt():
    engine = _isolated_engine()

    first = engine.enqueue_external_task(
        tab_id=7,
        text="first correction payload",
        client_job_id="grammar-feedback-first",
        grammar_feedback_root_job_id="req-native-grammar-root",
        grammar_feedback_attempt=2,
        submit_enabled=False,
        client_pacing_mode="feedback",
    )
    duplicate = engine.enqueue_external_task(
        tab_id=7,
        text="same logical correction observed by a duplicate stream",
        client_job_id="grammar-feedback-duplicate",
        grammar_feedback_root_job_id="req-native-grammar-root",
        grammar_feedback_attempt=2,
        submit_enabled=False,
        client_pacing_mode="feedback",
    )

    assert first == {
        "status": "ok",
        "job_id": "grammar-feedback-first",
        "tab_id": 7,
    }
    assert duplicate == {
        "status": "ok",
        "job_id": "grammar-feedback-first",
        "tab_id": 7,
        "idempotent": True,
        "grammar_feedback_deduplicated": True,
    }
    assert [task["task_id"] for task in engine.pending_injections[7]] == [
        "grammar-feedback-first"
    ]


def test_external_enqueue_defaults_to_paced_client_mode():
    request = SwarmExternalEnqueueRequest(tab_id=7, text="ordinary prompt")

    assert request.client_pacing_mode == "paced"


def test_external_enqueue_accepts_continuation_client_mode():
    request = SwarmExternalEnqueueRequest(
        tab_id=7,
        text="same logical turn",
        client_pacing_mode="continuation",
    )

    assert request.client_pacing_mode == "continuation"


@pytest.mark.asyncio
async def test_external_harvest_rejection_is_non_2xx(monkeypatch):
    engine = _isolated_engine()
    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)

    response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(tab_id=7, content="stale", job_id="sub-unknown"),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert response.status_code == 409
    assert json.loads(response.body)["error"] == "HARVEST_REJECTED"


@pytest.mark.asyncio
async def test_one_shot_harvest_uses_durable_retire_pipeline(monkeypatch):
    engine = _isolated_engine()
    engine.tabs[9] = SwarmTab(tab_id=9, role="hub", last_seen=0)
    engine.hub_tab_id = 9
    engine.external_job_metadata["sub-good"]["one_shot"] = True
    queue = asyncio.Queue()

    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(swarm_endpoints, "provisioning_queues", {"test": queue})

    response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(
            tab_id=7,
            content="done",
            job_id="sub-good",
            close_after_harvest=True,
        ),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert response["status"] == "ok"
    assert response["action"] == "KILL"
    assert response["retirement"]["status"] == "queued"
    assert response["retirement"]["old_tab_id"] == 7
    assert response["retirement"]["replacement_tab_id"] is None
    assert response["retirement"]["reason"] == "subagent_harvest"
    assert engine.pending_tab_retirements[7]["reason"] == "subagent_harvest"

    queued = queue.get_nowait()
    assert queued["event"] == "RETIRE"
    assert json.loads(queued["data"])["old_tab_id"] == 7


@pytest.mark.asyncio
async def test_one_shot_terminal_handoff_retires_after_worker_continuations(monkeypatch):
    """A native worker can finish after tool-result turns replace its task ID."""
    engine = _isolated_engine()
    engine.tabs[9] = SwarmTab(tab_id=9, role="hub", last_seen=0)
    engine.hub_tab_id = 9
    engine.external_parent_tabs["sub-good"] = 9
    engine.external_job_metadata["sub-good"]["one_shot"] = True
    # This mirrors the real v1/completions tool loop: the worker's current
    # browser turn has a fresh request ID by the time it emits the terminal
    # handoff for its original native sub-job.
    engine.tabs[7].current_task_payload = {"task_id": "req-followup"}
    queue = asyncio.Queue()

    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(swarm_endpoints, "provisioning_queues", {"test": queue})

    response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(
            tab_id=7,
            content="final worker report",
            job_id="sub-good",
            close_after_harvest=True,
        ),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert response["status"] == "ok"
    assert response["action"] == "KILL"
    assert response["retirement"]["old_tab_id"] == 7
    assert engine.external_results["sub-good"]["tab_id"] == 7
    assert "sub-good" not in engine.external_job_metadata
    assert engine.tabs[7].current_task_payload == {"task_id": "req-followup"}
    assert engine.tabs[9].role == "backend-os-browser"
    assert engine.pending_tab_retirements[7]["reason"] == "subagent_harvest"

    queued = queue.get_nowait()
    assert queued["event"] == "RETIRE"
    assert json.loads(queued["data"])["old_tab_id"] == 7


@pytest.mark.asyncio
async def test_reusable_worker_cannot_retire_by_sending_close_flag(monkeypatch):
    """The close field alone never grants a client-delegated worker authority."""
    engine = _isolated_engine()
    engine.tabs[9] = SwarmTab(tab_id=9, role="hub", last_seen=0)
    engine.hub_tab_id = 9
    engine.external_parent_tabs["sub-good"] = 9
    queue = asyncio.Queue()

    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(swarm_endpoints, "provisioning_queues", {"test": queue})

    response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(
            tab_id=7,
            content="client worker result",
            job_id="sub-good",
            close_after_harvest=True,
        ),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert response["status"] == "ok"
    assert response["action"] is None
    assert "retirement" not in response
    assert engine.pending_tab_retirements == {}
    assert queue.empty()


@pytest.mark.asyncio
async def test_one_shot_auto_harvest_is_deferred_until_final_handoff(monkeypatch):
    engine = _isolated_engine()
    engine.tabs[9] = SwarmTab(tab_id=9, role="hub", last_seen=0)
    engine.hub_tab_id = 9
    engine.external_job_metadata["sub-good"]["one_shot"] = True
    queue = asyncio.Queue()

    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(swarm_endpoints, "provisioning_queues", {"test": queue})

    response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(
            tab_id=7,
            content="intermediate provider completion",
            job_id="sub-good",
        ),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert response.status_code == 202
    assert json.loads(response.body)["status"] == "deferred"
    assert json.loads(response.body)["reason"] == "AWAITING_FINAL_WORKER_HANDOFF"
    assert "sub-good" not in engine.external_results
    assert "sub-good" in engine.external_job_metadata
    assert engine.pending_tab_retirements == {}
    assert queue.empty()

    final_response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(
            tab_id=7,
            content="final worker report",
            job_id="sub-good",
            close_after_harvest=True,
        ),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert final_response["status"] == "ok"
    assert final_response["action"] == "KILL"
    assert final_response["retirement"]["old_tab_id"] == 7
    assert engine.pending_tab_retirements[7]["reason"] == "subagent_harvest"


@pytest.mark.asyncio
async def test_qa_close_policy_does_not_retire_on_intermediate_auto_harvest(monkeypatch):
    engine = _isolated_engine()
    engine.tabs[9] = SwarmTab(tab_id=9, role="hub", last_seen=0)
    engine.hub_tab_id = 9
    engine.external_job_metadata["sub-good"].update(
        {"one_shot": True, "qa_close_after_harvest": True}
    )
    queue = asyncio.Queue()

    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(swarm_endpoints, "provisioning_queues", {"test": queue})

    response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(
            tab_id=7,
            content=":::tool fs_read\npath=package.json\n:::",
            job_id="sub-good",
        ),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert response.status_code == 202
    assert json.loads(response.body)["reason"] == "AWAITING_FINAL_WORKER_HANDOFF"
    assert "sub-good" not in engine.external_results
    assert engine.pending_tab_retirements == {}
    assert queue.empty()


@pytest.mark.asyncio
async def test_qa_reuse_final_handoff_keeps_worker_alive(monkeypatch):
    engine = _isolated_engine()
    engine.tabs[9] = SwarmTab(tab_id=9, role="hub", last_seen=0)
    engine.hub_tab_id = 9
    engine.external_parent_tabs["sub-good"] = 9
    engine.external_job_metadata["sub-good"].update(
        {"one_shot": True, "qa_close_after_harvest": False}
    )
    engine.external_job_metadata["qa_turn_followup"] = {
        "one_shot": True,
        "tab_id": 7,
        "qa_root_job_id": "sub-good",
    }
    engine.external_parent_tabs["qa_turn_followup"] = 9
    engine.tabs[7].current_task_payload = {"task_id": "qa_turn_followup"}
    queue = asyncio.Queue()

    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(swarm_endpoints, "provisioning_queues", {"test": queue})

    final_content = (
        ":::tool swarmExternalHarvest\n"
        "job_id=sub-good\n"
        "close_after_harvest=false\n"
        "content=<![CDATA[\n[PASS]\nfinal QA report\n]]>\n"
        ":::"
    )
    response = await swarm_endpoints.swarm_external_harvest(
        SwarmExternalHarvestRequest(
            tab_id=7,
            content=final_content,
            job_id="sub-good",
            close_after_harvest=False,
        ),
        BackgroundTasks(),
        authorization="Bearer test",
    )

    assert response["status"] == "ok"
    assert response["action"] is None
    assert "retirement" not in response
    assert engine.pending_tab_retirements == {}
    assert engine.tabs[7].current_task_payload is None
    assert "sub-good" in engine.external_results


@pytest.mark.asyncio
@pytest.mark.parametrize("one_shot", [False, True])
async def test_external_enqueue_mutations_run_under_engine_lock(monkeypatch, one_shot):
    class ProbeLock:
        def __init__(self):
            self.held = False

        def __enter__(self):
            self.held = True
            return self

        def __exit__(self, *_args):
            self.held = False

    class ProbeEngine(SwarmEngine):
        def __init__(self):
            self.lock = ProbeLock()
            self.tabs = {7: object()}
            self.pending_injections = {}
            self.external_results = {}
            self.external_callbacks = {}
            self.external_webhook_secrets = {}
            self.external_parent_tabs = {}
            self.external_job_metadata = {}
            self.save_calls = 0

        def _queue_injection_no_lock(self, **_kwargs):
            assert self.lock.held

        def save_state(self):
            assert not self.lock.held
            self.save_calls += 1
            assert self.external_job_metadata

    engine = ProbeEngine()
    monkeypatch.setattr(swarm_endpoints.swarm_engine, "swarm_engine", engine)
    monkeypatch.setattr(swarm_endpoints, "auth_dep", lambda *_args, **_kwargs: True)

    response = await swarm_endpoints.swarm_external_enqueue(
        SwarmExternalEnqueueRequest(tab_id=7, text="work", one_shot=one_shot),
        authorization="Bearer test",
    )

    assert response["status"] == "ok"
    assert engine.save_calls == 1
