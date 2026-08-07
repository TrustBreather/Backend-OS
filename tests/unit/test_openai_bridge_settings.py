import json

import pytest

import openai_bridge


def test_bridge_settings_default_includes_backend_prompt_fields(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(openai_bridge, "BRIDGE_SETTINGS_FILE", str(settings_file))

    settings = openai_bridge.get_bridge_settings()

    assert settings["inject_line_numbers"] is True
    assert settings["auto_provision_on_missing"] is False
    assert settings["backend_system_prompt_enabled"] is False
    assert settings["backend_system_prompt_second_turn_enabled"] is False
    assert settings["backend_system_prompt_explain_merge_enabled"] is True
    assert settings["backend_system_prompt"] == ""
    assert settings["preferred_provider"] == "deepseek"


def test_save_bridge_settings_sanitizes_backend_prompt_and_provider(tmp_path, monkeypatch):
    settings_file = tmp_path / "bridge_settings.json"
    monkeypatch.setattr(openai_bridge, "BRIDGE_SETTINGS_FILE", str(settings_file))

    saved = openai_bridge.save_bridge_settings({
        "backend_system_prompt_enabled": True,
        "backend_system_prompt_second_turn_enabled": True,
        "backend_system_prompt_explain_merge_enabled": False,
        "backend_system_prompt": "a" * (openai_bridge.MAX_BACKEND_SYSTEM_PROMPT_CHARS + 10),
        "preferred_provider": "../bad-provider",
    })

    assert saved["backend_system_prompt_enabled"] is True
    assert saved["backend_system_prompt_second_turn_enabled"] is True
    assert saved["backend_system_prompt_explain_merge_enabled"] is False
    assert len(saved["backend_system_prompt"]) == openai_bridge.MAX_BACKEND_SYSTEM_PROMPT_CHARS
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
