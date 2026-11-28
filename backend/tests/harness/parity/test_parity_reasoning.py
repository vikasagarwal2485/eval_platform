"""Reasoning parity (`add-config-first-agent-harness` task 10.6): `agents/reasoning_agent.py` vs
`harness/reference/reasoning.yaml` - same four calls, prompts, slots, kind labels, thinking, workflow name."""

from __future__ import annotations

import pytest

from app import repo
from app.schemas import SkillIn
from tests.harness import specs
from tests.harness.fakes import make_hosted
from tests.harness.parity.harness import Call, compare, run_hosted, run_reasoning_script

NAME = "reasoning-agent-hosted"
GROUPS = {t: f"{NAME}__{t}" for t in ("classification", "reasoning", "generation")}
PROBLEM = "A train travels 60 miles in 40 minutes. What is its speed in mph?"


def _calls() -> list[Call]:
    return [
        Call("arithmetic, easy", thinking="ignored by classify", model="ollama_chat/qwen2.5:0.5b"),
        Call("1. Convert minutes to hours\n2. Divide", thinking="plan thoughts", model="ollama_chat/qwen3:8b"),
        Call("60 / (40/60) = 90 mph", thinking="solve thoughts", model="ollama_chat/gemma4:e4b",
             prompt_tokens=40, completion_tokens=20),
        Call("Final answer: 90 mph", thinking="verify thoughts", model="ollama_chat/qwen3:8b"),
    ]


async def _pair(monkeypatch, session, session_factory, *, spec=None, script_kw=None, calls=None, reference=None):
    calls = calls or _calls()
    script = run_reasoning_script(monkeypatch, calls, PROBLEM, agent_name=NAME, groups=GROUPS, reference=reference,
                                  **(script_kw or {}))
    agent = make_hosted(session, spec or specs.reference("reasoning"))
    hosted = (await run_hosted(session_factory, agent.id, [PROBLEM], calls, reference=reference))[0]
    return script, hosted


async def test_default(monkeypatch, session, session_factory):
    script, hosted = await _pair(monkeypatch, session, session_factory)
    compare(script, hosted)
    assert [r["group"] for r in hosted.requests] == [GROUPS["classification"], GROUPS["reasoning"],
                                                     GROUPS["generation"], GROUPS["reasoning"]]
    assert hosted.events[-1]["thinking"] == "plan thoughts\n\nsolve thoughts\n\nverify thoughts"


async def test_with_system_prompt_and_skills(monkeypatch, session, session_factory):
    repo.create_skill(session, SkillIn(name="rigour", instructions="Show units."))
    session.commit()
    import reasoning_agent

    composed = reasoning_agent.compose_system_prompt("Be careful.", ["Show units."])
    spec = specs.reference("reasoning")
    spec["instructions"] = {"system_prompt": "Be careful.", "skills": ["rigour"]}
    script, hosted = await _pair(monkeypatch, session, session_factory, spec=spec,
                                 script_kw={"system_prompt": composed})
    compare(script, hosted)
    assert hosted.requests[0]["messages"][0]["role"] == "user"  # classify never gets the system prompt
    assert hosted.requests[1]["messages"][0] == {"role": "system", "content": composed}


async def test_with_a_reference(monkeypatch, session, session_factory):
    script, hosted = await _pair(monkeypatch, session, session_factory, reference="90 mph")
    compare(script, hosted)
    assert hosted.events[0]["reference"] == "90 mph"


async def test_a_failing_call(monkeypatch, session, session_factory):
    calls = _calls()
    calls[2] = Call(fail="generation model unreachable")
    script, hosted = await _pair(monkeypatch, session, session_factory, calls=calls)
    assert script.error and hosted.error and hosted.status == "error"
    compare(script, hosted)


@pytest.mark.parametrize("slot", ["reasoning", "generation", "classification"])
async def test_a_declared_fallback_is_passed(monkeypatch, session, session_factory, slot):
    spec = specs.reference("reasoning")
    spec["models"][slot] = {"model": spec["models"][slot], "fallback": "gemma4:e4b"}
    script, hosted = await _pair(monkeypatch, session, session_factory, spec=spec,
                                 script_kw={"fallbacks": {slot: f"{NAME}__{slot}__fallback"}})
    compare(script, hosted)
    assert f"{NAME}__{slot}__fallback" in [r["fallback"] for r in hosted.requests]
