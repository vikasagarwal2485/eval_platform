"""`add-config-first-agent-harness` tasks 4.3-4.5, 5.1, 5.2 and 3.5 (runtime level): invocation statuses, the ledger,
history, the single_shot and pipeline drivers, and budgets stopping a turn (spec `agent-harness-runtime`)."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from app.core.events import EventHub
from app.harness.runtime import InvokeRejected
from app.models import AgentTurn, HarnessRun, TurnEvaluation
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, make_hosted, runtime, settings


async def _invoke(rt, agent, text, **kw):
    return await rt.invoke(agent.id, text, **kw)


# ------------------------------------------------------------------ 4.3 statuses and the ledger
async def test_a_successful_invocation(session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    gw = FakeGateway([Reply("Hello!", model="ollama_chat/qwen3:8b")])
    result = await _invoke(runtime(session_factory, gw), agent, "hi")
    assert (result.status, result.output, result.revision) == ("ok", "Hello!", 1)
    assert result.turn_id is not None and result.session_id and result.run_id
    assert gw.requests[0]["model"] == "support-bot__default"
    assert gw.auth[0] == "Bearer sk-scoped"
    with session_factory() as s:
        turn = s.get(AgentTurn, result.turn_id)
        assert (turn.status, turn.output, turn.models) == ("ok", "Hello!", ["ollama_chat/qwen3:8b"])
        run = s.get(HarnessRun, result.run_id)
        assert (run.status, run.traffic, run.turn_external_id, run.spec_hash) == (
            "ok", "live", turn.external_id, result.spec_hash)
        assert run.usage["llm_calls"] == 1 and run.usage["total_tokens"] == 15


async def test_a_reference_answer_is_carried_into_evaluation(session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    gw = FakeGateway([Reply("Final answer: 4")])
    result = await _invoke(runtime(session_factory, gw), agent, "2+2?", reference="4")
    with session_factory() as s:
        turn = s.get(AgentTurn, result.turn_id)
        assert turn.reference == "4"
        ev = s.scalar(select(TurnEvaluation).where(TurnEvaluation.turn_id == turn.id))
        assert ev is not None and ev.reference_result["outcome"] == "correct"


async def test_the_concrete_model_falls_back_to_the_group_name_when_the_header_is_missing(session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    result = await _invoke(runtime(session_factory, FakeGateway([Reply("x")])), agent, "hi")
    with session_factory() as s:
        assert s.get(AgentTurn, result.turn_id).models == ["support-bot__default"]


@pytest.mark.parametrize(
    "setup,code,http",
    [
        ("paused", "agent_paused", 403),
        ("external", "not_hosted", 422),
        ("no_revision", "no_active_revision", 409),
        ("no_gateway", "gateway_not_configured", 503),
        ("no_key", "no_scoped_key", 503),
        ("missing", "not_found", 404),
    ],
)
async def test_invocations_that_must_not_run_are_rejected(session, session_factory, setup, code, http):
    agent = make_hosted(session, specs.chatbot(), status="draft" if setup == "no_revision" else "active")
    if setup == "paused":
        agent.status = "paused"
    if setup == "external":
        agent.runtime = "external"
    if setup == "no_key":
        agent.playground_gateway_key_enc = None
    session.commit()
    gw = FakeGateway([])
    rt = runtime(session_factory, gw, settings=settings(gateway_url=None) if setup == "no_gateway" else None)
    with pytest.raises(InvokeRejected) as exc:
        await rt.invoke(9999 if setup == "missing" else agent.id, "hi")
    assert (exc.value.code, exc.value.http_status) == (code, http)
    assert gw.requests == []


async def test_a_concurrent_invocation_of_the_same_session_is_rejected(session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    gw = FakeGateway([Reply("slow", delay_s=0.2)])
    rt = runtime(session_factory, gw)
    first = asyncio.create_task(rt.invoke(agent.id, "a", session_id="s1"))
    await asyncio.sleep(0.05)
    with pytest.raises(InvokeRejected) as exc:
        await rt.invoke(agent.id, "b", session_id="s1")
    assert exc.value.code == "session_busy"
    assert (await first).status == "ok"


async def test_per_agent_and_global_concurrency_limits(session, session_factory):
    agent = make_hosted(session, specs.chatbot(budgets={"max_concurrent_turns": 1}))
    gw = FakeGateway(lambda body: Reply("ok", delay_s=0.2))
    rt = runtime(session_factory, gw)
    first = asyncio.create_task(rt.invoke(agent.id, "a"))
    await asyncio.sleep(0.05)
    with pytest.raises(InvokeRejected) as exc:
        await rt.invoke(agent.id, "b")
    assert exc.value.code == "concurrency_limit"
    await first

    other = make_hosted(session, specs.chatbot(name="other-bot"))
    rt = runtime(session_factory, gw, settings=settings(harness_max_concurrency=1))
    first = asyncio.create_task(rt.invoke(other.id, "a"))
    await asyncio.sleep(0.05)
    with pytest.raises(InvokeRejected) as exc:
        await rt.invoke(agent.id, "b")
    assert exc.value.code == "concurrency_limit"
    await first


async def test_a_turn_that_runs_too_long_times_out_and_is_not_evaluated(session, session_factory):
    agent = make_hosted(session, specs.chatbot(budgets={"timeout_s": 0.1}))
    gw = FakeGateway([Reply("late", delay_s=1.0)])
    result = await _invoke(runtime(session_factory, gw), agent, "hi")
    assert result.status == "timeout" and "wall-clock" in result.error
    with session_factory() as s:
        turn = s.get(AgentTurn, result.turn_id)
        assert turn.status == "error"
        assert s.scalar(select(TurnEvaluation).where(TurnEvaluation.turn_id == turn.id)) is None


async def test_a_gateway_failure_fails_the_turn_visibly(session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    gw = FakeGateway([Reply(status=502, error="upstream down")])
    result = await _invoke(runtime(session_factory, gw), agent, "hi")
    assert result.status == "error" and "upstream down" in result.error and len(gw.requests) == 1


async def test_a_declared_fallback_is_the_only_fallback_named(session, session_factory):
    agent = make_hosted(session, specs.chatbot(models={"default": {"model": "qwen3:8b", "fallback": "gemma4:e4b"}}))
    gw = FakeGateway([Reply("ok")])
    await _invoke(runtime(session_factory, gw), agent, "hi")
    assert gw.requests[0]["fallbacks"] == ["support-bot__default__fallback"]


async def test_test_and_live_traffic_are_kept_apart(session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    hub = EventHub()
    rt = runtime(session_factory, FakeGateway(lambda b: Reply("x")), hub=hub)
    live = await rt.invoke(agent.id, "hi")
    assert live.turn_id is not None
    with session_factory() as s:
        assert s.scalar(select(HarnessRun.traffic).where(HarnessRun.id == live.run_id)) == "live"


# ------------------------------------------------------------------ policies at the runtime level
async def test_an_input_policy_denies_before_any_model_call(session, session_factory):
    spec = specs.chatbot(policies=[{"id": "len", "type": "input_length", "hooks": ["input"], "config": {"max_chars": 3}}])
    agent = make_hosted(session, spec)
    gw = FakeGateway([])
    result = await _invoke(runtime(session_factory, gw), agent, "way too long")
    assert result.status == "denied" and "'len'" in result.error and gw.requests == []
    with session_factory() as s:
        turn = s.get(AgentTurn, result.turn_id)
        assert turn.status == "error" and "'len'" in turn.error
        assert turn.input == "[input withheld: denied by policy 'len']"
        assert s.scalar(select(TurnEvaluation).where(TurnEvaluation.turn_id == turn.id)) is None


async def test_an_output_policy_redacts_what_is_returned_and_stored(session, session_factory):
    spec = specs.chatbot(policies=[{"id": "pii", "type": "pii", "hooks": ["output"]}])
    agent = make_hosted(session, spec)
    result = await _invoke(runtime(session_factory, FakeGateway([Reply("mail bob@x.io")])), agent, "contact?")
    assert result.output == "mail [REDACTED_EMAIL]"
    with session_factory() as s:
        assert s.get(AgentTurn, result.turn_id).output == "mail [REDACTED_EMAIL]"
        run = s.get(HarnessRun, result.run_id)
        assert run.decisions[0]["decision"] == "redact" and "bob@x.io" not in str(run.decisions)


async def test_org_policies_apply_to_every_agent(session, session_factory):
    from app.harness import org_policy

    org_policy.ensure_seeded(session)
    doc = org_policy.current_baseline(session).model_dump(mode="json")
    doc["policies"] = [{"id": "org-block", "type": "pattern_guard", "hooks": ["input"], "config": {"patterns": ["forbidden"]}}]
    org_policy.update(session, doc, actor="ops")
    session.commit()
    agent = make_hosted(session, specs.chatbot())
    result = await _invoke(runtime(session_factory, FakeGateway([])), agent, "a forbidden thing")
    assert result.status == "denied" and result.decisions[0]["source"] == "org"


# ------------------------------------------------------------------ 4.5 history
async def test_history_carries_prior_successful_exchanges_only(session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    replies = [Reply("A1"), Reply(status=500, error="x"), Reply("A3"), Reply("A4")]
    gw = FakeGateway(replies)
    rt = runtime(session_factory, gw)
    for q in ("Q1", "Q2", "Q3"):
        await rt.invoke(agent.id, q, session_id="s")
    await rt.invoke(agent.id, "Q4", session_id="s")
    assert gw.requests[-1]["messages"] == [
        {"role": "system", "content": "You are a helpful, concise assistant."},
        {"role": "user", "content": "Q1"}, {"role": "assistant", "content": "A1"},
        {"role": "user", "content": "Q3"}, {"role": "assistant", "content": "A3"},
        {"role": "user", "content": "Q4"},
    ]


async def test_history_is_bounded(session, session_factory):
    spec = specs.chatbot(driver={"type": "single_shot", "model": "default", "history": {"enabled": True, "max_turns": 2}})
    agent = make_hosted(session, spec)
    gw = FakeGateway(lambda b: Reply("A"))
    rt = runtime(session_factory, gw)
    for q in ("Q1", "Q2", "Q3", "Q4"):
        await rt.invoke(agent.id, q, session_id="s")
    users = [m["content"] for m in gw.requests[-1]["messages"] if m["role"] == "user"]
    assert users == ["Q2", "Q3", "Q4"]


async def test_history_off_sends_only_system_and_input(session, session_factory):
    agent = make_hosted(session, specs.classification(policies=[]))
    gw = FakeGateway(lambda b: Reply("billing"))
    rt = runtime(session_factory, gw)
    await rt.invoke(agent.id, "t1", session_id="s")
    await rt.invoke(agent.id, "t2", session_id="s")
    assert len(gw.requests[-1]["messages"]) == 2


# ------------------------------------------------------------------ 5.1 single_shot per profile
async def test_single_shot_classification_normalizes_and_retries_once(session, session_factory):
    agent = make_hosted(session, specs.classification())
    gw = FakeGateway([Reply("maybe billing?"), Reply(" Billing\n")])
    result = await _invoke(runtime(session_factory, gw), agent, "I was charged twice")
    assert (result.status, result.output) == ("ok", "billing")
    assert len(gw.requests) == 2
    assert gw.requests[1]["messages"][-2] == {"role": "assistant", "content": "maybe billing?"}
    assert "billing, technical, other" in gw.requests[1]["messages"][-1]["content"]
    assert result.usage["llm_calls"] == 2


async def test_single_shot_classification_out_of_set_twice_is_denied(session, session_factory):
    agent = make_hosted(session, specs.classification())
    gw = FakeGateway([Reply("dunno"), Reply("still dunno")])
    result = await _invoke(runtime(session_factory, gw), agent, "?")
    assert result.status == "denied" and "'labels'" in result.error


async def test_single_shot_generation_with_output_redaction(session, session_factory):
    spec = specs.chatbot(name="writer", profile="generation", policies=[{"id": "pii", "type": "pii", "hooks": ["output"]}])
    agent = make_hosted(session, spec)
    result = await _invoke(runtime(session_factory, FakeGateway([Reply("Call 415-555-0132.")])), agent, "write")
    assert result.output == "Call [REDACTED_PHONE]."


# ------------------------------------------------------------------ 5.2 pipeline
def _four_steps():
    return [
        {"id": "a", "type": "llm", "model": "reasoning", "prompt": "A {input}", "kind": "classify", "system_prompt": False, "record_thinking": False},
        {"id": "b", "type": "llm", "model": "reasoning", "prompt": "B {steps.a.output}"},
        {"id": "c", "type": "llm", "model": "generation", "prompt": "C {steps.b.output}"},
        {"id": "d", "type": "llm", "model": "reasoning", "prompt": "D {steps.c.output}"},
    ]


async def test_steps_see_earlier_outputs(session, session_factory):
    spec = specs.pipeline(steps=_four_steps(), instructions={"system_prompt": "SYS"})
    agent = make_hosted(session, spec)
    gw = FakeGateway([Reply("out-a"), Reply("out-b", thinking="think-b"), Reply("out-c"), Reply("final")])
    rt = runtime(session_factory, gw)
    result = await _invoke(rt, agent, "Q")
    assert result.output == "final"
    assert gw.requests[0]["messages"] == [{"role": "user", "content": "A Q"}]
    assert gw.requests[2]["messages"] == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "C out-b"}]
    assert [r["model"] for r in gw.requests] == ["my-reasoner__reasoning", "my-reasoner__reasoning",
                                                  "my-reasoner__generation", "my-reasoner__reasoning"]
    with session_factory() as s:
        run = s.get(HarnessRun, result.run_id)
        assert [sp["kind"] for sp in run.spans] == ["classify", "b", "c", "d"]
        assert s.get(AgentTurn, result.turn_id).thinking == "think-b"


async def test_a_failed_step_stops_the_pipeline(session, session_factory):
    agent = make_hosted(session, specs.pipeline(steps=_four_steps()))
    gw = FakeGateway([Reply("out-a"), Reply(status=500, error="model crashed")])
    result = await _invoke(runtime(session_factory, gw), agent, "Q")
    assert result.status == "error" and result.error.startswith("step 'b' failed")
    assert len(gw.requests) == 2


# ------------------------------------------------------------------ 3.5 budgets at the runtime level
async def test_a_model_call_budget_stops_a_run_before_the_extra_call(session, session_factory):
    steps = [*_four_steps(), {"id": "e", "type": "llm", "model": "reasoning", "prompt": "E {input}"}]
    agent = make_hosted(session, specs.pipeline(steps=steps, budgets={"max_llm_calls": 4}))
    gw = FakeGateway(lambda b: Reply("x"))
    result = await _invoke(runtime(session_factory, gw), agent, "Q")
    assert len(gw.requests) == 4
    assert result.status == "budget_exceeded" and "max_llm_calls" in result.error
    assert result.decisions[-1]["decision"] == "budget_stop" and result.decisions[-1]["policy_id"] == "max_llm_calls"


async def test_a_cost_budget_is_checked_against_actual_usage(session, session_factory):
    agent = make_hosted(session, specs.pipeline(steps=_four_steps(), budgets={"max_cost_usd": 0.01}))
    gw = FakeGateway(lambda b: Reply("x", model="gpt-4o", prompt_tokens=5000, completion_tokens=1000))
    result = await _invoke(runtime(session_factory, gw), agent, "Q")
    assert len(gw.requests) == 1
    assert result.status == "budget_exceeded" and "max_cost_usd" in result.error
