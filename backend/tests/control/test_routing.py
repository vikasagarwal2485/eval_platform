"""add-shared-control-plane task 4.1: external routers route through the shared task catalog (spec
`agent-control-plane`, "External routers route through the shared task catalog")."""

from __future__ import annotations

import pytest

from app import repo
from app.control.routing import RouteRejected, route_external
from app.control.service import CallContext, decide_external
from app.core.secrets import encrypt
from app.harness import org_policy
from app.models import ControlDecision, HarnessRun
from tests.control.helpers import external_agent
from tests.harness import specs
from tests.harness.fakes import SECRET, FakeGateway, Reply, classifier_transport, make_hosted, runtime, settings

SPORTS = {"spam": {"label": "ham", "confidence": 0.97}, "ag_news": {"label": "Sports", "confidence": 0.9}}
MODELS = {"classification": "@classifier_model/classifier_model", "routing": "qwen3:8b"}
PII = {"id": "pii-confidential", "type": "pii", "hooks": ["input"], "action": "classify", "classify_as": "confidential"}


def _gateway():
    from app.harness.catalog import prompts
    from tests.harness.fakes import tool_call

    def reply(body):
        tool = ((body.get("tool_choice") or {}).get("function") or {}).get("name")
        if tool == prompts.ROUTE_TOOL:
            return Reply("", model="ollama_chat/qwen3:8b", tool_calls=[tool_call(prompts.ROUTE_TOOL, {
                "intent": "qa", "difficulty": 0.2, "confidence": {"difficulty": 0.9}})])
        return Reply("the answer", model="ollama_chat/qwen3:8b")
    return FakeGateway(reply)


@pytest.fixture
def world(session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    org_policy.ensure_seeded(session)
    org_policy.update(session, {"policies": [PII]}, actor="ops")
    make_hosted(session, specs.chatbot("chat-target"))
    make_hosted(session, specs.pipeline("reasoning-target"))
    hosted = make_hosted(session, specs.catalog_router("hosted-router"))
    ext = external_agent(session, "ext-router", kind="router", declared=dict(MODELS))
    ext.handoff_agent_names = ["chat-target", "reasoning-target"]
    ext.control_key_enc = encrypt("sk-control", secret_key=SECRET)
    session.commit()
    return hosted, ext


async def test_an_external_router_gets_the_same_route_as_a_hosted_router(session, session_factory, world):
    hosted, ext = world
    text = "Who won the 2022 World Cup?"
    gw = _gateway()
    result = await runtime(session_factory, gw, classifier_transport=classifier_transport(SPORTS)).invoke(
        hosted.id, text)
    assert result.status == "ok", result.error
    with session_factory() as s:
        hosted_decision = s.get(HarnessRun, result.run_id).routing_signal["decision"]
        hosted_catalog = s.get(HarnessRun, result.run_id).routing_signal["catalog"]

    gw2 = _gateway()
    out = await route_external(session, ext, text, settings=settings(), turn="t1",
                               gateway_transport=gw2.transport, classifier_transport=classifier_transport(SPORTS))
    assert (out.action, out.target_kind, out.intent) == (hosted_decision["action"], hosted_decision["routed_kind"],
                                                         hosted_decision["intent"])
    assert out.target_agent == "chat-target" and out.catalog == hosted_catalog
    # the routing call went through the router's own group, with its control key, and is in the ledger
    assert [r["model"] for r in gw2.requests] == ["ext-router__routing"] and gw2.auth == ["Bearer sk-control"]
    rows = session.query(ControlDecision).filter_by(agent_id=ext.id).order_by(ControlDecision.id).all()
    assert [(r.kind, r.decision, r.group) for r in rows] == [
        ("model", "allow", "classification"), ("model", "allow", "routing"), ("route", "allow", rows[-1].group)]
    assert rows[-1].id == out.route_id and rows[-1].group == f"catalog:tasks@v{hosted_catalog['version']}"


async def test_the_child_inherits_the_routers_classification(session, world):
    _, ext = world
    out = await route_external(session, ext, "Who won? Mail me at jane@example.com", settings=settings(),
                               gateway_transport=_gateway().transport,
                               classifier_transport=classifier_transport(SPORTS))
    assert out.data_classification == "confidential"
    child = external_agent(session, "ext-chat", declared={"default": "qwen3:8b"})
    answer = decide_external(session, CallContext(
        agent_id=child.id, runtime="external", group="ext-chat__default",
        messages=[{"role": "user", "content": "Who won?"}], declared=out.data_classification))
    assert answer.classification == "confidential"
    row = session.get(ControlDecision, answer.decision_id)
    assert {"source": "caller", "level": "confidential"} in row.reasons["reasons"]


async def test_only_an_external_router_with_a_control_key_can_route(session, world):
    hosted, ext = world
    with pytest.raises(RouteRejected) as exc:
        await route_external(session, hosted, "hi", settings=settings())
    assert exc.value.code == "not_an_external_router"
    ext.control_key_enc = None
    with pytest.raises(RouteRejected) as exc:
        await route_external(session, ext, "hi", settings=settings())
    assert exc.value.code == "no_control_key"


def test_the_route_api_takes_the_routers_ingest_token(settings, file_session_factory):
    from tests.fakes import FakeOllama
    from tests.helpers import new_client

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        assert c.post("/api/control/v1/route", json={"text": "hi"}).status_code == 401
        r = c.post("/api/agents", json={"name": "chat", "kind": "chatbot", "declared_models": {"default": "qwen3:8b"}})
        token = r.json()["token"]
        r = c.post("/api/control/v1/route", json={"text": "hi"}, headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "not_an_external_router"
