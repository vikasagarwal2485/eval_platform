"""`add-tiered-model-routing` tasks 9.1-9.3: the tiered reference pattern - the default router and its tiered
chatbot / reasoning targets - validates, seeds idempotently (with or without Azure), and decides shape and tier
separately (spec `reference-tiered-agents`; design.md D11)."""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator
from sqlalchemy import select

from app import repo
from app.harness import seed as seed_mod
from app.harness.spec import AgentSpec
from app.harness.validate import validate_document
from app.models import Agent, AgentSpecRevision, HarnessRun
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, runtime, settings, tool_call
from tests.harness.test_model_tiers_spec import PRE_CHANGE_HASHES
from tests.test_gateway_sync import _MockGateway, _patch_gateway

TIERED = {"chatbot-tiered": "chatbot-tiered", "reasoning-tiered": "reasoning-tiered",
          "default-router": "default-router-agent"}
TOPIC = {"ag_news": {"label": "Sci/Tech", "confidence": 0.81}, "spam": {"label": "ham", "confidence": 0.93}}


def _seed(session, monkeypatch):
    _patch_gateway(monkeypatch, _MockGateway())
    created = seed_mod.seed(session, settings(), log=lambda *_: None)
    session.commit()
    return created


def _active_spec(session, name) -> AgentSpec:
    agent = session.scalar(select(Agent).where(Agent.name == name))
    rev = session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id,
                                                         AgentSpecRevision.status == "active"))
    return AgentSpec.model_validate(rev.spec)


# ------------------------------------------------------------------ 9.1 the reference specs
@pytest.mark.parametrize("file", sorted(TIERED))
def test_tiered_reference_specs_validate_against_the_published_schema(file):
    schema = json.loads((specs.ROOT / "harness" / "schema" / "agent-spec.v1.json").read_text())
    doc = specs.reference(file)
    assert not list(Draft202012Validator(schema).iter_errors(doc))
    assert validate_document(None, doc).ok
    assert doc["name"] == TIERED[file]


def test_the_default_router_rates_difficulty_and_targets_the_tiered_agents():
    # add-harness-task-catalog: it routes by the shared catalog, which always rates difficulty
    spec = AgentSpec.model_validate(specs.reference("default-router"))
    assert spec.driver.rules.catalog == "tasks"
    assert sorted(spec.driver.handoff_targets) == ["chatbot-tiered", "reasoning-tiered"]
    assert spec.models["routing"] == "gemma4:e4b" and spec.models["classification"] == "@classifier_model/classifier_model"
    chatbot = AgentSpec.model_validate(specs.reference("chatbot-tiered"))
    reasoning = AgentSpec.model_validate(specs.reference("reasoning-tiered"))
    assert chatbot.models["default"].tiers == {"low": "qwen2.5:0.5b", "medium": "qwen3:8b", "high": "gemma4:e4b"}
    assert reasoning.models["reasoning"].tiers == {"low": "qwen2.5:0.5b", "medium": "qwen3:8b", "high": "gemma4:e4b"}
    assert (reasoning.models["generation"], reasoning.models["classification"]) == ("qwen3:8b", "qwen2.5:0.5b")
    for target in (chatbot, reasoning):
        assert target.tiering.objective.quality_floor == 0.8 and target.tiering.objective.max_cost_per_turn_usd
        assert not any(ref.startswith("@") for ref in map(str, target.declared_models().values()))  # all local


# ------------------------------------------------------------------ 9.2 seeding
def test_seeding_registers_the_tiered_targets_as_declared_and_is_idempotent(session, monkeypatch):
    notes = []
    _patch_gateway(monkeypatch, _MockGateway())
    created = seed_mod.seed(session, settings(), log=notes.append)
    session.commit()
    assert created["agents"][-3:] == ["chatbot-tiered", "reasoning-tiered", "default-router-agent"]
    chatbot = _active_spec(session, "chatbot-tiered").models["default"]
    assert chatbot.ordered_tiers() == ["low", "medium", "high"] and chatbot.thresholds == [0.35, 0.75]
    reasoning = _active_spec(session, "reasoning-tiered")
    assert reasoning.models["reasoning"].ordered_tiers() == ["low", "medium", "high"]
    assert reasoning.models["reasoning"].thresholds == [0.3, 0.7] and reasoning.models["generation"] == "qwen3:8b"
    assert not any("left out" in n for n in notes)
    assert seed_mod.seed(session, settings(), log=lambda *_: None) == {"providers": [], "connectors": [], "agents": []}


