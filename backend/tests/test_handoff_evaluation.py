"""add-human-handoff-ledger task 6.1: the `handoff_v1` judge - queued after the answer evaluation, with the same
evaluators, on a redacted view, stored apart (`target = handoff`) and never changing the answer's score."""
from __future__ import annotations

import asyncio
import json

import pytest

from app import repo
from app.core import handoff_eval
from app.core.eval_worker import EvaluationWorker
from app.core.model_discovery import ModelDiscovery
from app.models import HumanHandoff, TurnEvaluation, utcnow
from tests.fakes import FakeOllama, make_stream, make_tag
from tests.test_eval_worker import _agent, _closed_turn, _judge_reply, _StubRouter

SEEN: list[list[dict]] = []


def _responder(escalation=5, context=2):
    def responder(chat):
        messages = chat["body"]["messages"]
        system = messages[0]["content"] if messages and messages[0]["role"] == "system" else ""
        if "impartial reviewer" in system:
            SEEN.append(messages)
            names = [handoff_eval.ESCALATION, handoff_eval.CONTEXT]
            if handoff_eval.CONTEXT not in messages[1]["content"]:
                names = names[:1]
            scores = {handoff_eval.ESCALATION: {"score": escalation, "reason": "billing dispute belongs there"},
                      handoff_eval.CONTEXT: {"score": context, "reason": "the invoice number is missing"}}
            return json.dumps({"scores": {n: scores[n] for n in names}})
        return _judge_reply()

    return responder


@pytest.fixture
def world(session_factory, settings, eval_gateway):
    SEEN.clear()

    def build(*, decision="allow", code=None, **scores):
        fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], lambda *a: make_stream("ok"))
        eval_gateway.reply = _responder(**scores)
        worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake),
                                  **eval_gateway.worker_kwargs(settings))
        with session_factory() as s:
            agent = _agent(s, evaluators=["judge:1"], quiet_period_s=5)
            turn = _closed_turn(s, agent)
            s.add(HumanHandoff(
                id="h-eval", agent_id=agent.id, runtime="external", turn_external_id=turn.external_id,
                session_external_id="s1", traffic="live", destination="billing-support", channel="ticket",
                reason="duplicate charge dispute from priya.sharma@example.com", summary="customer has a billing issue",
                trigger="sdk", decision=decision, mode="enforce", code=code, classification="confidential",
                found={}, released=[], withheld=[], delivery="denied" if decision == "deny" else "reported",
                delivered_by="agent", created_at=utcnow()))
            ev = repo.maybe_queue_evaluation(s, agent, turn)
            s.commit()
            return worker, turn.id, ev.id

    return build


def _handoff_evals(session_factory, turn_id):
    with session_factory() as s:
        out = []
        for e in repo.list_turn_evaluations(s, turn_id, "handoff"):
            judged = [j.detail for j in repo.list_turn_judgements(s, e.id) if j.outcome == "judged"]
            out.append((e.status, e.value, judged[0] if judged else None, e.evaluators, e.skip_reason))
        return out


def test_a_good_escalation_with_a_thin_summary(session_factory, world):
    worker, turn_id, answer_id = world()
    asyncio.run(worker.tick())  # the answer...
    with session_factory() as s:
        answer = repo.get_evaluation(s, answer_id)
        answer_value = answer.value
        assert answer.status == "done" and repo.latest_turn_evaluation(s, turn_id).id == answer_id
    assert [e[0] for e in _handoff_evals(session_factory, turn_id)] == ["pending"]  # ...then the hand-off is queued
    asyncio.run(worker.tick())
    ((status, value, detail, evaluators, _),) = _handoff_evals(session_factory, turn_id)
    assert status == "done" and evaluators == ["judge:1"]
    assert detail["criteria"][handoff_eval.ESCALATION]["score"] == 5
    assert detail["criteria"][handoff_eval.CONTEXT]["score"] == 2
    assert "invoice" in detail["criteria"][handoff_eval.CONTEXT]["reason"]
    assert detail["prompt"] == "handoff_v1" and round(value, 4) == round((3.5 - 1) / 4, 4)
    with session_factory() as s:  # the answer's score is unchanged, and still the turn's latest evaluation
        assert repo.get_evaluation(s, answer_id).value == answer_value
        assert repo.latest_turn_evaluation(s, turn_id).id == answer_id
    (messages,) = SEEN
    prompt = messages[1]["content"]
    assert "priya.sharma@example.com" not in prompt and "[REDACTED_EMAIL]" in prompt
    assert "billing-support" in prompt and "customer has a billing issue" in prompt
    from app.harness.org_policy import current_baseline

    with session_factory() as s:
        assert current_baseline(s).destination("billing-support").description in prompt


