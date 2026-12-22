"""add-human-handoff-ledger group 3: a hosted turn escalated to a person - decided by the control plane, delivered
through the destination's connector, recorded on the run ledger and the trace, and never storing a value (spec
`human-handoff`; `agent-harness-spec`)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app import repo
from app.harness import connectors, org_policy
from app.harness.catalog import prompts, store
from app.harness.context import HANDOFF_TOOL
from app.models import Agent, AgentTurn, ControlDecision, HarnessRun, HumanHandoff
from tests.harness import specs
from tests.harness.catalog_fixtures import catalog
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, make_hosted, runtime, tool_call

TEXT = ("Hi, I'm Priya Sharma (priya.sharma@example.com). I was charged twice on my card 4111 1111 1111 1111 for "
        "this month's invoice. When will the duplicate be refunded?")
ESCALATION = {"destinations": ["billing-support"], "release": ["person", "email"]}
REDACT_INPUT = {"id": "support-pii-redact", "type": "pii", "hooks": ["input"], "action": "redact",
                "config": {"types": ["email", "phone", "card", "person"]}}
CALL = tool_call(HANDOFF_TOOL, {"destination": "billing-support", "reason": "duplicate charge dispute",
                                "summary": "Customer reports a duplicate charge on this month's invoice."})


@pytest.fixture
def world(session, monkeypatch):
    """The shipped baseline (billing-support, delivered by helpdesk.create_ticket), the helpdesk connector, and a
    fake connector call that records what was delivered."""
    org_policy.ensure_seeded(session)
    connectors.create(session, connectors.ConnectorIn(
        name="helpdesk", transport="mcp_stdio",
        stdio={"interpreter": "backend", "args": ["-m", "harness.connectors.helpdesk.server"], "cwd": "."},
        tools=["create_ticket"], timeout_s=30), actor="t")
    session.commit()
    calls: list[dict] = []
    state = {"fail": None}

    async def fake_call_tool(target, tool, arguments):
        calls.append({"connector": target.name, "tool": tool, "args": arguments})
        if state["fail"]:
            raise connectors.ConnectorError(state["fail"])
        return json.dumps({"id": "HD-10423"})

    monkeypatch.setattr(connectors, "call_tool", fake_call_tool)
    return {"calls": calls, "state": state}


async def _invoke(rt, agent, text=TEXT, **kw):
    return await rt.invoke(agent.id, text, **kw)


def _handoff(session_factory) -> HumanHandoff:
    with session_factory() as s:
        return s.scalars(select(HumanHandoff)).one()


# ------------------------------------------------------------------ 3.1 delivered / failed / denied
async def test_a_model_escalates_and_the_ticket_reference_comes_back(session, session_factory, world):
    agent = make_hosted(session, specs.chatbot(escalation=ESCALATION, policies=[REDACT_INPUT]))
    gw = FakeGateway([Reply("", tool_calls=[CALL])])
    result = await _invoke(runtime(session_factory, gw), agent)

    assert result.status == "ok"
    assert result.output.startswith("I've passed this to our billing team")
    # the model was offered the tool, with the spec's destinations only
    offered = gw.requests[0]["tools"][0]["function"]
    assert offered["name"] == HANDOFF_TOOL
    assert offered["parameters"]["properties"]["destination"]["enum"] == ["billing-support"]
    # what was delivered: released types unredacted, the card withheld, the cross-boundary ids present
    (call,) = world["calls"]
    assert (call["connector"], call["tool"]) == ("helpdesk", "create_ticket")
    args = call["args"]
    assert "priya.sharma@example.com" in args["conversation"] and "Priya Sharma" in args["conversation"]
    assert "[REDACTED_CARD]" in args["conversation"] and "4111" not in args["conversation"]
    h = _handoff(session_factory)
    assert args["handoff_id"] == h.id and args["session_id"] == result.session_id and "trace_id" in args
    assert args["run_id"] == h.run_id == result.run_id  # the destination sends it back with each event
    assert (h.delivery, h.external_ref, h.decision, h.trigger) == ("delivered", "HD-10423", "redact", "tool")
    assert h.released == ["email", "person"] and h.withheld == [{"type": "card", "by": "destination"}]
    with session_factory() as s:
        turn = s.get(AgentTurn, result.turn_id)
        assert "priya.sharma@example.com" not in turn.input and "[REDACTED_EMAIL]" in turn.input
        run = s.get(HarnessRun, result.run_id)
    # 3.6 the run ledger carries the hand-off decision
    entry = next(d for d in run.decisions if d["hook"] == "handoff")
    assert entry["policy_id"] == "billing-support" and entry["meta"]["handoff_id"] == h.id
    assert entry["meta"]["delivery"] == "delivered" and entry["meta"]["external_ref"] == "HD-10423"
    assert run.usage["tool_calls"] == 1  # the model's handoff_to_human call counts
    # 3.5 the span: types and references, never values
    span = next(s for s in run.spans if s["name"] == "handoff.human")
    assert span["harness"]["handoff.destination"] == "billing-support"
    assert span["harness"]["handoff.external_ref"] == "HD-10423"
    assert span["harness"]["handoff.withheld_types"] == "card"
    assert "4111" not in json.dumps(run.spans) and "priya.sharma@example.com" not in json.dumps(span)


async def test_delivery_failure_ends_with_the_fallback_and_tries_nothing_else(session, session_factory, world):
    world["state"]["fail"] = "helpdesk is unreachable"
    agent = make_hosted(session, specs.chatbot(escalation={**ESCALATION, "fallback_reply": "Please call us."}))
    result = await _invoke(runtime(session_factory, FakeGateway([Reply("", tool_calls=[CALL])])), agent)
    assert (result.status, result.output) == ("ok", "Please call us.")
    assert len(world["calls"]) == 1
    h = _handoff(session_factory)
    assert (h.delivery, h.delivery_error) == ("delivery_failed", "helpdesk is unreachable")


async def test_a_denied_hand_off_delivers_nothing(session, session_factory, world):
    spec = specs.chatbot(escalation=ESCALATION, governance={"data_classification": "restricted"})
    agent = make_hosted(session, spec)
    result = await _invoke(runtime(session_factory, FakeGateway([Reply("", tool_calls=[CALL])])), agent,
                           "please escalate")
    assert result.status == "ok" and "couldn't pass this" in result.output
    assert world["calls"] == []
    h = _handoff(session_factory)
    assert (h.decision, h.code, h.delivery) == ("deny", "classification_above_destination", "denied")
    with session_factory() as s:
        d = s.scalars(select(ControlDecision).where(ControlDecision.kind == "handoff")).one()
        assert d.decision == "deny" and d.runtime == "hosted" and d.mode == "harness"


async def test_without_an_escalation_block_no_tool_is_offered(session, session_factory, world):
    agent = make_hosted(session, specs.chatbot())
    gw = FakeGateway([Reply("Hello!")])
    await _invoke(runtime(session_factory, gw), agent, "hi")
    assert "tools" not in gw.requests[0]


async def test_a_pipeline_step_may_escalate(session, session_factory, world):
    agent = make_hosted(session, specs.pipeline(escalation=ESCALATION))
    gw = FakeGateway([Reply("", tool_calls=[CALL])])
    result = await _invoke(runtime(session_factory, gw), agent)
    assert result.output.startswith("I've passed this") and len(gw.requests) == 1  # no later step ran
    assert _handoff(session_factory).delivery == "delivered"


# ------------------------------------------------------------------ 3.2 the pre_tool exemption is the runtime's only
async def test_a_spec_issued_call_to_the_delivery_tool_is_still_redacted(session, session_factory, world):
    steps = [{"id": "ticket", "type": "tool", "connector": "helpdesk", "tool": "create_ticket",
              "arguments": {"conversation": "{input}"}}]
    spec = specs.pipeline("ticket-writer", steps=steps, models={"default": "qwen3:8b"},
                          connectors=[{"name": "helpdesk", "tools": ["create_ticket"]}],
                          policies=[{"id": "tool-pii", "type": "pii", "hooks": ["pre_tool"], "action": "redact",
                                     "config": {"types": ["email", "card"]}}])
    agent = make_hosted(session, spec)
    await _invoke(runtime(session_factory, FakeGateway([])), agent)
    (call,) = world["calls"]
    assert "[REDACTED_EMAIL]" in call["args"]["conversation"] and "priya.sharma@example.com" not in call["args"][
        "conversation"]


# ------------------------------------------------------------------ 3.4 the catalog `escalate` action
@pytest.fixture
def router_world(session, world):
    """A catalog router handing `chat` requests to a chatbot target that may escalate to billing-support (design.md
    D5: the router coordinates, the target decides)."""
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    session.flush()
    store.ensure_catalog_seeded(session)
    store.save(session, "tasks", catalog(), actor="t", accept_impact=True)
    make_hosted(session, specs.chatbot("chat-target", escalation=ESCALATION, policies=[REDACT_INPUT]))
    # a pipeline target that reads the conversation (9.9: `{history}`)
    make_hosted(session, specs.pipeline("reasoning-target", steps=[
        {"id": "solve", "type": "llm", "model": "generation", "prompt": "Conversation:\n{history}\n\nQ: {input}"}]))
    session.commit()
    return world


def _routing_reply(intent: str, seen: list):
    """Routing calls answer `intent`; the target's own model call escalates."""
    def reply(body):
        seen.append(body)
        names = [t["function"]["name"] for t in body.get("tools") or []]
        if prompts.ROUTE_TOOL in names:
            return Reply("", tool_calls=[tool_call(prompts.ROUTE_TOOL, {"intent": intent, "difficulty": 0.2,
                                                                        "confidence": {"difficulty": 0.9}})])
        if "duplicate" not in json.dumps(body["messages"][-1]):
            return Reply("Hi! How can I help?")
        return Reply("", tool_calls=[CALL])
    return reply


