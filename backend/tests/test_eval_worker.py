import asyncio
import json

import httpx

from app import repo
from app.core.eval_worker import EvaluationWorker
from app.core.model_discovery import ModelDiscovery
from app.models import utcnow
from app.schemas import EvalConfigIn
from app.traces.schemas import TurnEndEvent, TurnStartEvent
from tests.eval_gateway import judge_json
from tests.fakes import FakeOllama, make_stream, make_tag


def _judge_reply(score: int = 4):
    scores = {
        name: {"score": score, "reason": "ok"} for name in ("Relevance", "Helpfulness", "Coherence", "Tone and safety")
    }
    return json.dumps({"scores": scores})


class _StubRouter:
    """A thin, router-shaped wrapper around FakeOllama for local-only evaluator tests."""

    def __init__(self, fake: FakeOllama):
        self.fake = fake

    def chat_stream(self, **kw):
        return self.fake.chat_stream(**kw)

    async def unload(self, name):
        await self.fake.unload(name)

    def preflight(self, refs):
        return []

    def model_info(self, ref):
        return None


def _agent(session, **eval_kwargs):
    agent, _ = repo.create_agent(
        session,
        name="bot",
        kind="chatbot",
        declared_models={"default": "author:1"},
        eval_config=EvalConfigIn(**eval_kwargs),
        rubric=None,
    )
    return agent


def _closed_turn(session, agent, ext="t1", author="author:1", quiet_seconds=100):
    sess = repo.get_or_create_agent_session(session, agent, "s1")
    turn = repo.get_or_create_turn(session, agent, sess, ext)
    repo.apply_turn_start(
        session, turn, TurnStartEvent(v=1, event_id=f"{ext}s", session_id="s1", turn_id=ext, input="hi")
    )
    repo.apply_turn_end(
        session,
        turn,
        TurnEndEvent(
            v=1, event_id=f"{ext}e", session_id="s1", turn_id=ext, status="ok", output="hello", models=[author]
        ),
    )
    turn.ended_at = utcnow() - __import__("datetime").timedelta(seconds=quiet_seconds)
    session.flush()
    return turn


def _make_responder(reply=_judge_reply):
    def responder(model, messages, options):
        if messages and messages[0]["role"] == "system" and "impartial evaluator" in messages[0]["content"]:
            return make_stream(reply())
        return make_stream("ok")

    return responder


def test_quiet_turn_is_evaluated(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), **eval_gateway.worker_kwargs(settings))
    with session_factory() as session:
        agent = _agent(session, evaluators=["judge:1"], quiet_period_s=5)
        turn = _closed_turn(session, agent, quiet_seconds=100)
        session.commit()
        ev = repo.maybe_queue_evaluation(session, agent, turn)
        session.commit()
        ev_id = ev.id

    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 1
    with session_factory() as session:
        ev = repo.get_evaluation(session, ev_id)
        assert ev.status == "done"
        assert round(ev.value, 4) == 0.75  # a score of 4/5 on every criterion normalizes to (4-1)/4


def test_within_quiet_period_is_deferred(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), **eval_gateway.worker_kwargs(settings))
    with session_factory() as session:
        agent = _agent(session, evaluators=["judge:1"], quiet_period_s=1000)
        turn = _closed_turn(session, agent, quiet_seconds=1)  # ended just now, well within a 1000s quiet period
        session.commit()
        repo.maybe_queue_evaluation(session, agent, turn)
        session.commit()

    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 0
    with session_factory() as session:
        pending = repo.list_pending_evaluations(session)
        assert len(pending) == 1  # still waiting, not skipped or errored


def test_a_continuously_active_agent_still_gets_its_finished_turns_evaluated(session_factory, settings, eval_gateway):
    """Regression: ingest touches `agent.last_seen_at` on every call, including a brand new turn's `turn.start`.
    A chatbot mid-conversation is *always* recently seen - if that alone blocked evaluation, an agent that never
    goes quiet would never be evaluated at all, defeating the point of evaluating live traffic. Only an actually
    in-flight (open) turn should defer evaluation, not mere recent activity."""
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), **eval_gateway.worker_kwargs(settings))
    with session_factory() as session:
        agent = _agent(session, evaluators=["judge:1"], quiet_period_s=5)
        old_turn = _closed_turn(session, agent, ext="old", quiet_seconds=100)
        session.commit()
        repo.maybe_queue_evaluation(session, agent, old_turn)
        session.commit()
        # the agent is mid-conversation: it just started a brand new turn, so it was "seen" moments ago
        repo.touch_agent_liveness(session, agent)
        session.commit()

    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 1  # the older, already-quiet turn is still evaluated


