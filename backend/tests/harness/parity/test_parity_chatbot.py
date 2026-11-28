"""Chatbot parity (`add-config-first-agent-harness` tasks 10.4, 10.5): `agents/chatbot.py` vs
`harness/reference/chatbot.yaml`.

Documented deviation D12.1, asserted explicitly: the script calls Ollama directly and records the bare declared model
(`qwen3:8b`); the hosted chatbot calls its own gateway group and records the gateway-reported concrete model
(`ollama_chat/qwen3:8b`). Both are the same model to `same_model()`, so evaluator eligibility is identical."""

from __future__ import annotations

from app import repo
from app.core.eligibility import plan_turn_evaluators, same_model
from app.schemas import SkillIn
from tests.harness import specs
from tests.harness.fakes import make_hosted
from tests.harness.parity.harness import Call, compare, run_chatbot_script, run_hosted

NAME = "chatbot-agent-hosted"
CONCRETE = "ollama_chat/qwen3:8b"


def _assert_model_deviation(script, hosted) -> dict:
    s_models = script.events[-1]["models"]
    h_models = hosted.events[-1]["models"]
    assert s_models == ["qwen3:8b"] and h_models == [CONCRETE]  # the documented deviation, explicitly
    assert same_model(s_models[0], h_models[0])
    evaluators = ["qwen3:8b", "gemma4:e4b"]
    assert plan_turn_evaluators(evaluators, s_models) == plan_turn_evaluators(evaluators, h_models)
    return {CONCRETE: "qwen3:8b"}


async def test_trivial_single_turn(monkeypatch, session, session_factory):
    calls = [Call("Hello there!", model=CONCRETE)]
    script = run_chatbot_script(monkeypatch, calls, ["hi"], system_prompt="You are a helpful, concise assistant.",
                                agent_name=NAME)[0]
    agent = make_hosted(session, specs.reference("chatbot"))
    hosted = (await run_hosted(session_factory, agent.id, ["hi"], calls))[0]
    compare(script, hosted, model_map=_assert_model_deviation(script, hosted))


async def test_multi_turn_session(monkeypatch, session, session_factory):
    calls = [Call("Hi! How can I help?", model=CONCRETE), Call("Paris.", model=CONCRETE),
             Call("About 2.1 million.", model=CONCRETE)]
    inputs = ["hello", "What is the capital of France?", "And its population?"]
    scripts = run_chatbot_script(monkeypatch, calls, inputs, system_prompt="You are a helpful, concise assistant.",
                                 agent_name=NAME)
    agent = make_hosted(session, specs.reference("chatbot"))
    hosted = await run_hosted(session_factory, agent.id, inputs, calls)
    for s, h in zip(scripts, hosted, strict=True):
        compare(s, h, model_map=_assert_model_deviation(s, h))
    assert len(hosted[2].requests[0]["messages"]) == 6  # system + two prior exchanges + the new input


async def test_a_failed_exchange_is_left_out_of_history(monkeypatch, session, session_factory):
    calls = [Call("A1", model=CONCRETE), Call(fail="model crashed"), Call("A3", model=CONCRETE)]
    inputs = ["Q1", "Q2", "Q3"]
    scripts = run_chatbot_script(monkeypatch, calls, inputs, system_prompt="You are a helpful, concise assistant.",
                                 agent_name=NAME)
    agent = make_hosted(session, specs.reference("chatbot"))
    hosted = await run_hosted(session_factory, agent.id, inputs, calls)
    assert scripts[1].error and hosted[1].error
    assert [r["messages"] for r in scripts[2].requests] == [r["messages"] for r in hosted[2].requests]
    compare(scripts[0], hosted[0], model_map=_assert_model_deviation(scripts[0], hosted[0]))
    compare(scripts[2], hosted[2], model_map=_assert_model_deviation(scripts[2], hosted[2]))


async def test_system_prompt_with_skills(monkeypatch, session, session_factory):
    repo.create_skill(session, SkillIn(name="tone", instructions="Always be warm."))
    repo.create_skill(session, SkillIn(name="brevity", instructions="Answer in one sentence."))
    session.commit()
    base = "You are a support assistant."
    composed = __import__("chatbot").compose_system_prompt(base, ["Always be warm.", "Answer in one sentence."])
    calls = [Call("Sure - happy to help.", model=CONCRETE)]
    script = run_chatbot_script(monkeypatch, calls, ["help?"], system_prompt=composed, agent_name=NAME)[0]
    spec = specs.reference("chatbot")
    spec["instructions"] = {"system_prompt": base, "skills": ["tone", "brevity"]}
    agent = make_hosted(session, spec)
    hosted = (await run_hosted(session_factory, agent.id, ["help?"], calls))[0]
    compare(script, hosted, model_map=_assert_model_deviation(script, hosted))
    assert hosted.events[0]["system_prompt"] == composed
