import json

import pytest

import openai_bridge
from bridge_core import settings_manager


def test_bridge_settings_default_includes_backend_prompt_fields(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    settings = settings_manager.get_bridge_settings()

    assert settings["inject_line_numbers"] is True
    assert settings["auto_provision_on_missing"] is False
    assert settings["backend_system_prompt_enabled"] is False
    assert settings["backend_system_prompt_second_turn_enabled"] is False
    assert settings["backend_system_prompt_explain_merge_enabled"] is True
    assert settings["backend_system_prompt"] == ""
    assert settings["preferred_provider"] == "deepseek"


def test_save_bridge_settings_sanitizes_backend_prompt_and_provider(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(settings_manager, "BRIDGE_SETTINGS_FILE", str(settings_file))

    saved = settings_manager.save_bridge_settings({
        "backend_system_prompt_enabled": True,
        "backend_system_prompt_second_turn_enabled": True,
        "backend_system_prompt_explain_merge_enabled": False,
        "backend_system_prompt": "a" * (settings_manager.MAX_BACKEND_SYSTEM_PROMPT_CHARS + 10),
        "preferred_provider": "../bad-provider",
    })

    assert saved["backend_system_prompt_enabled"] is True
    assert saved["backend_system_prompt_second_turn_enabled"] is True
    assert saved["backend_system_prompt_explain_merge_enabled"] is False
    assert len(saved["backend_system_prompt"]) == settings_manager.MAX_BACKEND_SYSTEM_PROMPT_CHARS
    assert saved["preferred_provider"] == "deepseek"
    assert json.loads(settings_file.read_text(encoding="utf-8")) == saved


def test_build_initial_system_prompt_combines_backend_before_third_party():
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend goal",
        "backend_system_prompt_explain_merge_enabled": True,
    }

    prompt = openai_bridge.build_initial_system_prompt("Third party prompt", settings)

    assert prompt.startswith("[USER-DEFINED PERSONA & BEHAVIOR]\nBackend goal")
    assert "[STRICT TOOL & SYNTAX DEFINITIONS]\nThird party prompt" in prompt
    assert "[CRITICAL MERGE INSTRUCTIONS]" in prompt
    assert "Your persona must NEVER break or alter the required XML tool formatting." in prompt


def test_build_initial_system_prompt_omits_disabled_backend_prompt():
    settings = {
        "backend_system_prompt_enabled": False,
        "backend_system_prompt": "Backend goal",
    }

    prompt = openai_bridge.build_initial_system_prompt("Third party prompt", settings)

    assert "Backend goal" not in prompt
    assert prompt == "[STRICT TOOL & SYNTAX DEFINITIONS]\nThird party prompt"


# ---------------------------------------------------------------------------
# Regression tests for Bug Fix: second_turn + backend restart / disabled guard
# ---------------------------------------------------------------------------

def test_second_turn_does_not_inject_backend_prompt_on_new_tab_with_msg_count_2():
    """
    Regression: backend restart at turn 2 → is_new_tab=True AND user_msg_count=2.
    With second_turn_enabled=True, the old code would inject the backend prompt
    on this recovery turn because (True and 2==2) evaluated to True.
    After fix: not is_new_tab guard prevents this; only 3rd-party prompt is added.
    """
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend persona",
        "backend_system_prompt_second_turn_enabled": True,
        "backend_system_prompt_explain_merge_enabled": False,
    }

    # Simulates backend restart: is_new_tab=True but Cline already sent 2 messages.
    prompt = openai_bridge.build_initial_system_prompt(
        "3rd party system",
        settings,
        is_new_tab=True,
        user_msg_count=2,
    )

    # Backend prompt must NOT be injected when is_new_tab=True (recovery turn)
    assert "Backend persona" not in prompt
    # 3rd-party prompt IS injected because is_new_tab=True
    assert "[STRICT TOOL & SYNTAX DEFINITIONS]\n3rd party system" in prompt


