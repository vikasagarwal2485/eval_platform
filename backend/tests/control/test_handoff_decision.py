"""add-human-handoff-ledger tasks 2.1 and 2.2: every escalation is a control-plane decision, and the record never
holds conversation content (spec `human-handoff`)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.control import handoff
from app.control.classification import RequestClassification
from app.harness.org_policy import OrgBaseline
from app.harness.spec import Escalation
from app.models import ControlDecision, HumanHandoff
from tests.control.helpers import external_agent

ORG = OrgBaseline(human_handoff={"destinations": [
    {"id": "billing-support", "channel": "ticket", "max_classification": "confidential",
     "unredacted": ["person", "email"], "delivery": "helpdesk.create_ticket"},
    {"id": "callback", "channel": "phone", "max_classification": "internal", "unredacted": ["phone"],
     "delivery": "agent"},
]})
TEXT = ("Hi, I'm Priya Sharma (priya.sharma@example.com). I was charged twice on my card 4111 1111 1111 1111 for "
        "this month's invoice.")
CONFIDENTIAL = RequestClassification("confidential", [{"source": "policy", "policy": "pii-confidential",
                                                       "level": "confidential"}])


def _decide(session, agent, *, runtime="hosted", dest="billing-support", mode="harness", text=TEXT,
            escalation=None, classification=CONFIDENTIAL, org=ORG, **kw):
    esc = escalation if escalation is not None else Escalation(destinations=["billing-support", "callback"],
                                                               release=["person", "email", "card"])
    return handoff.decide_handoff(session, agent, runtime=runtime, destination_id=dest, reason="duplicate charge",
                                  text=text, escalation=esc, classification=classification, mode=mode,
                                  summary="Customer Priya Sharma reports a duplicate charge.", turn="t-1",
                                  session_id="s-1", trace_id="abc", org=org, **kw)


def _stored_text(session) -> str:
    """Everything the two rows hold, as text - for asserting that no value was stored."""
    rows = [*session.scalars(select(ControlDecision)), *session.scalars(select(HumanHandoff))]
    return json.dumps([{c.name: getattr(r, c.name) for c in r.__table__.columns} for r in rows], default=str)


def test_card_withheld_name_and_email_released(session):
    agent = external_agent(session, "support-router")
    out = _decide(session, agent)
    assert out.decision == "redact"
    assert out.released == ["email", "person"]
    assert out.withheld == [{"type": "card", "by": "destination"}]
    assert "[REDACTED_CARD]" in out.text and "4111" not in out.text
    assert "priya.sharma@example.com" in out.text and "Priya Sharma" in out.text
    row = session.get(HumanHandoff, out.id)
    assert row.found == {"card": 1, "email": 1, "person": 1} and row.delivery == "pending"
    assert row.delivered_by == "platform"
    decision = session.get(ControlDecision, out.decision_id)
    assert decision.kind == "handoff" and decision.group == "billing-support" and decision.provider == "ticket"
    assert {"type": "card", "released": False, "withheld_by": "destination", "count": 1} in decision.policies


def test_the_record_shows_types_not_values(session):
    _decide(session, external_agent(session, "support-router"))
    stored = _stored_text(session)
    for value in ("priya.sharma@example.com", "4111 1111 1111 1111", "Priya Sharma"):
        assert value not in stored
    assert "[REDACTED_PERSON]" in stored  # the summary is kept, redacted


def test_the_agent_allowance_narrows_the_release(session):
    out = _decide(session, external_agent(session, "a"),
                  escalation=Escalation(destinations=["billing-support"], release=["email"]))
    assert out.released == ["email"]
    assert {"type": "person", "by": "agent"} in out.withheld


def test_an_org_withhold_wins_over_both_allowances(session):
    org = ORG.model_copy(deep=True)
    org.human_handoff.withhold = ["email"]
    out = _decide(session, external_agent(session, "a"), org=org)
    assert out.released == ["person"] and {"type": "email", "by": "org"} in out.withheld


def test_classification_above_the_ceiling_is_denied(session):
    out = _decide(session, external_agent(session, "a"), classification=RequestClassification("restricted"))
    assert out.denied and out.code == "classification_above_destination" and out.text is None
    assert session.get(HumanHandoff, out.id).delivery == "denied"


@pytest.mark.parametrize(("dest", "escalation", "code"), [
    ("legal-desk", None, "unknown_destination"),
    ("callback", Escalation(destinations=["billing-support"]), "destination_not_allowed"),
])
def test_unknown_or_unlisted_destinations_are_denied(session, dest, escalation, code):
    out = _decide(session, external_agent(session, "a"), dest=dest, escalation=escalation,
                  classification=RequestClassification("internal"))
    assert out.denied and out.code == code


def test_a_hosted_agent_cannot_use_an_agent_delivered_destination(session):
    out = _decide(session, external_agent(session, "a"), dest="callback",
                  classification=RequestClassification("internal"))
    assert out.denied and out.code == "no_platform_delivery"


def test_an_external_agent_may_use_an_agent_delivered_destination(session):
    out = _decide(session, external_agent(session, "a"), runtime="external", mode="enforce", dest="callback",
                  text="Please call me on +1 415 555 0134", classification=RequestClassification("internal"),
                  escalation=Escalation(destinations=["callback"], release=["phone"]))
    assert out.decision == "allow" and out.released == ["phone"]
    assert session.get(HumanHandoff, out.id).delivered_by == "agent"


def test_monitor_mode_records_what_would_have_been_withheld(session):
    out = _decide(session, external_agent(session, "a", mode="monitor"), runtime="external", mode="monitor")
    assert out.decision == "allow" and out.would_decision == "redact"
    assert out.withheld == [{"type": "card", "by": "destination"}]
    assert "4111 1111 1111 1111" in out.text  # proceeds as requested
    assert session.get(ControlDecision, out.decision_id).would_decision == "redact"


def test_a_paused_agent_is_refused(session):
    agent = external_agent(session, "a")
    agent.status = "paused"
    assert _decide(session, agent).code == "agent_paused"


def test_it_fails_closed_when_the_baseline_cannot_be_read(session, monkeypatch):
    def boom(_session):
        raise RuntimeError("db down")

    monkeypatch.setattr("app.harness.org_policy.current", boom)
    out = _decide(session, external_agent(session, "a"), org=None)
    assert out.denied and out.code == "control_plane_unavailable" and out.id is None and out.text is None


def test_a_monitored_agent_proceeds_when_the_baseline_cannot_be_read(session, monkeypatch):
    def boom(_session):
        raise RuntimeError("db down")

    monkeypatch.setattr("app.harness.org_policy.current", boom)
    out = _decide(session, external_agent(session, "a", mode="monitor"), runtime="external", mode="monitor",
                  org=None)
    assert out.decision == "allow" and out.text == TEXT


def test_name_detection_failure_releases_nothing(session, monkeypatch):
    from app.harness.policies import entities

    def fail(*_a, **_k):
        raise entities.DetectionFailed("no model")

    monkeypatch.setattr(entities, "find", fail)
    out = _decide(session, external_agent(session, "a"))
    assert out.denied and out.code == "pii_detection_failed"