def test_seeding_never_acknowledges_data_sharing(session, monkeypatch):
    repo.create_provider(session, kind="azure-openai", name="azure-openai", key_env="AZURE_KEY",
                         base_url="https://example.openai.azure.com", ack_at=None)
    session.commit()
    _seed(session, monkeypatch)
    for name in ("chatbot-tiered", "reasoning-tiered", "default-router-agent"):
        agent = session.scalar(select(Agent).where(Agent.name == name))
        assert "azure-openai" not in (agent.provider_acks or {})


def test_a_cloud_tier_is_added_by_revision_once_acknowledged(session, monkeypatch):
    from app.harness import governance

    repo.create_provider(session, kind="azure-openai", name="azure-openai", key_env="AZURE_KEY",
                         base_url="https://example.openai.azure.com", ack_at=None)
    session.commit()
    _seed(session, monkeypatch)
    agent = session.scalar(select(Agent).where(Agent.name == "chatbot-tiered"))
    agent.provider_acks = {**(agent.provider_acks or {}), "azure-openai": "2026-11-22T00:00:00Z"}
    session.flush()
    spec = specs.reference("chatbot-tiered")
    spec["models"]["default"]["tiers"]["high"] = "@azure-openai/o3-mini"
    rev, created = governance.create_revision(session, agent, spec, actor="ops")
    assert created and AgentSpec.model_validate(rev.spec).models["default"].tiers["high"] == "@azure-openai/o3-mini"


def test_the_six_existing_reference_agents_are_unchanged(session, monkeypatch):
    from app.harness.hashing import content_hash

    _seed(session, monkeypatch)
    names = {"chatbot": "chatbot-agent-hosted", "reasoning": "reasoning-agent-hosted",
             "classification": "ticket-classifier-hosted",
             "generation": "release-notes-writer-hosted", "qa": "help-center-qa-hosted"}
    for ref, name in names.items():
        assert content_hash(_active_spec(session, name).normalized()) == PRE_CHANGE_HASHES[ref]
    # the classifier router routes by the shared task catalog (routes.yaml is retired)
    router = _active_spec(session, "classifier-router-agent-hosted")
    assert router.driver.rules.catalog == "tasks" and not router.connectors


def test_without_cloud_tier_only_removes_that_providers_tiers():
    spec = {"models": {"a": {"tiers": {"low": "x:1", "medium": "y:1", "high": "@azure-openai/gpt-5"},
                             "default": "high", "thresholds": [0.3, 0.7]},
                       "b": {"tiers": {"low": "x:1", "high": {"model": "@azure-openai/gpt-5"}}, "default": "low",
                             "thresholds": [0.5]},
                       "c": "z:1"}}
    out, removed = seed_mod.without_cloud_tier(spec)
    assert out["models"]["a"] == {"tiers": {"low": "x:1", "medium": "y:1"}, "default": "medium", "thresholds": [0.3]}
    assert out["models"]["b"] == spec["models"]["b"]  # never below two tiers
    assert removed == ["models.a.tiers.high"] and spec["models"]["a"]["thresholds"] == [0.3, 0.7]


# ------------------------------------------------------------------ 9.3 shape and tier decided separately
async def test_shape_and_tier_are_decided_separately(session, session_factory, monkeypatch):
    _seed(session, monkeypatch)
    router = session.scalar(select(Agent).where(Agent.name == "default-router-agent"))

    def reply(body):
        group, text = body["model"], body["messages"][-1]["content"]
        if group == "default-router-agent__routing":  # the catalog's routing call (add-harness-task-catalog)
            hard = "17 * 23" in text
            return Reply("", model="ollama_chat/qwen3:8b", tool_calls=[tool_call("route_request", {
                "intent": "reasoning" if hard else "qa", "domain": "arithmetic" if hard else "world",
                "difficulty": 0.85 if hard else 0.1, "confidence": {"difficulty": 0.9}})])
        return Reply("Final answer: 391" if "verify" in group else "ok", model="ollama_chat/x")

    gw = FakeGateway(reply)
    rt = runtime(session_factory, gw, classifier_transport=classifier_transport(TOPIC))
    easy = await rt.invoke(router.id, "What is the capital of Finland?")
    hard = await rt.invoke(router.id, "What is 17 * 23? Show your working.")
    assert easy.status == "ok" and hard.status == "ok", (easy.error, hard.error)
    with session_factory() as s:
        easy_child = s.get(HarnessRun, easy.child_run_ids[0])
        hard_child = s.get(HarnessRun, hard.child_run_ids[0])
        names = {a.id: a.name for a in s.scalars(select(Agent))}
        assert names[easy_child.agent_id] == "chatbot-tiered" and easy_child.difficulty == 0.1
        assert names[hard_child.agent_id] == "reasoning-tiered" and hard_child.difficulty == 0.85
        assert [c["used"] for c in easy_child.tier_choices] == ["low"]
        # reasoning: plan and verify are tiered [0.3, 0.7] -> high (gemma4:e4b) at 0.85; solve (generation) is untiered
        assert [(c["slot"], c["used"]) for c in hard_child.tier_choices] == [("reasoning", "high"), ("reasoning", "high")]
    groups = [r["model"] for r in gw.requests]
    assert "chatbot-tiered__default__low" in groups and "reasoning-tiered__classification" in groups