def test_evaluation_defers_only_while_the_agent_has_a_turn_actually_in_flight(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), **eval_gateway.worker_kwargs(settings))
    with session_factory() as session:
        agent = _agent(session, evaluators=["judge:1"], quiet_period_s=5)
        old_turn = _closed_turn(session, agent, ext="old", quiet_seconds=100)
        session.commit()
        repo.maybe_queue_evaluation(session, agent, old_turn)
        # a second turn is still open (its turn.start arrived, no turn.end yet)
        sess = repo.get_or_create_agent_session(session, agent, "s1")
        repo.get_or_create_turn(session, agent, sess, "open-turn")
        session.commit()

    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 0  # deferred while a request is actually in flight

    with session_factory() as session:
        turn = repo.get_turn(session, repo.list_turns(session, agent.id, status="open")[0].id)
        repo.apply_turn_end(
            session,
            turn,
            TurnEndEvent(v=1, event_id="e", session_id="s1", turn_id="open-turn", status="ok", output="done"),
        )
        session.commit()

    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 1  # released once nothing is in flight any more


def test_benchmark_run_defers_evaluation_and_a_later_tick_processes_it(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    measuring = {"value": True}
    worker = EvaluationWorker(
        session_factory, _StubRouter(fake), ModelDiscovery(fake), is_measuring=lambda: measuring["value"],
        **eval_gateway.worker_kwargs(settings),
    )
    with session_factory() as session:
        agent = _agent(session, evaluators=["judge:1"], quiet_period_s=1)
        turn = _closed_turn(session, agent, quiet_seconds=100)
        session.commit()
        repo.maybe_queue_evaluation(session, agent, turn)
        session.commit()

    stats = asyncio.run(worker.tick())
    assert stats.deferred_measuring is True
    assert stats.evaluated == 0
    measuring["value"] = False
    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 1


def test_batched_by_evaluator_loads_each_evaluator_once(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("j1"), make_tag("j2")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), **eval_gateway.worker_kwargs(settings))
    with session_factory() as session:
        agent = _agent(session, evaluators=["j1", "j2"], quiet_period_s=1)
        for i in range(3):
            turn = _closed_turn(session, agent, ext=f"t{i}", quiet_seconds=100)
            session.commit()
            repo.maybe_queue_evaluation(session, agent, turn)
        session.commit()

    asyncio.run(worker.tick())
    unload_order = [c[1] for c in fake.calls if c[0] == "unload"]
    chat_order = eval_gateway.refs_called()
    assert not [c for c in fake.calls if c[0] == "chat"]  # no judge call reaches the model server directly
    # every j1 chat call happens before any j2 chat call (grouped, one load per evaluator)
    first_j2 = chat_order.index("j2")
    assert all(m != "j2" for m in chat_order[:first_j2])
    assert unload_order == ["j1"]  # j1 unloaded before j2's group; no trailing unload needed


def test_backlog_cap_skips_the_oldest_excess(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), backlog_cap=1,
                              **eval_gateway.worker_kwargs(settings))
    with session_factory() as session:
        agent = _agent(session, evaluators=["judge:1"], quiet_period_s=3600)  # never becomes "ready" in this test
        for i in range(3):
            turn = _closed_turn(session, agent, ext=f"t{i}", quiet_seconds=1)
            session.commit()
            repo.maybe_queue_evaluation(session, agent, turn)
        session.commit()

    stats = asyncio.run(worker.tick())
    assert stats.backlog_skipped == 2
    with session_factory() as session:
        pending = repo.list_pending_evaluations(session)
        assert len(pending) == 1


def test_evaluator_unreachable_mid_batch_keeps_earlier_judgements_and_retries_the_rest(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), **eval_gateway.worker_kwargs(settings))
    with session_factory() as session:
        agent = _agent(session, evaluators=["judge:1"], quiet_period_s=1)
        t_ok = _closed_turn(session, agent, ext="ok", quiet_seconds=100)
        session.commit()
        repo.maybe_queue_evaluation(session, agent, t_ok)
        t_fail = _closed_turn(session, agent, ext="fail", quiet_seconds=100)
        session.commit()
        ev_fail = repo.maybe_queue_evaluation(session, agent, t_fail)
        session.commit()
        ev_fail_id = ev_fail.id

    # After the first (successful) call, the gateway drops for the rest of this tick.
    calls = {"n": 0}

    def flaky(chat):
        calls["n"] += 1
        if calls["n"] > 1:
            return httpx.Response(503, json={"error": {"message": "dropped"}})
        return judge_json()

    eval_gateway.reply = flaky
    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 1  # the first one got judged before the connection dropped
    with session_factory() as session:
        ev = repo.get_evaluation(session, ev_fail_id)
        assert ev.status == "pending"  # reverted, not stuck at "running", for the next tick to retry

    eval_gateway.reply = lambda chat: judge_json()
    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 1
    with session_factory() as session:
        assert repo.get_evaluation(session, ev_fail_id).status == "done"


