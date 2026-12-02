"""`add-classification-aware-model-routing` task 4.1: live evaluation never sends a hosted turn to an evaluator whose
provider is not allowed for the turn's data classification (spec `live-evaluation`, "A hosted turn is never sent to an
evaluator its classification does not allow")."""

from __future__ import annotations

import asyncio

from app import repo
from app.core.eval_worker import EvaluationWorker
from app.core.model_discovery import ModelDiscovery
from app.harness import org_policy
from app.models import ControlDecision, HarnessRun, TurnJudgement
from app.schemas import EvalConfigIn
from tests.fakes import FakeOllama, make_stream, make_tag
from tests.test_eval_worker import _closed_turn, _judge_reply, _StubRouter

AZURE = "@azure-main/o3-mini"
LOCAL_ONLY = {"public": ["*"], "internal": ["*"], "confidential": ["local", "custom"], "restricted": ["local", "custom"]}


def _world(session, *, evaluators, runtime="hosted", classification="confidential", recorded=None, own=None):
    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ",
                         base_url="https://x.openai.azure.com", ack_at=None)
    agent, _ = repo.create_agent(session, name="bot", kind="chatbot", declared_models={"default": "author:1"},
                                 eval_config=EvalConfigIn(evaluators=evaluators, quiet_period_s=5), rubric=None,
                                 provider_acks=["azure-main"])
    agent.runtime = runtime
    turn = _closed_turn(session, agent)
    agent.data_classification = own
    for level in recorded or []:  # add-shared-control-plane: an external turn's control-plane decisions
        session.add(ControlDecision(agent_id=agent.id, runtime="external", kind="model", turn_external_id="t1",
                                    decision="allow", mode="enforce", reason="", classification=level, reasons={},
                                    policies=[]))
    if runtime == "hosted":
        session.add(HarnessRun(id="r1", agent_id=agent.id, spec_hash="h", traffic="live", turn_external_id="t1",
                               session_external_id="s1", status="ok", data_classification=classification))
    org_policy.ensure_seeded(session)
    org_policy.update(session, {"allowed_providers": LOCAL_ONLY}, actor="ops")
    session.commit()
    ev = repo.maybe_queue_evaluation(session, agent, turn)
    session.commit()
    return ev.id


def _run(session_factory, evaluators, *, gw, settings, **kw):
    """route-live-evaluation-through-gateway: judge calls go to the fake gateway; `seen` is the evaluator models it
    was asked to judge with (nothing reaches the fake Ollama's chat)."""
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], lambda m, msgs, o: make_stream(_judge_reply()))
    with session_factory() as session:
        ev_id = _world(session, evaluators=evaluators, **kw)
    asyncio.run(EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake),
                                 **gw.worker_kwargs(settings)).tick())
    assert not [c for c in fake.calls if c[0] == "chat"]
    seen = gw.refs_called()
    with session_factory() as session:
        ev = repo.get_evaluation(session, ev_id)
        judgements = session.query(TurnJudgement).filter_by(evaluation_id=ev_id).all()
        return ev.status, ev.skip_reason, {j.judge_model: (j.outcome, j.detail.get("reason")) for j in judgements}, seen


def test_a_confidential_turn_skips_a_cloud_judge(session_factory, settings, eval_gateway):
    status, skip, judged, seen = _run(session_factory, ["judge:1", AZURE], gw=eval_gateway, settings=settings)
    assert status == "done" and skip is None
    assert judged[AZURE] == ("skipped", "provider_not_allowed") and judged["judge:1"][0] == "judged"
    assert AZURE not in seen and "judge:1" in seen


def test_no_allowed_evaluator_means_nothing_is_sent(session_factory, settings, eval_gateway):
    status, skip, judged, seen = _run(session_factory, [AZURE], gw=eval_gateway, settings=settings)
    assert (status, skip) == ("skipped", "provider_not_allowed") and seen == []


def test_an_internal_turn_is_judged_by_both(session_factory, settings, eval_gateway):
    status, _, judged, seen = _run(session_factory, ["judge:1", AZURE], gw=eval_gateway, settings=settings, classification="internal")
    assert status == "done" and {o for o, _ in judged.values()} == {"judged"}


def test_an_internal_external_turn_is_judged_by_both(session_factory, settings, eval_gateway):
    status, _, judged, _ = _run(session_factory, ["judge:1", AZURE], gw=eval_gateway, settings=settings, runtime="external", recorded=["internal"])
    assert status == "done" and {o for o, _ in judged.values()} == {"judged"}


# ------------------------------------------------------------------ add-shared-control-plane task 4.4
def test_a_confidential_external_turn_skips_a_cloud_judge(session_factory, settings, eval_gateway):
    status, skip, judged, seen = _run(session_factory, ["judge:1", AZURE], gw=eval_gateway, settings=settings, runtime="external",
                                      recorded=["internal", "confidential"])
    assert status == "done" and skip is None
    assert judged[AZURE] == ("skipped", "provider_not_allowed") and AZURE not in seen


def test_an_ungoverned_external_turn_uses_the_agents_own_level(session_factory, settings, eval_gateway):
    _, _, judged, seen = _run(session_factory, ["judge:1", AZURE], gw=eval_gateway, settings=settings, runtime="external", own="confidential")
    assert judged[AZURE] == ("skipped", "provider_not_allowed") and AZURE not in seen