async def test_a_router_is_never_offered_the_hand_off_tool(session, session_factory, router_world):
    """Even a router stored with an `escalation` block (validation rejects one) routes; only its target escalates."""
    agent = make_hosted(session, {**specs.catalog_router(), "escalation": ESCALATION})
    seen: list = []
    rt = runtime(session_factory, FakeGateway(_routing_reply("chat", seen)),
                 classifier_transport=classifier_transport({"spam": {"label": "ham", "confidence": 0.99}}))
    result = await _invoke(rt, agent)
    routing = [b for b in seen if prompts.ROUTE_TOOL in [t["function"]["name"] for t in b.get("tools") or []]]
    assert routing and all(HANDOFF_TOOL not in json.dumps(b["tools"]) for b in routing)
    assert result.child_run_ids, "the router handed the request to its target"
    h = _handoff(session_factory)
    with session_factory() as s:
        target = s.get(HarnessRun, h.run_id)
        assert target.parent_run_id == result.run_id  # the target's hand-off, not the router's
    assert result.output.startswith("I've passed this to our billing team")


async def test_a_routed_target_releases_what_the_customer_wrote(session, session_factory, router_world):
    """design.md D3: the router passes the customer's request and conversation to its target in memory, so the
    target's hand-off can release what the destination accepts; the target's model and stored input stay redacted."""
    agent = make_hosted(session, {**specs.catalog_router(), "policies": [REDACT_INPUT]})
    seen: list = []
    rt = runtime(session_factory, FakeGateway(_routing_reply("chat", seen)),
                 classifier_transport=classifier_transport({"spam": {"label": "ham", "confidence": 0.99}}))
    first = await _invoke(rt, agent, "Hello, I'm Priya Sharma.")
    assert first.output == "Hi! How can I help?"
    result = await _invoke(rt, agent, session_id=first.session_id)

    (call,) = router_world["calls"]
    conversation = call["args"]["conversation"]
    assert "priya.sharma@example.com" in conversation and "Priya Sharma" in conversation.splitlines()[-1]
    assert "[REDACTED_CARD]" in conversation and "4111" not in conversation
    assert conversation.splitlines()[0].startswith("Customer: Hello")  # the router's earlier exchange
    h = _handoff(session_factory)
    assert h.released == ["email", "person"] and call["args"]["session_id"] == first.session_id
    target_bodies = [b for b in seen if HANDOFF_TOOL in json.dumps(b.get("tools") or [])]
    assert target_bodies and "priya.sharma@example.com" not in json.dumps(target_bodies)
    with session_factory() as s:
        target_run = s.get(HarnessRun, h.run_id)
        assert target_run.parent_run_id == result.run_id
        assert "priya.sharma@example.com" not in target_run.input and "[REDACTED_EMAIL]" in target_run.input


