"""`add-classification-aware-model-routing` task 4.1: live evaluation never sends a hosted turn to an evaluator whose
provider is not allowed for the turn's data classification (spec `live-evaluation`, "A hosted turn is never sent to an
evaluator its classification does not allow")."""

from __future__ import annotations

import asyncio

from app import repo
from app.core.eval_worker import EvaluationWorker
from app.core.model_discovery import ModelDiscovery
from app.harness import org_policy
from app.models import HarnessRun, TurnJudgement
from app.schemas import EvalConfigIn
from tests.fakes import FakeOllama, make_stream, make_tag
from tests.test_eval_worker import _closed_turn, _judge_reply, _StubRouter

AZURE = "@azure-main/o3-mini"
LOCAL_ONLY = {"public": ["*"], "internal": ["*"], "confidential": ["local", "custom"], "restricted": ["local", "custom"]}


def _world(session, *, evaluators, runtime="hosted", classification="confidential"):
    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ",
                         base_url="https://x.openai.azure.com", ack_at=None)
    agent, _ = repo.create_agent(session, name="bot", kind="chatbot", declared_models={"default": "author:1"},
                                 eval_config=EvalConfigIn(evaluators=evaluators, quiet_period_s=5), rubric=None,
                                 provider_acks=["azure-main"])
    agent.runtime = runtime
    turn = _closed_turn(session, agent)
    if runtime == "hosted":
        session.add(HarnessRun(id="r1", agent_id=agent.id, spec_hash="h", traffic="live", turn_external_id="t1",
                               session_external_id="s1", status="ok", data_classification=classification))
    org_policy.ensure_seeded(session)
    org_policy.update(session, {"allowed_providers": LOCAL_ONLY}, actor="ops")
    session.commit()
    ev = repo.maybe_queue_evaluation(session, agent, turn)
    session.commit()
    return ev.id


def _run(session_factory, evaluators, **kw):
    seen: list = []

    def responder(model, messages, options):
        seen.append(model)
        return make_stream(_judge_reply())

    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], responder)
    with session_factory() as session:
        ev_id = _world(session, evaluators=evaluators, **kw)
    asyncio.run(EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake)).tick())
    with session_factory() as session:
        ev = repo.get_evaluation(session, ev_id)
        judgements = session.query(TurnJudgement).filter_by(evaluation_id=ev_id).all()
        return ev.status, ev.skip_reason, {j.judge_model: (j.outcome, j.detail.get("reason")) for j in judgements}, seen


def test_a_confidential_turn_skips_a_cloud_judge(session_factory):
    status, skip, judged, seen = _run(session_factory, ["judge:1", AZURE])
    assert status == "done" and skip is None
    assert judged[AZURE] == ("skipped", "provider_not_allowed") and judged["judge:1"][0] == "judged"
    assert AZURE not in seen and "judge:1" in seen


def test_no_allowed_evaluator_means_nothing_is_sent(session_factory):
    status, skip, judged, seen = _run(session_factory, [AZURE])
    assert (status, skip) == ("skipped", "provider_not_allowed") and seen == []


def test_an_internal_turn_is_judged_by_both(session_factory):
    status, _, judged, seen = _run(session_factory, ["judge:1", AZURE], classification="internal")
    assert status == "done" and {o for o, _ in judged.values()} == {"judged"}


def test_external_agents_turns_are_unaffected(session_factory):
    status, _, judged, _ = _run(session_factory, ["judge:1", AZURE], runtime="external")
    assert status == "done" and {o for o, _ in judged.values()} == {"judged"}