def test_second_turn_injects_backend_prompt_on_established_tab_turn_2():
    """
    Happy path: is_new_tab=False (tab already initiated) AND user_msg_count=2.
    Backend prompt must be injected.
    """
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend persona",
        "backend_system_prompt_second_turn_enabled": True,
        "backend_system_prompt_explain_merge_enabled": False,
    }

    prompt = openai_bridge.build_initial_system_prompt(
        "3rd party system",
        settings,
        is_new_tab=False,
        user_msg_count=2,
    )

    assert "Backend persona" in prompt
    # 3rd-party is NOT re-injected (is_new_tab=False)
    assert "3rd party system" not in prompt


def test_second_turn_does_not_inject_backend_prompt_on_first_established_tab_turn():
    """
    Happy path: second_turn=True, is_new_tab=False, user_msg_count=1 (turn 3+).
    Backend prompt must NOT be injected.
    """
    settings = {
        "backend_system_prompt_enabled": True,
        "backend_system_prompt": "Backend persona",
        "backend_system_prompt_second_turn_enabled": True,
    }

    prompt = openai_bridge.build_initial_system_prompt(
        "",
        settings,
        is_new_tab=False,
        user_msg_count=3,
    )

    assert "Backend persona" not in prompt
    assert prompt == ""


def test_disabled_backend_prompt_is_never_injected_even_with_second_turn():
    """
    Regression: when backend_system_prompt_enabled=False but second_turn=True,
    the backend prompt must never appear in the output regardless of turn number.
    """
    settings = {
        "backend_system_prompt_enabled": False,
        "backend_system_prompt": "Secret persona",
        "backend_system_prompt_second_turn_enabled": True,
    }

    for user_msg_count in [1, 2, 3]:
        for is_new_tab in [True, False]:
            prompt = openai_bridge.build_initial_system_prompt(
                "3rd party",
                settings,
                is_new_tab=is_new_tab,
                user_msg_count=user_msg_count,
            )
            assert "Secret persona" not in prompt, (
                f"Backend prompt leaked: is_new_tab={is_new_tab}, user_msg_count={user_msg_count}"
            )


@pytest.mark.asyncio
async def test_get_target_tab_id_uses_idle_bridge_worker_only(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 10,
                        "role": "worker-subagent",
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    },
                    {
                        "tab_id": 11,
                        "role": openai_bridge.BRIDGE_WORKER_ROLE,
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    },
                ]
            }

    class Client:
        async def get(self, path, headers=None):
            assert path == "/swarm/workers"
            return Response()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    openai_bridge.cached_tab_id = 1048745138

    assert await openai_bridge.get_target_tab_id(Client()) == 11


@pytest.mark.asyncio
async def test_get_target_tab_id_provisions_when_only_foreign_workers_exist(monkeypatch):
    calls = []

    class WorkersResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "workers": [
                    {
                        "tab_id": 10,
                        "role": "worker-subagent",
                        "status": "idle",
                        "current_task_payload": None,
                        "current_mission": None,
                    }
                ]
            }

    class ProvisionResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"tab_id": 12}

    class Client:
        async def get(self, path, headers=None):
            calls.append(("GET", path, None))
            return WorkersResponse()

        async def post(self, path, json=None, headers=None, timeout=None):
            calls.append(("POST", path, json))
            return ProvisionResponse()

    monkeypatch.setattr(openai_bridge, "get_app_token", lambda: "token")
    monkeypatch.setattr(
        openai_bridge,
        "get_bridge_settings",
        lambda: {"auto_provision_on_missing": True, "preferred_provider": "deepseek"},
    )
    openai_bridge.cached_tab_id = 1048745138

    assert await openai_bridge.get_target_tab_id(Client()) == 12
    assert calls[-1] == (
        "POST",
        "/swarm/tabs/provision",
        {
            "role": openai_bridge.BRIDGE_WORKER_ROLE,
            "enable_stream_sync": False,
            "provider": "deepseek",
        },
    )