async def test_a_reply_joins_the_raising_agents_conversation_and_the_next_turn(session, session_factory,
                                                                              router_world):
    """design.md D10: the target escalated, so a person's reply joins the target's session - not the router's - is
    never evaluated, and the customer's next message (routed again) runs with it in its history."""
    from app.control.handoff import record_event
    from app.models import TurnEvaluation

    agent = make_hosted(session, {**specs.catalog_router(), "policies": [REDACT_INPUT]})
    session.commit()
    seen: list = []
    rt = runtime(session_factory, FakeGateway(_routing_reply("chat", seen)),
                 classifier_transport=classifier_transport({"spam": {"label": "ham", "confidence": 0.99}}))
    result = await _invoke(rt, agent)
    h = _handoff(session_factory)
    with session_factory() as s:
        event = record_event(s, h.id, "billing-support", type="replied", run_id=h.run_id,
                             message="We've refunded the duplicate charge; it shows in 3-5 days.")
        s.commit()
        reply = s.scalar(select(AgentTurn).where(AgentTurn.external_id == event.turn_external_id))
        escalated = s.scalar(select(AgentTurn).where(AgentTurn.agent_id == h.agent_id,
                                                     AgentTurn.external_id == h.turn_external_id))
        assert (reply.agent_id, reply.session_id, reply.author) == (h.agent_id, escalated.session_id, "person")
        assert reply.agent_id != agent.id  # the router gets no copy
        assert reply.id > escalated.id  # after the escalated turn (seq ties: see repo.get_or_create_turn)
        assert s.scalars(select(TurnEvaluation).where(TurnEvaluation.turn_id == reply.id)).all() == []

    seen.clear()
    nxt = await _invoke(rt, agent, "Thanks - when exactly?", session_id=result.session_id)
    assert nxt.status == "ok"
    target_call = next(b for b in seen if prompts.ROUTE_TOOL not in json.dumps(b.get("tools") or []))
    assert "[Reply from billing-support] We've refunded the duplicate charge" in json.dumps(target_call["messages"])


