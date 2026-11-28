"""Router parity (`add-config-first-agent-harness` task 10.7): `agents/classifier_router_agent.py` vs
`harness/reference/router.yaml`, with the hosted router resolving routes through the real, unmodified
`harness/connectors/routing_mcp` server registered as the `routing-rules` connector.

Documented deviation D12.2: a hand-off is an in-process child invocation instead of a subprocess. The router's own
turn - the thing compared here - is identical; the target's separate turn is recorded under the target agent (the
script's spawned subprocess does the same), and the only addition is the ledger's parent/child run link."""

from __future__ import annotations

import pytest
import yaml
from sqlalchemy import select

from app import repo
from app.harness import connectors
from app.models import HarnessRun
from tests.harness import specs
from tests.harness.fakes import make_hosted
from tests.harness.parity.harness import AGENTS, Call, compare, run_hosted, run_router_script

NAME = "classifier-router-agent-hosted"
ROUTES = yaml.safe_load((AGENTS.parent / "harness" / "connectors" / "routing_mcp" / "routes.yaml").read_text())
TOPIC = {"ag_news": {"label": "Sci-Tech", "confidence": 0.81}, "spam": {"label": "ham", "confidence": 0.93}}
SPAM = {"ag_news": {"label": "World", "confidence": 0.4}, "spam": {"label": "spam", "confidence": 0.97}}
CHATBOT_ANSWER = "Helsinki is the capital of Finland."
REASONING_ANSWER = "Final answer: 391"


def _route(complexity: str | None = "simple", classification: dict | None = None) -> Call:
    args = {"classification": classification if classification is not None else TOPIC}
    if complexity is not None:
        args["complexity"] = complexity
    return Call("", tool_calls=[{"name": "resolve_route", "args": args}], prompt_tokens=50, completion_tokens=12)


@pytest.fixture
def world(session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    connectors.create(session, connectors.ConnectorIn(
        name="routing-rules", transport="mcp_stdio",
        stdio={"interpreter": "backend", "args": ["-m", "harness.connectors.routing_mcp.server"], "cwd": "."},
        tools=["resolve_route"]), actor="t")
    targets = {
        "reasoning": make_hosted(session, specs.reference("reasoning")),
        "chatbot": make_hosted(session, specs.reference("chatbot")),
    }
    router = make_hosted(session, specs.reference("router"))
    return {"router": router, **targets}


def _gateway(routing_calls: list[Call]):
    """Routing calls in order for the router's own group; the hosted targets answer with the canned answers the
    script's patched spawns return."""
    queue = list(routing_calls)
    reasoning = iter([Call("arithmetic"), Call("1. multiply"), Call("17*23=391"), Call(REASONING_ANSWER)])

    def reply(body):
        group = body["model"]
        if group.endswith("__routing"):
            return queue.pop(0)
        if group.startswith("chatbot-agent-hosted"):
            return Call(CHATBOT_ANSWER)
        return next(reasoning)

    return reply


TARGETS = {"chatbot": ("chatbot-agent-hosted", CHATBOT_ANSWER), "reasoning": ("reasoning-agent-hosted", REASONING_ANSWER)}


async def _pair(monkeypatch, session_factory, world, problem, routing_calls, *, classification=TOPIC,
                targets=TARGETS, router_id=None, routes=None, paused=None):
    script = run_router_script(monkeypatch, routing_calls, problem, agent_name=NAME, classification=classification,
                               targets=targets, routes=routes, paused=paused)
    hosted = (await run_hosted(session_factory, router_id or world["router"].id, [problem], _gateway(routing_calls),
                               classification=classification))[0]
    hosted.requests = [r for r in hosted.requests if r["group"].endswith("__routing")]
    return script, hosted


def _names(cap):
    return [s.name for s in sorted(cap.spans, key=lambda s: s.start_time) if s.name != "agent.turn"]


async def test_short_circuit(monkeypatch, session_factory, world):
    script, hosted = await _pair(monkeypatch, session_factory, world, "WIN A FREE CRUISE $$$", [_route("simple", SPAM)],
                                 classification=SPAM)
    compare(script, hosted)
    assert _names(hosted) == ["classify", "gen_ai.chat", "short_circuit"]
    assert hosted.output == ROUTES["rules"][0]["response"]


async def test_chatbot_handoff(monkeypatch, session_factory, world):
    script, hosted = await _pair(monkeypatch, session_factory, world, "What is the capital of Finland?", [_route("simple")])
    compare(script, hosted)
    assert _names(hosted)[-1] == "handoff_to_chatbot_agent" and hosted.output == CHATBOT_ANSWER


async def test_reasoning_handoff(monkeypatch, session_factory, world):
    script, hosted = await _pair(monkeypatch, session_factory, world, "What is 17 * 23?", [_route("reasoning")])
    compare(script, hosted)
    assert _names(hosted)[-1] == "handoff_to_reasoning_agent" and hosted.output == REASONING_ANSWER


async def test_text_recovered_tool_call(monkeypatch, session_factory, world):
    text = ('<think>route</think>\n<tool_call>\n{"name": "resolve_route", "arguments": {"classification": '
            '{"ag_news": {"label": "Sci-Tech", "confidence": 0.81}}, "complexity": "simple"}}\n</tool_call>')
    script, hosted = await _pair(monkeypatch, session_factory, world, "Hi there!", [Call(text)])
    compare(script, hosted)
    assert len(script.requests) == 1


async def test_corrective_retry(monkeypatch, session_factory, world):
    calls = [Call("The answer is 391."), _route("reasoning")]
    script, hosted = await _pair(monkeypatch, session_factory, world, "What is 17 * 23?", calls)
    compare(script, hosted)
    assert len(hosted.requests) == 2  # summed usage on one routing span is part of the compared span tuples


async def test_heuristic_complexity(monkeypatch, session_factory, world):
    script, hosted = await _pair(monkeypatch, session_factory, world, "Evaluate 3x^2 from 0 to 2", [_route(None)])
    compare(script, hosted)
    assert _names(hosted)[-1] == "handoff_to_reasoning_agent"  # the heuristic said "reasoning"


def _edit_router_spec(session, world, **driver_over) -> None:
    """Changes the world router's stored revision in place (bypassing validation, as the script's patched seams do),
    so the hosted router keeps the script's agent name and the turns stay directly comparable."""
    from app.models import AgentSpecRevision

    rev = session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == world["router"].id))
    driver = {**rev.spec["driver"], **driver_over}
    rev.spec = {**rev.spec, "driver": driver, "connectors": rev.spec["connectors"] if "rules" not in driver_over else []}
    session.commit()