def test_a_denied_hand_off_is_still_judged_without_context_sufficiency(session_factory, world):
    worker, turn_id, _ = world(decision="deny", code="classification_above_destination")
    asyncio.run(worker.tick())
    asyncio.run(worker.tick())
    ((status, value, detail, _, _),) = _handoff_evals(session_factory, turn_id)
    assert status == "done" and list(detail["criteria"]) == [handoff_eval.ESCALATION]
    assert detail["not_applicable"] == [handoff_eval.CONTEXT] and value == 1.0
    assert "refused" in SEEN[0][1]["content"]


def test_a_hand_off_whose_redaction_cannot_run_is_not_sent_to_a_judge(session_factory, world, monkeypatch):
    from app.harness.policies import entities

    worker, turn_id, _ = world()
    asyncio.run(worker.tick())

    def broken(*a, **kw):
        raise entities.DetectionFailed("model unavailable")

    monkeypatch.setattr(entities, "find", broken)
    asyncio.run(worker.tick())
    ((status, _, _, _, reason),) = _handoff_evals(session_factory, turn_id)
    assert (status, reason) == ("skipped", "pii_detection_failed") and SEEN == []


def test_a_turn_without_a_hand_off_gets_no_hand_off_evaluation(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], lambda *a: make_stream("ok"))
    eval_gateway.reply = _responder()
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake),
                              **eval_gateway.worker_kwargs(settings))
    with session_factory() as s:
        agent = _agent(s, evaluators=["judge:1"], quiet_period_s=5)
        turn = _closed_turn(s, agent)
        repo.maybe_queue_evaluation(s, agent, turn)
        s.commit()
        turn_id = turn.id
    asyncio.run(worker.tick())
    with session_factory() as s:
        from sqlalchemy import select

        assert s.scalars(select(TurnEvaluation.target).where(TurnEvaluation.turn_id == turn_id)).all() == ["answer"]


# ------------------------------------------------------------------ 6.2 hand-off metrics on the Quality tab
def test_the_quality_tab_shows_hand_off_metrics(settings, file_session_factory):
    """The spec's fixture: 40 turns in the last 24 hours, 4 escalated, 3 picked up within a median of 6 minutes and
    1 with `info_requested` -> a 10% hand-off rate, a 6-minute median pick-up and info requested on 25%."""
    from datetime import timedelta

    from app.models import HumanHandoffEvent
    from tests.fakes import FakeOllama
    from tests.helpers import new_client

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        with file_session_factory() as s:
            agent = _agent(s, evaluators=["judge:1"])
            turns = [_closed_turn(s, agent, ext=f"t{i}", quiet_seconds=600) for i in range(40)]
            now = utcnow()
            for i, minutes in enumerate((4, 6, 9, None)):
                created = now - timedelta(hours=2)
                s.add(HumanHandoff(
                    id=f"h{i}", agent_id=agent.id, runtime="external", turn_external_id=turns[i].external_id,
                    traffic="live", destination="billing-support", channel="ticket", reason="r", summary="",
                    trigger="sdk", decision="allow", mode="enforce", found={}, released=[], withheld=[],
                    delivery="reported", delivered_by="agent", created_at=created))
                s.flush()
                if minutes is not None:
                    s.add(HumanHandoffEvent(handoff_id=f"h{i}", type="picked_up", types=[],
                                            ts=created + timedelta(minutes=minutes), received_at=now))
            s.add(HumanHandoffEvent(handoff_id="h0", type="info_requested", types=[], ts=now, received_at=now))
            s.add(HumanHandoffEvent(handoff_id="h1", type="resolved", types=[], ts=now, received_at=now))
            # 9.6: two replied to (30 and 60 minutes after the hand-off); the person's turn counts as no agent turn
            for hid, minutes in (("h0", 30), ("h1", 60)):
                s.add(HumanHandoffEvent(handoff_id=hid, type="replied", types=[], received_at=now,
                                        ts=created + timedelta(minutes=minutes)))
            _closed_turn(s, agent, ext="reply-1", quiet_seconds=60).author = "person"
            # an older turn's hand-off, outside the window, that never reported an outcome
            old = _closed_turn(s, agent, ext="old", quiet_seconds=9 * 86400)
            s.add(HumanHandoff(
                id="h-old", agent_id=agent.id, runtime="external", turn_external_id=old.external_id, traffic="live",
                destination="billing-support", channel="ticket", reason="r", summary="", trigger="sdk",
                decision="allow", mode="enforce", found={}, released=[], withheld=[], delivery="reported",
                delivered_by="agent", created_at=now - timedelta(days=9)))
            s.commit()
            agent_id = agent.id
        body = c.get(f"/api/agents/{agent_id}/summary?window=24h").json()
    h = body["handoffs"]
    assert body["turns"]["total"] == 40
    assert (h["total"], h["rate"], h["picked_up"], h["median_pickup_minutes"]) == (4, 0.1, 3, 6.0)
    assert (h["info_requested_share"], h["resolved_share"], h["no_outcome_after_7d"]) == (0.25, 0.25, 1)
    assert (h["replied_share"], h["median_reply_minutes"]) == (0.5, 30.0)  # nearest rank, as the pick-up median