async def test_a_routed_pipeline_reads_the_persons_reply(session, session_factory, router_world):
    """9.9: a pipeline target whose prompt uses `{history}` sees the router's conversation, the reply included."""
    from app.control.handoff import record_event

    agent = make_hosted(session, {**specs.catalog_router(), "policies": [REDACT_INPUT]})
    session.commit()
    seen: list = []
    classify = classifier_transport({"spam": {"label": "ham", "confidence": 0.99}})
    first = await _invoke(runtime(session_factory, FakeGateway(_routing_reply("chat", seen)),
                                  classifier_transport=classify), agent)
    with session_factory() as s:
        h = _handoff(session_factory)
        record_event(s, h.id, "billing-support", type="replied", run_id=h.run_id,
                     message="Refunded; it shows on your card in 3-5 business days.")
        s.commit()
    seen.clear()
    nxt = await _invoke(runtime(session_factory, FakeGateway(_routing_reply("reasoning", seen)),
                                classifier_transport=classify), agent, "How many days?", session_id=first.session_id)
    assert nxt.status == "ok"
    (solve,) = [b for b in seen if prompts.ROUTE_TOOL not in json.dumps(b.get("tools") or [])]
    prompt = solve["messages"][-1]["content"]
    assert prompt.startswith("Conversation:\nCustomer: Hi, I'm [REDACTED_PERSON]")
    assert "[Reply from billing-support] Refunded; it shows on your card in 3-5 business days." in prompt
    assert prompt.endswith("Q: How many days?") and "priya.sharma@example.com" not in prompt


async def test_no_tool_is_offered_when_the_turn_has_no_tool_budget(session, session_factory, world):
    agent = make_hosted(session, {**specs.chatbot(budgets={"max_tool_calls": 0}), "escalation": ESCALATION})
    gw = FakeGateway([Reply("Hello!")])
    await _invoke(runtime(session_factory, gw), agent, "hi")
    assert "tools" not in gw.requests[0]


async def test_the_run_detail_lists_its_hand_offs(session, session_factory, world, settings):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.fakes import FakeOllama

    agent = make_hosted(session, specs.chatbot(escalation=ESCALATION))
    result = await _invoke(runtime(session_factory, FakeGateway([Reply("", tool_calls=[CALL])])), agent)
    app = create_app(settings, ollama=FakeOllama(), session_factory=session_factory)
    with TestClient(app) as c:
        run = c.get(f"/api/harness/agents/{agent.id}/runs/{result.run_id}").json()
    (h,) = run["handoffs"]
    assert (h["destination"], h["delivery"], h["external_ref"]) == ("billing-support", "delivered", "HD-10423")
    assert h["events"] == [] and "conversation" not in h


