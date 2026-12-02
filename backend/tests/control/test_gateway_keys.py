"""add-shared-control-plane tasks 2.3 and 2.4: external policy fallbacks get their own gateway group and key scope;
virtual keys carry the agent's identity, and existing keys are brought up to date idempotently."""

from __future__ import annotations

from app.core.gateway_sync import (
    agent_gateway_group_names,
    mint_virtual_key,
    sync_agent_model_groups,
    update_key_metadata,
)
from tests.control.helpers import external_agent
from tests.test_gateway_sync import _MockGateway, _patch_gateway, _settings


def test_an_external_policy_fallback_gets_its_own_group_and_key_scope(session, monkeypatch):
    gw = _MockGateway()
    _patch_gateway(monkeypatch, gw)
    agent = external_agent(session, "ext-chat", declared={"default": "qwen3:8b"},
                           fallbacks={"default": "qwen2.5:0.5b"})
    results = sync_agent_model_groups(session, agent, _settings())
    assert results["default"]["status"] == "ok" and results["default__policy"]["status"] == "ok"
    groups = {m["model_name"]: m["litellm_params"]["model"] for m in gw.db_models.values()}
    assert groups == {"ext-chat__default": "ollama_chat/qwen3:8b", "ext-chat__default__policy": "ollama_chat/qwen2.5:0.5b"}
    assert set(agent_gateway_group_names(session, agent)) == set(groups)
    assert mint_virtual_key(session, agent, _settings()).status == "ok"
    [minted] = gw.keys.values()
    assert set(minted["models"]) == set(groups)
    # clearing the fallback removes its group
    previous = {"default": "qwen3:8b", "default__policy": "qwen2.5:0.5b"}
    agent.policy_fallbacks = {}
    results = sync_agent_model_groups(session, agent, _settings(), previous_declared_models=previous)
    assert {m["model_name"] for m in gw.db_models.values()} == {"ext-chat__default"}


def test_keys_carry_the_agents_identity_and_existing_keys_are_updated_once(session, monkeypatch):
    gw = _MockGateway()
    _patch_gateway(monkeypatch, gw)
    ext = external_agent(session, "ext-chat")
    hosted = external_agent(session, "hosted-chat")
    hosted.runtime = "hosted"
    session.flush()
    mint_virtual_key(session, ext, _settings())
    [key] = gw.keys.values()
    assert key["metadata"] == {"agent_id": ext.id, "agent_slug": "ext-chat", "runtime": "external"}
    # a key minted before the control plane (no metadata), and one with stale metadata
    gw.keys["hash-old"] = {"key_alias": "hosted-chat", "models": [], "metadata": {"team": "a"}}
    first = update_key_metadata(session, _settings())
    assert first["updated"] == ["hosted-chat"] and first["unchanged"] == ["ext-chat"] and not first["errors"]
    assert gw.keys["hash-old"]["metadata"] == {"team": "a", "agent_id": hosted.id, "agent_slug": "hosted-chat",
                                               "runtime": "hosted"}
    second = update_key_metadata(session, _settings())
    assert second["updated"] == [] and sorted(second["unchanged"]) == ["ext-chat", "hosted-chat"]


def test_the_job_reports_agents_without_a_key(session, monkeypatch):
    gw = _MockGateway()
    _patch_gateway(monkeypatch, gw)
    external_agent(session, "never-minted")
    assert update_key_metadata(session, _settings())["missing"] == ["never-minted"]