# ------------------------------------------------------------------ 10.1 the README's tier examples
def test_the_readmes_tier_examples_validate():
    import re

    text = (specs.ROOT / "harness" / "README.md").read_text()
    section = text.split("## Tiered model routing", 1)[1].split("\n## ", 1)[0]
    blocks = [b for b in re.findall(r"```yaml\n(.*?)```", section, re.DOTALL) if "apiVersion: harness/v1" in b]
    assert blocks, "the tiered section has a full spec example"
    for block in blocks:
        report = validate_document(None, block)
        assert report.ok, report.as_dict()
        spec = report.spec
        assert spec.tiered_slots() and spec.tiering is not None


# ------------------------------------------------------------------ add-harness-task-catalog 9.1 / 9.2
def test_both_catalog_reference_routers_validate_and_differ_only_in_their_models():
    import yaml as _yaml

    schema = json.loads((specs.ROOT / "harness" / "schema" / "agent-spec.v1.json").read_text())
    local, llm = specs.reference("default-router"), specs.reference("default-router-llm")
    for doc in (local, llm):
        assert not list(Draft202012Validator(schema).iter_errors(doc))
        assert validate_document(None, doc).ok
    diff = {k for k in set(local) | set(llm) if local.get(k) != llm.get(k)}
    assert diff == {"name", "description", "models", "driver"}
    assert {k for k in local["driver"] | llm["driver"] if local["driver"].get(k) != llm["driver"].get(k)} == {
        "shadow_classifier"}
    # add-classification-aware-model-routing: each Azure slot names the local model to use when a request's data
    # classification may not reach Azure; the shadow is the local classifier, as a model reference
    assert llm["models"] == {
        "classification": {"model": "@azure-openai/o3-mini", "policy_fallback": "@classifier_model/classifier_model"},
        "routing": {"model": "@azure-openai/o3-mini", "policy_fallback": "gemma4:e4b"}}
    assert llm["driver"]["shadow_classifier"] == "@classifier_model/classifier_model"
    assert local["models"] == {"routing": "gemma4:e4b", "classification": "@classifier_model/classifier_model"}
    assert _yaml.safe_load((specs.REFERENCE_DIR / "default-router.yaml").read_text())["driver"]["rules"] == {
        "catalog": "tasks"}


def test_seeding_registers_the_catalog_router_and_the_catalog(session, monkeypatch):
    from app.harness.catalog.store import latest_row

    created = _seed(session, monkeypatch)
    assert "default-router-agent" in created["agents"] and latest_row(session, "tasks").version == 1
    spec = _active_spec(session, "default-router-agent")
    assert spec.driver.rules.catalog == "tasks" and spec.models["classification"] == "@classifier_model/classifier_model"
    assert validate_document(session, spec.normalized(), agent_name="default-router-agent").ok


def test_seeding_leaves_an_existing_default_router_alone(session, monkeypatch):
    old = specs.catalog_router("default-router-agent", targets=[])  # not the reference spec
    from tests.harness.fakes import make_hosted

    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    agent = make_hosted(session, old)
    before = [(r.number, r.spec_hash) for r in session.scalars(
        select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id))]
    _seed(session, monkeypatch)
    after = [(r.number, r.spec_hash) for r in session.scalars(
        select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id))]
    assert before == after and _active_spec(session, "default-router-agent").driver.handoff_targets == []