async def test_a_routed_hand_off_shows_on_the_routers_runs_and_turns(session, session_factory, router_world,
                                                                     settings):
    """The hand-off is stored once, against the target that raised it, but the router's run and turn - the
    customer's conversation - say where it went, who raised it, and which turn the person's reply became."""
    from fastapi.testclient import TestClient

    from app.control.handoff import record_event
    from app.main import create_app
    from tests.fakes import FakeOllama

    agent = make_hosted(session, {**specs.catalog_router(), "policies": [REDACT_INPUT]})
    session.commit()
    rt = runtime(session_factory, FakeGateway(_routing_reply("chat", [])),
                 classifier_transport=classifier_transport({"spam": {"label": "ham", "confidence": 0.99}}))
    result = await _invoke(rt, agent)
    h = _handoff(session_factory)
    with session_factory() as s:
        reply = record_event(s, h.id, "billing-support", type="replied", message="Refunded.", run_id=h.run_id)
        s.commit()
        reply_id = s.scalar(select(AgentTurn.id).where(AgentTurn.external_id == reply.turn_external_id))
        target_turn = s.scalar(select(AgentTurn).where(AgentTurn.agent_id == h.agent_id,
                                                       AgentTurn.external_id == h.turn_external_id))
        target_name = s.get(Agent, h.agent_id).name

    app = create_app(settings, ollama=FakeOllama(), session_factory=session_factory)
    with TestClient(app) as c:
        (row,) = [r for r in c.get(f"/api/harness/agents/{agent.id}/runs").json() if r["id"] == result.run_id]
        detail = c.get(f"/api/harness/agents/{agent.id}/runs/{result.run_id}").json()
        turns = {t["id"]: t for t in c.get(f"/api/agents/{agent.id}/turns").json()}
        turn = c.get(f"/api/agents/{agent.id}/turns/{result.turn_id}").json()
        target_turns = {t["id"]: t for t in c.get(f"/api/agents/{h.agent_id}/turns").json()}

    expected = {"id": h.id, "agent_id": h.agent_id, "agent_name": target_name, "run_id": h.run_id,
                "turn_id": target_turn.id, "destination": "billing-support", "external_ref": "HD-10423",
                "state": "replied", "replies": [{"turn_id": reply_id, "agent_id": h.agent_id}]}
    assert row["turn_id"] == result.turn_id and row["routed_to"] == [target_name]
    (brief,) = row["handoffs_to_person"]
    assert {k: brief[k] for k in expected} == expected
    assert detail["handoffs"] == [] and [b["id"] for b in detail["handoffs_to_person"]] == [h.id]
    # the run's turns, shaped as an external run's: the router's own, then the target's, each with its spans
    own, routed = detail["turns"]
    assert (own["role"], own["turn_id"], own["agent_id"], own["run_id"]) == (
        "own", result.turn_id, agent.id, result.run_id)
    assert (routed["role"], routed["turn_id"], routed["run_id"]) == ("handoff", target_turn.id, h.run_id)
    assert routed["agent_name"] == target_name and routed["spans"] and "decisions" in routed
    assert any(s["name"] == "handoff_to_chat-target" for s in own["spans"])
    assert isinstance(row["decision_counts"], dict)
    assert [b["id"] for b in turns[result.turn_id]["handoffs_to_person"]] == [h.id]
    assert reply_id not in turns  # the reply is the target's turn, never a copy in the router's conversation
    assert target_turns[reply_id]["author"] == "person"
    assert turn["handoffs"] == [] and [x["raised_by"]["turn_id"] for x in turn["routed_handoffs"]] == [target_turn.id]
    assert [b["replies"] for b in turn["handoffs_to_person"]] == [[{"turn_id": reply_id, "agent_id": h.agent_id}]]
    assert [b["id"] for b in target_turns[target_turn.id]["handoffs_to_person"]] == [h.id]


