"""`add-config-first-agent-harness` task 7.6 (gap fix): a revision's hosted-provider models need the agent's
data-sharing acknowledgment before they are staged, promoted or rolled back to - exactly like registration (spec
`agent-harness-governance`, "Activating a revision's models requires the agent's data-sharing acknowledgments")."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import repo
from app.main import create_app
from app.models import Agent, AgentSpecRevision
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, settings
from tests.test_gateway_sync import _MockGateway, _patch_gateway

ACTOR = {"X-Actor": "alice"}
AZURE = "@azure-main/gpt-5"


@pytest.fixture
def admin(monkeypatch):
    gw = _MockGateway()
    _patch_gateway(monkeypatch, gw)
    return gw


@pytest.fixture
def client(session, session_factory, admin):
    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ",
                         base_url="https://x.openai.azure.com", ack_at=None)
    repo.create_provider(session, kind="ollama", name="lab-ollama", key_env=None, base_url="http://lab:11434",
                         ack_at=None)
    session.commit()
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_gateway_transport=FakeGateway(lambda b: Reply("ok")).transport,
                     harness_classifier_transport=classifier_transport({}))
    with TestClient(app) as c:
        yield c


def _register(client):
    r = client.post("/api/harness/agents", json={"spec": specs.chatbot()}, headers=ACTOR)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _draft(client, aid, models, **over):
    r = client.post(f"/api/harness/agents/{aid}/revisions", json={"spec": specs.chatbot(models=models, **over)},
                    headers=ACTOR)
    assert r.status_code == 201, r.text  # a draft sends nothing anywhere, so it needs no acknowledgment
    return r.json()["number"]


def _status(session_factory, aid, number):
    with session_factory() as s:
        return s.scalar(select(AgentSpecRevision.status).where(
            AgentSpecRevision.agent_id == aid, AgentSpecRevision.number == number))


def _acks(session_factory, aid):
    with session_factory() as s:
        return dict(s.get(Agent, aid).provider_acks or {})


def test_staging_a_hosted_provider_model_without_acknowledgment_is_rejected(client, session_factory, admin):
    aid = _register(client)
    n = _draft(client, aid, {"default": AZURE})
    calls = len(admin.calls)
    r = client.post(f"/api/harness/agents/{aid}/revisions/{n}/stage", headers=ACTOR)
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "ack_required" and r.json()["detail"]["provider"] == "azure-main"
    assert _status(session_factory, aid, n) == "draft"
    assert len(admin.calls) == calls  # no candidate group synced, no key minted


def test_acknowledging_with_the_stage_request_records_and_audits_it(client, session_factory, admin):
    aid = _register(client)
    n = _draft(client, aid, {"default": AZURE})
    r = client.post(f"/api/harness/agents/{aid}/revisions/{n}/stage", json={"provider_acks": ["azure-main"]},
                    headers=ACTOR)
    assert r.status_code == 200 and r.json()["status"] == "staged", r.text
    assert "azure-main" in _acks(session_factory, aid)
    actions = [e["action"] for e in client.get("/api/harness/audit").json()]
    assert actions[:2] == ["revision.stage", "agent.provider_ack"]


def test_promoting_without_acknowledgment_is_rejected_and_nothing_changes(client, session_factory):
    aid = _register(client)
    n = _draft(client, aid, {"default": {"model": "qwen3:8b", "fallback": AZURE}})  # a fallback counts too
    r = client.post(f"/api/harness/agents/{aid}/revisions/{n}/promote", headers=ACTOR)
    assert r.status_code == 422 and r.json()["detail"]["provider"] == "azure-main"
    assert (_status(session_factory, aid, 1), _status(session_factory, aid, n)) == ("active", "draft")
    assert client.get(f"/api/agents/{aid}").json()["declared_models"] == {"default": "qwen3:8b"}
    r = client.post(f"/api/harness/agents/{aid}/revisions/{n}/promote", json={"provider_acks": ["azure-main"]},
                    headers=ACTOR)
    assert r.status_code == 200 and r.json()["status"] == "promoted", r.text


def test_a_tier_on_a_hosted_provider_needs_acknowledgment(client, session_factory):
    aid = _register(client)
    tiered = specs.tiered_slot(tiers={"low": "qwen2.5:0.5b", "medium": "qwen3:8b", "high": AZURE})
    n = _draft(client, aid, {"default": tiered})
    r = client.post(f"/api/harness/agents/{aid}/revisions/{n}/promote", headers=ACTOR)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ack_required"


def test_a_gated_promotion_is_rejected_before_its_gate_starts(client, session, session_factory):
    from app.schemas import CaseIn, SuiteIn

    repo.create_suite(session, SuiteIn(name="g", cases=[CaseIn(category="reasoning", prompt="2+2", expected="4")]))
    session.commit()
    aid = _register(client)
    n = _draft(client, aid, {"default": AZURE},
               governance={"eval_gate": {"suite": "g", "min_pass_rate": 0.5}})
    r = client.post(f"/api/harness/agents/{aid}/revisions/{n}/promote", headers=ACTOR)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "ack_required"
    assert _status(session_factory, aid, n) == "draft"
    with session_factory() as s:
        assert s.scalar(select(AgentSpecRevision.gate_result).where(
            AgentSpecRevision.agent_id == aid, AgentSpecRevision.number == n)) is None


def test_a_deferred_gate_promotion_still_checks(session, admin):
    """The gate promotes later, through `activate` - which checks again (e.g. a revision staged before this check
    existed)."""
    from app.harness import governance

    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ",
                         base_url="https://x.openai.azure.com", ack_at=None)
    agent = governance.register_hosted(session, specs.chatbot(), actor="t", settings=settings())["agent"]
    rev, _ = governance.create_revision(session, agent, specs.chatbot(models={"default": AZURE}), actor="t")
    rev.status = "staged"  # staged without the check, as before this fix
    session.flush()
    with pytest.raises(repo.AckRequired):
        governance.activate(session, agent, rev, actor="t", settings=settings())
    assert agent.declared_models == {"default": "qwen3:8b"}


def test_local_and_ollama_kind_providers_need_no_acknowledgment(client, session_factory):
    aid = _register(client)
    n = _draft(client, aid, {"default": "@lab-ollama/qwen3:8b"})
    r = client.post(f"/api/harness/agents/{aid}/revisions/{n}/promote", headers=ACTOR)
    assert r.status_code == 200 and r.json()["status"] == "promoted", r.text
    assert _acks(session_factory, aid) == {}


def test_rolling_back_to_an_acknowledged_revision_needs_nothing_more(client, session_factory):
    aid = _register(client)
    n = _draft(client, aid, {"default": AZURE})
    client.post(f"/api/harness/agents/{aid}/revisions/{n}/promote", json={"provider_acks": ["azure-main"]},
                headers=ACTOR)
    m = _draft(client, aid, {"default": "qwen3:8b"}, description="back to local")
    client.post(f"/api/harness/agents/{aid}/revisions/{m}/promote", headers=ACTOR)
    r = client.post(f"/api/harness/agents/{aid}/revisions/{n}/rollback", headers=ACTOR)
    assert r.status_code == 200 and r.json()["status"] == "rolled_back", r.text