async def test_unmatched_route(monkeypatch, session, session_factory, world):
    spam_only = {"rules": [ROUTES["rules"][0]], "default": {"action": "error"}}
    _edit_router_spec(session, world, rules={"inline": spam_only["rules"], "default": spam_only["default"]})
    script, hosted = await _pair(monkeypatch, session_factory, world, "hello", [_route("simple")], routes=spam_only)
    assert script.error and hosted.error and "no route matched" in hosted.error
    compare(script, hosted)
    assert _names(hosted) == ["classify", "gen_ai.chat"]


async def test_missing_target(monkeypatch, session, session_factory, world):
    _edit_router_spec(session, world, handoff_targets=["reasoning-agent-hosted"])  # no chatbot target configured
    script, hosted = await _pair(monkeypatch, session_factory, world, "What is the capital of Finland?",
                                 [_route("simple")], targets={"reasoning": TARGETS["reasoning"]})
    assert script.error and hosted.error
    compare(script, hosted)
    assert _names(hosted) == ["classify", "gen_ai.chat"]  # fails before any hand-off span, like the script


async def test_paused_target(monkeypatch, session, session_factory, world):
    world["chatbot"].status = "paused"
    session.commit()
    script, hosted = await _pair(monkeypatch, session_factory, world, "What is the capital of Finland?",
                                 [_route("simple")], paused={"chatbot"})
    assert script.error and hosted.error and "paused" in hosted.error
    compare(script, hosted)


async def test_the_handoff_child_is_its_own_turn_linked_to_the_router_run(monkeypatch, session_factory, world):
    _, hosted = await _pair(monkeypatch, session_factory, world, "What is 17 * 23?", [_route("reasoning")])
    with session_factory() as s:
        router_run = s.scalar(select(HarnessRun).where(HarnessRun.agent_id == world["router"].id))
        child = s.scalar(select(HarnessRun).where(HarnessRun.parent_run_id == router_run.id))
        assert child.agent_id == world["reasoning"].id and child.traffic == "live"