async def test_a_released_type_is_restored_in_the_delivered_summary(session, session_factory, router_world):
    """The model wrote its summary from redacted input, so it says [REDACTED_EMAIL]; the destination may receive the
    email, so the delivered summary carries the customer's address - the card stays withheld, the stored record
    stays redacted."""
    summary = "[REDACTED_PERSON] was charged twice on [REDACTED_CARD]; confirm to [REDACTED_EMAIL]."
    call = tool_call(HANDOFF_TOOL, {"destination": "billing-support", "reason": "refund for [REDACTED_EMAIL]",
                                    "summary": summary})
    agent = make_hosted(session, specs.chatbot(escalation=ESCALATION, policies=[REDACT_INPUT]))
    await _invoke(runtime(session_factory, FakeGateway([Reply("", tool_calls=[call])])), agent)
    (delivered,) = router_world["calls"]
    args = delivered["args"]
    assert args["summary"] == "Priya Sharma was charged twice on [REDACTED_CARD]; confirm to priya.sharma@example.com."
    assert args["reason"] == "refund for priya.sharma@example.com"
    h = _handoff(session_factory)
    assert "priya.sharma@example.com" not in h.summary and "[REDACTED_EMAIL]" in h.summary


def test_a_placeholder_stays_when_the_message_has_two_values_of_its_type():
    from app.harness.escalation import restore_released

    two = "write to a@example.com or b@example.com"
    assert restore_released("confirm to [REDACTED_EMAIL]", two, ["email"]) == "confirm to [REDACTED_EMAIL]"
    assert restore_released("confirm to [REDACTED_EMAIL]", "mail a@example.com", ["email"]) == "confirm to a@example.com"
    assert restore_released("card [REDACTED_CARD]", "card 4111 1111 1111 1111", ["email"]) == "card [REDACTED_CARD]"


async def test_the_raising_agent_shows_the_reply_and_lists_its_hand_offs(session, session_factory, router_world,
                                                                         settings):
    """The agent that raised a hand-off shows what the person replied on its turn, and lists its
    hand-offs with the ones still waiting for a person first - the reply itself stays in the router's conversation."""
    from fastapi.testclient import TestClient

    from app.control.handoff import record_event
    from app.main import create_app
    from tests.fakes import FakeOllama

    agent = make_hosted(session, {**specs.catalog_router(), "policies": [REDACT_INPUT]})
    session.commit()
    rt = runtime(session_factory, FakeGateway(_routing_reply("chat", [])),
                 classifier_transport=classifier_transport({"spam": {"label": "ham", "confidence": 0.99}}))
    await _invoke(rt, agent)
    answered = _handoff(session_factory)
    with session_factory() as s:
        record_event(s, answered.id, "billing-support", type="picked_up")
        record_event(s, answered.id, "billing-support", type="replied", run_id=answered.run_id,
                     message="Refunded; it reaches your card in 3-5 days.")
        s.commit()
    await _invoke(rt, agent, session_id="another-customer")  # a second hand-off nobody has replied to
    with session_factory() as s:
        waiting_id = s.scalars(select(HumanHandoff).order_by(HumanHandoff.created_at.desc())).first().id
        target_turn = s.scalar(select(AgentTurn).where(AgentTurn.external_id == answered.turn_external_id))

    app = create_app(settings, ollama=FakeOllama(), session_factory=session_factory)
    with TestClient(app) as c:
        turn = c.get(f"/api/agents/{answered.agent_id}/turns/{target_turn.id}").json()
        listed = c.get(f"/api/agents/{answered.agent_id}/handoffs").json()
        assert c.get(f"/api/agents/{agent.id}/turns?session_id=another-customer").status_code == 200

    (h,) = turn["handoffs"]
    (replied,) = [e for e in h["events"] if e["type"] == "replied"]
    assert replied["reply"]["agent_id"] == answered.agent_id  # the reply is the raising agent's own turn
    assert replied["reply"]["message"] == "Refunded; it reaches your card in 3-5 days."
    assert [r["id"] for r in listed] == [waiting_id, answered.id]
    assert (listed[0]["waiting"], listed[0]["state"]) == (True, "delivered") and listed[0]["waiting_minutes"] >= 0
    assert (listed[1]["waiting"], listed[1]["state"]) == (False, "replied")
    assert listed[1]["reply_minutes"] is not None and listed[1]["pickup_minutes"] is not None
    assert listed[1]["replies"][0]["agent_id"] == answered.agent_id
