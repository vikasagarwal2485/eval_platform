"""add-shared-control-plane task 3.1: the decision API the gateway guard calls (spec `agent-control-plane`)."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from app import repo
from app.harness import org_policy
from app.main import create_app
from app.models import ControlDecision
from tests.control.helpers import external_agent
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, make_hosted, runtime

LOCAL_ONLY_SENSITIVE = {"public": ["*"], "internal": ["*"], "confidential": ["local", "custom"],
                        "restricted": ["local", "custom"]}
PII = {"id": "pii-confidential", "type": "pii", "hooks": ["input"], "action": "classify", "classify_as": "confidential"}
TOKEN = {"Authorization": "Bearer svc-token"}
AZURE = "@azure-main/o3-mini"


@pytest.fixture
def setup(settings, session_factory):
    with session_factory() as s:
        repo.create_provider(s, kind="azure-openai", name="azure-main", key_env="AZ",
                             base_url="https://x.openai.azure.com", ack_at=None)
        org_policy.ensure_seeded(s)
        org_policy.update(s, {"allowed_providers": LOCAL_ONLY_SENSITIVE, "policies": [PII]}, actor="ops")
        s.commit()
    app = create_app(dataclasses.replace(settings, control_token="svc-token"), ollama=FakeOllama(),
                     session_factory=session_factory)
    with TestClient(app) as c:
        yield c


def _agent(session_factory, **kw):
    with session_factory() as s:
        a = external_agent(s, **kw)
        s.commit()
        return a.id, a.name


def _decide(c, agent_id, group, content, *, headers=None, runtime="external"):
    body = {"group": group, "messages": [{"role": "system", "content": "be brief"},
                                         {"role": "user", "content": content}],
            "key_metadata": {"agent_id": agent_id, "runtime": runtime} if agent_id is not None else {},
            "headers": headers or {}}
    r = c.post("/api/control/v1/decide", json=body, headers=TOKEN)
    assert r.status_code == 200, r.text
    return r.json()


def _row(session_factory, decision_id) -> ControlDecision:
    with session_factory() as s:
        return s.get(ControlDecision, decision_id)


def test_the_service_token_is_required(setup):
    assert setup.post("/api/control/v1/decide", json={"group": "x"}).status_code == 401
    assert setup.post("/api/control/v1/decide", json={"group": "x"},
                      headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_an_external_call_falls_back_locally(setup, session_factory):
    aid, name = _agent(session_factory, declared={"default": AZURE}, fallbacks={"default": "qwen3:8b"})
    out = _decide(setup, aid, f"{name}__default", "call me on +44 20 7946 0958")
    assert out["decision"] == "substitute" and out["group"] == f"{name}__default__policy"
    assert out["classification"] == "confidential"
    row = _row(session_factory, out["decision_id"])
    assert (row.decision, row.classification, row.model, row.mode) == ("substitute", "confidential", "qwen3:8b",
                                                                        "enforce")
    assert row.reasons["reasons"][-1] == {"source": "policy", "policy": "pii-confidential", "level": "confidential",
                                             "types": ["phone"]}
    assert row.policies[0]["decision"] == "substitute" and row.baseline_version == 2


def test_an_external_call_without_a_fallback_is_refused(setup, session_factory):
    aid, name = _agent(session_factory, declared={"default": AZURE})
    out = _decide(setup, aid, f"{name}__default", "my email is jane@example.com")
    assert out["decision"] == "deny" and out["group"] is None and out["messages"] is None
    assert out["code"] == "provider_not_allowed"
    assert "confidential" in out["reason"] and "no policy fallback" in out["reason"]
    assert _row(session_factory, out["decision_id"]).provider == "azure-main"


def test_an_ordinary_call_is_allowed_unchanged(setup, session_factory):
    aid, name = _agent(session_factory, declared={"default": AZURE})
    out = _decide(setup, aid, f"{name}__default", "what is the capital of Finland?")
    assert out["decision"] == "allow" and out["group"] == f"{name}__default"
    assert out["messages"][1]["content"] == "what is the capital of Finland?"
    assert out["classification"] == "internal"


def test_a_caller_can_only_make_a_call_stricter(setup, session_factory):
    aid, name = _agent(session_factory, declared={"default": "qwen3:8b"})
    looser = _decide(setup, aid, f"{name}__default", "hi", headers={"x-eval-data-classification": "public"})
    assert looser["classification"] == "internal"
    assert _row(session_factory, looser["decision_id"]).reasons["ignored"][0]["level"] == "public"
    stricter = _decide(setup, aid, f"{name}__default", "hi", headers={"X-Eval-Data-Classification": "restricted"})
    assert stricter["classification"] == "restricted" and stricter["decision"] == "allow"  # local is allowed


def test_a_redacting_policy_changes_what_the_provider_sees(setup, session_factory):
    with session_factory() as s:
        org_policy.update(s, {"allowed_providers": LOCAL_ONLY_SENSITIVE, "policies": [
            {"id": "pii-redact", "type": "pii", "hooks": ["pre_model"], "action": "redact",
             "config": {"types": ["card"]}}]}, actor="ops")
        s.commit()
    aid, name = _agent(session_factory, declared={"default": "qwen3:8b"})
    out = _decide(setup, aid, f"{name}__default", "my card is 4111 1111 1111 1111")
    assert out["decision"] == "redact" and "4111" not in out["messages"][1]["content"]
    assert _row(session_factory, out["decision_id"]).policies[0]["policy_id"] == "pii-redact"


def test_the_sixth_call_of_a_turn_is_refused(setup, session_factory):
    with session_factory() as s:
        org_policy.update(s, {"allowed_providers": LOCAL_ONLY_SENSITIVE, "budget_caps": {"max_llm_calls": 5}},
                          actor="ops")
        s.commit()
    aid, name = _agent(session_factory)
    turn = {"x-eval-turn-id": "t-1"}
    assert all(_decide(setup, aid, f"{name}__default", "hi", headers=turn)["decision"] == "allow" for _ in range(5))
    sixth = _decide(setup, aid, f"{name}__default", "hi", headers=turn)
    assert sixth["decision"] == "deny" and sixth["code"] == "budget_exceeded"
    usage = setup.post("/api/control/v1/usage", json={"decision_id": sixth["decision_id"] - 1, "tokens": 30,
                                                      "cost": 0.001}, headers=TOKEN)
    assert usage.status_code == 200 and _row(session_factory, sixth["decision_id"] - 1).tokens == 30


def test_a_monitored_agent_is_observed_not_blocked(setup, session_factory):
    with session_factory() as s:  # monitor applies only while the org floor allows it
        org_policy.update(s, {"allowed_providers": LOCAL_ONLY_SENSITIVE, "policies": [PII],
                              "min_external_enforcement": "monitor"}, actor="ops")
        s.commit()
    aid, name = _agent(session_factory, declared={"default": AZURE}, mode="monitor")
    out = _decide(setup, aid, f"{name}__default", "jane@example.com")
    assert out["decision"] == "allow" and out["group"] == f"{name}__default" and out["mode"] == "monitor"
    assert out["would_decision"] == "deny"
    row = _row(session_factory, out["decision_id"])
    assert (row.decision, row.would_decision, row.code) == ("allow", "deny", "provider_not_allowed")


def test_a_key_without_an_agent_is_refused(setup, session_factory):
    out = _decide(setup, None, "someone__default", "hi")
    assert out["decision"] == "deny" and out["code"] == "unmanaged_key"
    assert _row(session_factory, out["decision_id"]).runtime == "unknown"


def test_a_group_of_another_agent_is_refused(setup, session_factory):
    aid, _ = _agent(session_factory, name="mine")
    out = _decide(setup, aid, "theirs__default", "hi")
    assert out["decision"] == "deny" and out["code"] == "group_not_owned"


def test_decisions_are_listed_for_the_agent(setup, session_factory):
    aid, name = _agent(session_factory, declared={"default": AZURE})
    _decide(setup, aid, f"{name}__default", "hi")
    _decide(setup, aid, f"{name}__default", "jane@example.com")
    all_ = setup.get(f"/api/agents/{aid}/control/decisions").json()
    assert [d["decision"] for d in all_] == ["deny", "allow"]
    denied = setup.get(f"/api/agents/{aid}/control/decisions?decision=deny").json()
    assert len(denied) == 1 and denied[0]["reasons"]["level"] == "confidential"


async def test_a_confidential_request_gets_the_same_decision_from_either_runtime(session, session_factory):
    """Spec scenario: the hosted runtime and the gateway decision agree on classification, reasons and outcome."""
    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ",
                         base_url="https://x.openai.azure.com", ack_at=None)
    org_policy.ensure_seeded(session)
    org_policy.update(session, {"allowed_providers": LOCAL_ONLY_SENSITIVE, "policies": [PII]}, actor="ops")
    session.commit()
    hosted = make_hosted(session, specs.chatbot(models={"default": {"model": AZURE, "policy_fallback": "qwen3:8b"}}))
    gw = FakeGateway(lambda b: Reply("ok"))
    result = await runtime(session_factory, gw).invoke(hosted.id, "my email is jane@example.com")
    [h] = [d for d in result.decisions if d["policy_id"] == "org_allowed_providers"]

    from app.control.service import CallContext, decide_external

    ext = external_agent(session, "ext", declared={"default": AZURE}, fallbacks={"default": "qwen3:8b"})
    answer = decide_external(session, CallContext(agent_id=ext.id, runtime="external", group="ext__default",
                                                  messages=[{"role": "user", "content": "my email is jane@example.com"}]))
    row = session.get(ControlDecision, answer.decision_id)
    assert h["decision"] == answer.decision == "substitute"
    assert h["meta"]["classification"] == answer.classification == "confidential"
    assert h["meta"]["to_model"] == row.model == "qwen3:8b"
    assert all("azure-main" not in r["model"] for r in gw.requests)


async def test_a_hosted_agents_calls_are_in_the_same_ledger_marked_as_decided_by_the_harness(session, session_factory):
    org_policy.ensure_seeded(session)
    hosted = make_hosted(session, specs.chatbot(models={"default": "qwen3:8b"}))
    result = await runtime(session_factory, FakeGateway([Reply("hello")])).invoke(hosted.id, "hi")
    with session_factory() as s:
        [row] = s.query(ControlDecision).filter_by(agent_id=hosted.id).all()
        assert (row.runtime, row.mode, row.decision, row.kind) == ("hosted", "harness", "allow", "model")
        assert row.turn_external_id == result.turn_external_id and row.classification == "internal"



def test_an_agent_left_below_a_raised_floor_is_enforced(setup, session_factory):
    aid, name = _agent(session_factory, declared={"default": AZURE}, mode="monitor")  # the floor is `enforce`
    out = _decide(setup, aid, f"{name}__default", "jane@example.com")
    assert out["decision"] == "deny" and out["mode"] == "enforce"


async def test_a_name_and_an_email_give_the_same_types_from_either_runtime(session, session_factory):
    """add-pii-entity-detection task 3.4 (spec scenario "Hosted and external agree"): the same baseline and input give
    the same level, reasons and personal-data types in both runtimes' ledger rows - and neither stores a value."""
    names = {**PII, "config": {"types": ["email", "person"]}}
    org_policy.ensure_seeded(session)
    org_policy.update(session, {"allowed_providers": LOCAL_ONLY_SENSITIVE, "policies": [names]}, actor="ops")
    session.commit()
    text = "I am Alberto, reach me at alberto@x.com"
    hosted = make_hosted(session, specs.chatbot(models={"default": "qwen3:8b"}))
    result = await runtime(session_factory, FakeGateway(lambda b: Reply("ok"))).invoke(hosted.id, text)
    assert result.status == "ok", result.error

    from app.control.service import CallContext, decide_external

    ext = external_agent(session, "ext-names", declared={"default": "qwen3:8b"})
    answer = decide_external(session, CallContext(agent_id=ext.id, runtime="external", group="ext-names__default",
                                                  messages=[{"role": "user", "content": text}]))
    session.commit()
    assert answer.extra["classification_pii_types"] == "email,person"
    with session_factory() as s:
        [h] = s.query(ControlDecision).filter_by(agent_id=hosted.id).all()
        e = s.get(ControlDecision, answer.decision_id)
        for row in (h, e):
            assert row.classification == "confidential"
            assert row.reasons["reasons"] == [
                {"source": "agent", "level": "internal"},
                {"source": "policy", "policy": "pii-confidential", "level": "confidential", "types": ["email", "person"]}]
            assert "Alberto" not in repr((row.reasons, row.policies, row.reason))
            assert "alberto@" not in repr((row.reasons, row.policies, row.reason))
