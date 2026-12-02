"""add-pii-entity-detection task 5.2: the dry run reports what a proposed pii policy would reclassify - counts and
type names, never text."""

from __future__ import annotations

from datetime import timedelta

from app.harness.pii_dry_run import dry_run, format_report
from app.models import AgentSession, AgentTurn, utcnow
from tests.control.helpers import external_agent

INPUTS = [
    "I am Alberto and i got charged twice in last invoice ABC-202611",  # person
    "mail me at jane@example.com",                                     # email
    "ship to 221B Baker Street, London NW1 6XE",                       # address
    "how do I export a CSV?",                                          # nothing
]


def _turns(session, agent, inputs, *, age_days=0):
    sess = AgentSession(agent_id=agent.id, external_id=f"s-{agent.id}-{age_days}")
    session.add(sess)
    session.flush()
    for i, text in enumerate(inputs):
        session.add(AgentTurn(agent_id=agent.id, session_id=sess.id, external_id=f"t{age_days}-{i}", status="ok",
                              input=text, started_at=utcnow() - timedelta(days=age_days)))
    session.flush()


def test_the_dry_run_counts_by_agent_and_type(session):
    support = external_agent(session, "support-bot")
    other = external_agent(session, "quiet-bot")
    _turns(session, support, INPUTS)
    _turns(session, support, ["I am Bob"], age_days=30)  # outside the window
    _turns(session, other, ["what are your opening hours?"])

    report = dry_run(session, ["email", "person", "address"], days=7)
    assert (report["turns"], report["matched"], report["failed"]) == (5, 3, 0)
    [s, q] = report["agents"]
    assert (s["agent"], s["turns"], s["matched"]) == ("support-bot", 4, 3)
    assert s["by_type"] == {"address": 1, "email": 1, "person": 1}
    assert (q["agent"], q["matched"], q["by_type"]) == ("quiet-bot", 0, {})

    text = format_report(report)
    assert "3 of 5 turns would match" in text and "support-bot" in text and "person: 1" in text
    for value in ("Alberto", "jane@example.com", "Baker", "Bob", "CSV", "opening hours"):
        assert value not in text and value not in repr(report)


def test_the_current_types_alone_miss_the_name(session):
    support = external_agent(session, "support-bot")
    _turns(session, support, INPUTS[:1])
    assert dry_run(session, ["email", "phone", "card", "ip", "national_id"])["matched"] == 0
    assert dry_run(session, ["email", "phone", "card", "ip", "national_id", "person"])["matched"] == 1


def test_an_unchecked_turn_is_counted_as_failed(session, monkeypatch):
    from app.harness.policies import entities

    support = external_agent(session, "support-bot")
    _turns(session, support, ["x" * 200])
    monkeypatch.setenv("EVAL_PII_NER_MAX_CHARS", "100")
    report = dry_run(session, ["person"])
    assert report["failed"] == 1 and "could not be checked" in format_report(report)
    entities.reset()