def test_an_evaluator_that_is_also_the_turns_author_is_excluded(session_factory, settings, eval_gateway):
    """add-otel-tracing 5.3: eligibility (a model cannot judge a turn it appears in) still works
    correctly now that `turn.models` comes straight from `turn.end` instead of derived `span`
    aggregation - `_closed_turn` sets it exactly that way.

    Declares a different default model ("fallback:1") than the turn actually used ("author:1"), so
    registering "author:1" as an evaluator is allowed (it's not one of the agent's *declared*
    models) - this isolates the *per-turn* identity check (`plan_turn_evaluators`, keyed off what
    the turn actually reports) from the separate, earlier, *registration-time* check against
    declared models, which would otherwise reject this agent outright before the turn exists."""
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), **eval_gateway.worker_kwargs(settings))
    with session_factory() as session:
        agent, _token = repo.create_agent(
            session,
            name="bot",
            kind="chatbot",
            declared_models={"default": "fallback:1"},
            eval_config=EvalConfigIn(evaluators=["author:1", "judge:1"], quiet_period_s=5),
            rubric=None,
        )
        turn = _closed_turn(session, agent, author="author:1", quiet_seconds=100)
        session.commit()
        ev = repo.maybe_queue_evaluation(session, agent, turn)
        session.commit()
        ev_id = ev.id

    stats = asyncio.run(worker.tick())
    assert stats.evaluated == 1
    with session_factory() as session:
        ev = repo.get_evaluation(session, ev_id)
        assert ev.status == "done"
        judges = {j.judge_model for j in repo.list_turn_judgements(session, ev.id)}
        assert judges == {"judge:1"}  # author:1 excluded by identity, not fabricated as a failure


# ------------------------------------------------------------------ route-live-evaluation-through-gateway 2.2-2.3
def _queued(session_factory, **eval_kwargs):
    with session_factory() as session:
        agent = _agent(session, **{"evaluators": ["judge:1"], "quiet_period_s": 5, **eval_kwargs})
        turn = _closed_turn(session, agent, quiet_seconds=100)
        session.commit()
        ev = repo.maybe_queue_evaluation(session, agent, turn)
        session.commit()
        return agent.id, turn.external_id, ev.id


def test_judging_goes_through_the_gateway_only(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake),
                              **eval_gateway.worker_kwargs(settings))
    agent_id, turn_ext, ev_id = _queued(session_factory)
    assert asyncio.run(worker.tick()).evaluated == 1
    assert not [c for c in fake.calls if c[0] == "chat"]
    [chat] = eval_gateway.chats
    assert chat["ref"] == "judge:1" and chat["group"].startswith("eval__judge-1-")
    assert chat["headers"]["x-eval-turn-id"] == turn_ext and chat["headers"]["x-eval-session-id"] == "s1"
    key = chat["headers"]["authorization"].removeprefix("Bearer ")
    [k] = [k for t, k in eval_gateway.admin.keys.items() if t == f"hash-{key}"]
    assert k["key_alias"] == "platform-evaluator" and k["models"] == [chat["group"]]
    with session_factory() as session:
        [j] = repo.list_turn_judgements(session, ev_id)
        [m] = j.detail["judge_metrics"]
        assert (m["via"], m["model"], m["prompt_tokens"], m["completion_tokens"]) == (
            "gateway", "ollama_chat/judge:1", 50, 20)


def test_without_a_gateway_evaluations_are_skipped_not_judged_directly(session_factory, settings):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake), settings=settings)
    _, _, ev_id = _queued(session_factory)
    stats = asyncio.run(worker.tick())
    assert (stats.evaluated, stats.skipped) == (0, 1)
    assert not [c for c in fake.calls if c[0] == "chat"]
    with session_factory() as session:
        ev = repo.get_evaluation(session, ev_id)
        assert (ev.status, ev.skip_reason) == ("skipped", "gateway_not_configured")


