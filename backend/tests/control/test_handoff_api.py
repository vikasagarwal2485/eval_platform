"""add-human-handoff-ledger: the hand-off APIs (spec `human-handoff`; `agent-control-plane`, "Every decision is
recorded and explainable")."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.control import handoff
from app.control.classification import RequestClassification
from app.harness import org_policy
from app.harness.spec import Escalation
from app.main import create_app
from tests.control.helpers import external_agent
from tests.fakes import FakeOllama

TEXT = "I'm Priya Sharma (priya.sharma@example.com); card 4111 1111 1111 1111 was charged twice."


@pytest.fixture
def client(settings, session_factory):
    with session_factory() as s:
        org_policy.ensure_seeded(s)  # the shipped baseline declares billing-support (unredacted: person, email)
        s.commit()
    app = create_app(settings, ollama=FakeOllama(), session_factory=session_factory)
    with TestClient(app) as c:
        yield c


def _handoff(session_factory, agent_id: int | None = None, **kw) -> tuple[int, str]:
    with session_factory() as s:
        agent = s.get(type(external_agent(s, "tmp")), agent_id) if agent_id else external_agent(s, "support-router")
        out = handoff.decide_handoff(
            s, agent, runtime="external", destination_id="billing-support", reason="duplicate charge", text=TEXT,
            escalation=Escalation(destinations=["billing-support"], release=["person", "email"]),
            classification=RequestClassification("confidential"), mode="enforce", turn="t-1", session_id="s-1",
            **kw)
        s.commit()
        return agent.id, out.id


def test_an_operator_answers_the_audit_question(client, session_factory):
    agent_id, handoff_id = _handoff(session_factory)
    rows = client.get(f"/api/agents/{agent_id}/control/decisions", params={"kind": "handoff"}).json()
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "handoff" and row["decision"] == "redact" and row["turn_id"] == "t-1"
    assert row["handoff"] == {"id": handoff_id, "destination": "billing-support", "channel": "ticket",
                              "released": ["email", "person"], "withheld": [{"type": "card", "by": "destination"}],
                              "delivery": "pending", "external_ref": None}
    assert client.get(f"/api/agents/{agent_id}/control/decisions", params={"kind": "model"}).json() == []


# ------------------------------------------------------------------ 4.1 / 4.2 external agents
def _register(client, **governance) -> tuple[int, dict]:
    from tests.control.helpers import promote_governance

    r = client.post("/api/agents", json={"name": "ext-router", "kind": "chatbot",
                                         "declared_models": {"default": "qwen3:8b"}})
    assert r.status_code == 201, r.text
    agent_id, token = r.json()["id"], r.json()["token"]
    if governance:
        assert promote_governance(client, agent_id, **governance).status_code == 200
    return agent_id, {"Authorization": f"Bearer {token}"}


ESC = {"escalation": {"destinations": ["billing-support"], "release": ["email"]}}


def test_an_external_agent_escalates(client, session_factory):
    agent_id, auth = _register(client, **ESC)
    r = client.post("/api/control/v1/handoff", headers=auth, json={
        "destination": "billing-support", "reason": "duplicate charge", "text": TEXT, "turn_id": "t-9",
        "session_id": "s-9"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["decision"] == "redact" and out["released"] == ["email"]
    assert {"type": "card", "by": "destination"} in out["withheld"]
    assert "[REDACTED_CARD]" in out["text"] and "priya.sharma@example.com" in out["text"]
    with session_factory() as s:
        from app.models import HumanHandoff

        h = s.get(HumanHandoff, out["handoff_id"])
        assert (h.runtime, h.delivered_by, h.trigger, h.revision) == ("external", "agent", "sdk", 2)
        # the confidential text raised the classification (org policy pii-confidential), within the ceiling
        assert h.classification == "confidential"


def test_the_agent_reports_the_ticket_reference(client):
    _, auth = _register(client, **ESC)
    out = client.post("/api/control/v1/handoff", headers=auth, json={
        "destination": "billing-support", "reason": "r", "text": "please help"}).json()
    r = client.post(f"/api/control/v1/handoffs/{out['handoff_id']}/reference", headers=auth,
                    json={"external_ref": "HD-10424"})
    assert r.status_code == 200 and (r.json()["delivery"], r.json()["external_ref"]) == ("reported", "HD-10424")


def test_another_agents_hand_off_cannot_be_reported(client, session_factory):
    _, auth = _register(client, **ESC)
    _, handoff_id = _handoff(session_factory)  # someone else's
    r = client.post(f"/api/control/v1/handoffs/{handoff_id}/reference", headers=auth, json={"external_ref": "x"})
    assert r.status_code == 404


def test_a_denied_hand_off_returns_no_text(client):
    _, auth = _register(client)  # no escalation block: the destination is not allowed
    r = client.post("/api/control/v1/handoff", headers=auth, json={
        "destination": "billing-support", "reason": "r", "text": TEXT})
    assert r.status_code == 403
    detail = r.json()["detail"]
    assert detail["code"] == "destination_not_allowed" and "text" not in detail and detail["handoff_id"]


def test_the_hand_off_api_needs_the_ingest_token(client):
    r = client.post("/api/control/v1/handoff", json={"destination": "billing-support", "reason": "r", "text": "x"})
    assert r.status_code == 401


# ------------------------------------------------------------------ 5.1 / 5.2 destination tokens and outcome events
def _rotate(client, destination="billing-support") -> dict:
    r = client.post(f"/api/harness/org-policy/destinations/{destination}/rotate-token")
    assert r.status_code == 200, r.text
    return r.json()


def test_a_destination_token_is_shown_once_and_audited(client, session_factory):
    first = _rotate(client)
    listed = {d["id"]: d for d in client.get("/api/harness/org-policy/destinations").json()}
    assert listed["billing-support"]["token"]["token_prefix"] == first["token_prefix"]
    assert first["token"] not in str(listed)
    second = _rotate(client)
    assert second["token"] != first["token"]
    with session_factory() as s:
        from sqlalchemy import select

        from app.models import HandoffDestinationToken, HarnessAuditEvent

        row = s.get(HandoffDestinationToken, "billing-support")
        assert first["token"] not in (row.token_hash, row.token_prefix)
        actions = list(s.scalars(select(HarnessAuditEvent.action).where(
            HarnessAuditEvent.target_type == "handoff_destination")))
        assert actions == ["handoff_destination.rotate_token"] * 2
    assert client.post("/api/harness/org-policy/destinations/nowhere/rotate-token").status_code == 404


def test_a_destination_reports_outcomes_on_its_own_hand_offs(client, session_factory):
    token = _rotate(client)["token"]
    _, handoff_id = _handoff(session_factory)
    auth = {"Authorization": f"Bearer {token}"}
    url = f"/api/control/v1/handoffs/{handoff_id}/events"
    assert client.post(url, json={"type": "picked_up"}).status_code == 401
    r = client.post(url, headers=auth, json={"type": "picked_up", "external_ref": "HD-77",
                                              "note": "Agent Jo called priya.sharma@example.com back"})
    assert r.status_code == 201, r.text
    assert "priya.sharma@example.com" not in r.json()["note"] and "[REDACTED_EMAIL]" in r.json()["note"]
    r = client.post(url, headers=auth, json={"type": "shared_onward", "recipient_category": "processor",
                                              "types": ["email"]})
    assert r.status_code == 201
    for bad in ({"type": "exploded"}, {"type": "shared_onward", "types": ["email"]},
                {"type": "resolved", "recipient_category": "processor"},
                {"type": "shared_onward", "recipient_category": "processor", "types": ["dna"]},
                {"type": "resolved", "note": "x" * 501}):
        assert client.post(url, headers=auth, json=bad).status_code == 422, bad
    with session_factory() as s:
        from app.models import HumanHandoff

        h = s.get(HumanHandoff, handoff_id)
        assert [e.type for e in h.events] == ["picked_up", "shared_onward"] and h.external_ref == "HD-77"


def test_another_destinations_token_cannot_report(client, session_factory):
    from app.control.handoff import record_event

    _, handoff_id = _handoff(session_factory)
    with session_factory() as s, pytest.raises(PermissionError):
        record_event(s, handoff_id, "legal-desk", type="resolved")


# ------------------------------------------------------------------ 9.4 a person's reply (design.md D10)
REPLY = "We've refunded the duplicate $49 to priya.sharma@example.com's card; it will show in 3-5 days."


def test_a_reply_joins_the_customers_conversation(client, session_factory):
    from sqlalchemy import select

    from app.models import AgentTurn, ControlDecision, HumanHandoff, TurnEvaluation

    token = _rotate(client)["token"]
    agent_id, handoff_id = _handoff(session_factory)
    r = client.post(f"/api/control/v1/handoffs/{handoff_id}/events", headers={"Authorization": f"Bearer {token}"},
                    json={"type": "replied", "message": REPLY})
    assert r.status_code == 201, r.text
    event = r.json()
    assert event["type"] == "replied" and event["note"] is None and event["reply_turn_id"]
    with session_factory() as s:
        turn = s.scalar(select(AgentTurn).where(AgentTurn.external_id == event["reply_turn_id"]))
        assert (turn.agent_id, turn.author, turn.status, turn.input) == (agent_id, "person", "ok", "")
        assert turn.session.external_id == "s-1"  # the hand-off's own conversation (an external agent)
        assert turn.output == REPLY  # this agent has no output policies: stored as written
        assert turn.governance_detail["handoff_id"] == handoff_id
        decision = s.scalar(select(ControlDecision).where(ControlDecision.kind == "handoff_reply"))
        assert (decision.agent_id, decision.group, decision.turn_external_id, decision.decision) == (
            agent_id, "billing-support", turn.external_id, "allow")
        assert s.scalars(select(TurnEvaluation).where(TurnEvaluation.turn_id == turn.id)).all() == []
        reply_id = turn.id
        stored = s.get(HumanHandoff, handoff_id).events[0]
        assert stored.turn_external_id == turn.external_id and stored.note is None  # no content on the event
    rows = client.get(f"/api/agents/{agent_id}/control/decisions", params={"kind": "handoff_reply"}).json()
    assert [row["kind"] for row in rows] == ["handoff_reply"]
    r = client.post(f"/api/agents/{agent_id}/turns/{reply_id}/evaluate", json={})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "turn_not_evaluable"


def test_a_reply_is_stored_through_the_agents_output_policies(client, session_factory):
    from sqlalchemy import select

    from app.models import AgentTurn, ControlDecision

    redact = {"id": "out-pii", "type": "pii", "hooks": ["output"], "action": "redact", "config": {"types": ["email"]}}
    agent_id, auth = _register(client, policies=[redact], **ESC)
    out = client.post("/api/control/v1/handoff", headers=auth, json={
        "destination": "billing-support", "reason": "r", "text": TEXT, "turn_id": "t-2", "session_id": "s-2"}).json()
    token = _rotate(client)["token"]
    r = client.post(f"/api/control/v1/handoffs/{out['handoff_id']}/events",
                    headers={"Authorization": f"Bearer {token}"}, json={"type": "replied", "message": REPLY})
    assert r.status_code == 201, r.text
    with session_factory() as s:
        turn = s.scalar(select(AgentTurn).where(AgentTurn.external_id == r.json()["reply_turn_id"]))
        assert "priya.sharma@example.com" not in turn.output and "[REDACTED_EMAIL]" in turn.output
        decision = s.scalar(select(ControlDecision).where(ControlDecision.kind == "handoff_reply"))
        assert decision.decision == "redact" and decision.policies[0]["types"] == ["email"]
        assert "priya" not in str(decision.policies)


def test_a_reply_to_a_refused_hand_off_is_rejected(client, session_factory):
    from sqlalchemy import func, select

    from app.models import AgentTurn

    _, auth = _register(client)  # no escalation block: the hand-off is refused
    denied = client.post("/api/control/v1/handoff", headers=auth, json={
        "destination": "billing-support", "reason": "r", "text": "x"}).json()["detail"]
    token = _rotate(client)["token"]
    url = f"/api/control/v1/handoffs/{denied['handoff_id']}/events"
    r = client.post(url, headers={"Authorization": f"Bearer {token}"}, json={"type": "replied", "message": "hi"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "handoff_denied"
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(AgentTurn).where(AgentTurn.author == "person")) == 0


def test_a_reply_needs_a_message_within_the_limit(client, session_factory):
    token = _rotate(client)["token"]
    _, handoff_id = _handoff(session_factory)
    url, auth = f"/api/control/v1/handoffs/{handoff_id}/events", {"Authorization": f"Bearer {token}"}
    for bad in ({"type": "replied"}, {"type": "replied", "message": "  "},
                {"type": "replied", "message": "x" * 4001}, {"type": "resolved", "message": "done"}):
        assert client.post(url, headers=auth, json=bad).status_code == 422, bad


def test_an_external_agent_reads_its_hand_off_and_the_reply(client, session_factory):
    """9.5: GET /api/control/v1/handoffs/{id} - own hand-offs only, with the person's replies."""
    _, auth = _register(client, **ESC)
    out = client.post("/api/control/v1/handoff", headers=auth, json={
        "destination": "billing-support", "reason": "r", "text": TEXT, "turn_id": "t-3", "session_id": "s-3"}).json()
    token = _rotate(client)["token"]
    client.post(f"/api/control/v1/handoffs/{out['handoff_id']}/events", headers={"Authorization": f"Bearer {token}"},
                json={"type": "replied", "message": "Refunded; it shows in 3-5 days."})
    r = client.get(f"/api/control/v1/handoffs/{out['handoff_id']}", headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [e["type"] for e in body["events"]] == ["replied"]
    assert [x["message"] for x in body["replies"]] == ["Refunded; it shows in 3-5 days."]
    assert body["replies"][0]["turn_id"] == body["events"][0]["reply_turn_id"]
    _, other = _handoff(session_factory)  # another agent's
    assert client.get(f"/api/control/v1/handoffs/{other}", headers=auth).status_code == 404
    assert client.get(f"/api/control/v1/handoffs/{out['handoff_id']}").status_code == 401


def test_a_reply_must_name_the_run_that_raised_the_hand_off(client, session_factory):
    """A hosted hand-off's payload carries its run id; a destination's reply must send the same one back, so a reply
    can only reach the run, agent and session that asked for it. Other events may send it, and must match."""
    token = _rotate(client)["token"]
    auth = {"Authorization": f"Bearer {token}"}
    _, handoff_id = _handoff(session_factory, run_id="run-0001")
    url = f"/api/control/v1/handoffs/{handoff_id}/events"
    r = client.post(url, headers=auth, json={"type": "replied", "message": REPLY})
    assert r.status_code == 422 and "run_id" in r.json()["detail"]["message"]
    r = client.post(url, headers=auth, json={"type": "replied", "message": REPLY, "run_id": "run-0002"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "run_mismatch"
    r = client.post(url, headers=auth, json={"type": "picked_up", "run_id": "run-0002"})
    assert r.status_code == 409
    assert client.post(url, headers=auth, json={"type": "picked_up"}).status_code == 201
    r = client.post(url, headers=auth, json={"type": "replied", "message": REPLY, "run_id": "run-0001"})
    assert r.status_code == 201, r.text
