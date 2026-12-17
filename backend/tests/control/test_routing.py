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

SPORTS = {"spam": {"label": "ham", "confidence": 0.97}, "label": {"label": "sports", "confidence": 0.9}}
MODELS = {"classification": "@classifier_model/classifier_model", "routing": "qwen3:8b"}
PII = {"id": "pii-confidential", "type": "pii", "hooks": ["input"], "action": "classify", "classify_as": "confidential"}


def _gateway(intent: str = "qa"):
    from app.harness.catalog import prompts
    from tests.harness.fakes import tool_call

    def reply(body):
        tool = ((body.get("tool_choice") or {}).get("function") or {}).get("name")
        if tool == prompts.ROUTE_TOOL:
            return Reply("", model="ollama_chat/qwen3:8b", tool_calls=[tool_call(prompts.ROUTE_TOOL, {
                "intent": intent, "difficulty": 0.2, "confidence": {"difficulty": 0.9}})])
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


async def test_an_external_routers_routing_decision_is_checked_by_the_improvement_loop(session, world):
    """The route is recorded as a run of the router with the classifier's own answer, so the loop's labeller labels
    and compares it - and the turn's page shows its "Routing decision" - as for a hosted router."""
    from app.harness.improvement import compare, turn_view
    from app.harness.improvement.label import Label
    from app.harness.improvement.router import router_models
    from app.models import AgentSession, AgentTurn, HarnessImprovementConfig

    _, ext = world
    models = router_models(session, ext)
    assert models is not None and models.classifier == MODELS["classification"]
    assert models.classifier_endpoint == "http://classifier.local" and models.spec.driver.rules.catalog == "tasks"

    text = "Who won the 2022 World Cup?"
    await route_external(session, ext, text, settings=settings(), turn="t1", session_id="s1",
                         gateway_transport=_gateway().transport, classifier_transport=classifier_transport(SPORTS))
    run = session.query(HarnessRun).filter_by(agent_id=ext.id).one()
    assert (run.turn_external_id, run.traffic, run.status, run.parent_run_id) == ("t1", "live", "ok", None)
    assert "classifier_signal" in run.routing_signal and run.routing_signal["decision"]["action"] == "handoff"
    assert run.input == ""  # the request text stays on the turn the router reports, never on the route

    # the router reports its turn; the loop, once enabled, labels the route
    sess = AgentSession(agent_id=ext.id, external_id="s1")
    session.add(sess)
    session.flush()
    turn = AgentTurn(agent_id=ext.id, session_id=sess.id, external_id="t1", status="ok", input=text)
    session.add(turn)
    cfg = HarnessImprovementConfig(agent_id=ext.id, enabled=True, schedule_days=7, audit_rate=0.0,
                                   max_classification="confidential", updated_by="t", labeller="gemma4:e4b")
    session.add(cfg)
    session.commit()
    assert turn_view.routing_check(session, turn)["state"] == "pending"

    asked = []

    async def label(t):
        asked.append(t)
        return Label(view={"intent": {"value": "qa", "confidence": 0.9}, "domain": {"value": "world", "confidence": 0.8}})

    out = await compare.collect(session, cfg, compare.Labeller(model="gemma4:e4b", allowed=lambda _: True, label=label))
    assert asked == [text] and out.labelled == 1, out
    check = turn_view.routing_check(session, turn)
    assert check["state"] == "checked" and check["labeller"] == "gemma4:e4b"
    domain = next(d for d in check["dimensions"] if d["dimension"] == "domain")
    # the classifier said sports, the labeller world: a review item, as for a hosted router
    assert (domain["classifier_value"], domain["labeller_value"], domain["outcome"], domain["status"]) == (
        "sports", "world", "disagreed", "open")


async def test_a_refused_route_is_recorded_as_a_refused_run(session, world):
    _, ext = world
    ext.declared_models = {**MODELS, "routing": "@nowhere/none"}  # not a group the gateway serves
    session.commit()
    gw = FakeGateway(lambda body: Reply("", status=404))
    with pytest.raises(RouteRejected):
        await route_external(session, ext, "hi", settings=settings(), turn="t9", gateway_transport=gw.transport,
                             classifier_transport=classifier_transport(SPORTS))
    run = session.query(HarnessRun).filter_by(agent_id=ext.id, turn_external_id="t9").one()
    assert run.status != "ok" and run.error


async def test_a_support_request_goes_to_the_routers_qa_agent_when_it_has_one(session, world):
    """The catalog sends `support` to kind `qa`, which falls back to the chatbot only for a router with no qa hand-off
    target of its own."""
    _, ext = world
    text = "My order has not arrived - where is it?"
    out = await route_external(session, ext, text, settings=settings(), gateway_transport=_gateway("support").transport,
                               classifier_transport=classifier_transport(SPORTS))
    assert (out.target_kind, out.target_agent) == ("chatbot", "chat-target")

    external_agent(session, "support-qa", kind="qa", declared={"default": "qwen3:8b"})
    ext.handoff_agent_names = ["chat-target", "reasoning-target", "support-qa"]
    session.commit()
    out = await route_external(session, ext, text, settings=settings(), gateway_transport=_gateway("support").transport,
                               classifier_transport=classifier_transport(SPORTS))
    assert (out.target_kind, out.target_agent) == ("qa", "support-qa")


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


async def test_a_pattern_guard_in_the_routers_revision_refuses_a_route_before_any_model(session, world):
    """add-external-agent-policy-specs: the router's `input` policies apply before classification."""
    from app.control import governance_spec as gs

    _, ext = world
    gs.create_active(session, ext, gs.from_agent(ext), actor="t", note="t")
    guard = {"id": "codename", "type": "pattern_guard", "hooks": ["input"], "action": "deny",
             "config": {"patterns": ["project falcon"]}}
    rev, _ = gs.create_revision(session, ext, {**gs.from_agent(ext), "policies": [guard]}, actor="ops")
    gs.stage(session, ext, rev.number, actor="ops")
    gs.promote(session, ext, rev.number, actor="ops")
    session.commit()
    gw = _gateway()
    with pytest.raises(RouteRejected) as exc:
        await route_external(session, ext, "Tell me about Project Falcon", settings=settings(), turn="tf",
                             gateway_transport=gw.transport, classifier_transport=classifier_transport(SPORTS))
    assert exc.value.code == "route_denied" and "codename" in str(exc.value)
    assert gw.requests == []
    row = session.query(ControlDecision).filter_by(agent_id=ext.id, turn_external_id="tf").one()
    assert (row.kind, row.decision, row.code, row.governance_revision) == ("route", "deny", "policy", 2)