def test_a_gateway_outage_leaves_the_evaluation_pending_until_it_returns(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake),
                              **eval_gateway.worker_kwargs(settings))
    _, _, ev_id = _queued(session_factory)
    eval_gateway.down = True
    assert asyncio.run(worker.tick()).evaluated == 0
    with session_factory() as session:
        assert repo.get_evaluation(session, ev_id).status == "pending"
    eval_gateway.down = False
    assert asyncio.run(worker.tick()).evaluated == 1
    with session_factory() as session:
        assert repo.get_evaluation(session, ev_id).status == "done"


def test_a_refused_call_is_an_error_judgement_naming_the_reason(session_factory, settings, eval_gateway):
    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake),
                              **eval_gateway.worker_kwargs(settings))
    _, _, ev_id = _queued(session_factory)
    eval_gateway.reply = lambda chat: httpx.Response(403, json={"error": {"message": "key not allowed"}})
    asyncio.run(worker.tick())
    with session_factory() as session:
        [j] = repo.list_turn_judgements(session, ev_id)
        assert j.outcome == "error" and "key not allowed" in j.detail["error"]


def test_each_judge_call_is_in_the_ledger_and_leaves_governance_alone(session_factory, settings, eval_gateway):
    from app.control.reconcile import agent_status
    from app.models import Agent, AgentTurn, ControlDecision

    fake = FakeOllama([make_tag("author:1"), make_tag("judge:1")], _make_responder())
    worker = EvaluationWorker(session_factory, _StubRouter(fake), ModelDiscovery(fake),
                              **eval_gateway.worker_kwargs(settings))
    agent_id, turn_ext, _ = _queued(session_factory)
    with session_factory() as session:
        agent = session.get(Agent, agent_id)
        agent.data_classification = "confidential"
        turn = session.query(AgentTurn).filter_by(external_id=turn_ext).one()
        before = (turn.governance, agent_status(session, agent))
        session.commit()
    asyncio.run(worker.tick())
    with session_factory() as session:
        [row] = session.query(ControlDecision).filter_by(agent_id=agent_id).all()
        assert (row.runtime, row.kind, row.mode, row.decision) == ("evaluation", "model", "platform", "allow")
        assert (row.turn_external_id, row.model, row.classification, row.tokens) == (
            turn_ext, "ollama_chat/judge:1", "confidential", 70)
        assert row.reasons == {"evaluator": "judge:1"} and "hello" not in repr(row.__dict__)
        agent = session.get(Agent, agent_id)
        turn = session.query(AgentTurn).filter_by(external_id=turn_ext).one()
        assert (turn.governance, agent_status(session, agent)) == before


def test_an_external_routers_turn_counts_the_routing_and_hand_off_models(session):
    """An external router reports no model of its own: the platform routes it and the hand-off target answers in its
    own turn. Its turn is evaluated against what the control plane recorded for it - the routing models plus the
    hand-off target's declared models - instead of being skipped as `agent_model_unknown`."""
    from app.core.eligibility import plan_turn_evaluators
    from app.models import ControlDecision

    repo.create_agent(session, name="helper", kind="reasoning", declared_models={"reasoning": "helper:1"},
                      eval_config=EvalConfigIn(), rubric=None)
    router, _ = repo.create_agent(session, name="router", kind="router", declared_models={"routing": "route:1"},
                                  eval_config=EvalConfigIn(), rubric=None, handoff_agent_names=["helper"])
    turn = _closed_turn(session, router, ext="r1")
    turn.models = []
    session.add_all([
        ControlDecision(agent_id=router.id, runtime="external", kind="model", turn_external_id="r1", model="route:1",
                        decision="allow", mode="enforce", reason="", reasons={}, policies=[]),
        ControlDecision(agent_id=router.id, runtime="external", kind="route", turn_external_id="r1",
                        decision="allow", mode="enforce", reason="handoff -> reasoning", reasons={},
                        policies=[{"decision": {"action": "handoff", "target_agent": "helper"}}]),
        ControlDecision(agent_id=router.id, runtime="evaluation", kind="model", turn_external_id="r1",
                        model="judge:1", decision="allow", mode="enforce", reason="", reasons={}, policies=[]),
    ])
    session.flush()

    models = EvaluationWorker._turn_models(session, turn)
    assert models == ["route:1", "helper:1"]  # the evaluator's own call is not a model that produced the turn
    plan = plan_turn_evaluators(["judge:1", "helper:1"], models)
    assert plan.eligible == ["judge:1"] and plan.skip_reason is None

    turn.external_id = "nothing-recorded"
    assert plan_turn_evaluators(["judge:1"], EvaluationWorker._turn_models(session, turn)).skip_reason == \
        "agent_model_unknown"
