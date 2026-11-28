"""`add-config-first-agent-harness` tasks 5.3-5.6: the router driver - the routing step (mirroring
`test_classifier_router_agent.py`'s routing cases), rule resolution and the heuristic (table-driven against the
script and the untouched routing server), classify / short-circuit / unmatched, and hand-offs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select

from app import repo
from app.harness.drivers.router import heuristic_complexity, resolve_inline
from app.models import AgentTurn, HarnessRun
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, make_hosted, runtime, tool_call

AGENTS = Path(__file__).resolve().parents[3] / "agents"
sys.path.insert(0, str(AGENTS))
sys.path.insert(0, str(AGENTS.parent))  # the repository root (harness/connectors/routing_mcp)

import classifier_router_agent as script  # noqa: E402
from harness.connectors.routing_mcp import server as routing_server  # noqa: E402

ROUTES = yaml.safe_load((AGENTS.parent / "harness" / "connectors" / "routing_mcp" / "routes.yaml").read_text())
CLASSIFICATION = {"ag_news": {"label": "Sci-Tech", "confidence": 0.8}, "spam": {"label": "ham", "confidence": 0.9}}
SPAM = {"spam": {"label": "spam", "confidence": 0.95}, "ag_news": {"label": "World", "confidence": 0.5}}


def router_spec(**over) -> dict:
    spec = specs.reference("router")
    spec["driver"]["rules"] = {"inline": ROUTES["rules"], "default": ROUTES["default"]}
    spec["connectors"] = []
    spec["driver"]["handoff_targets"] = ["reasoning-agent-hosted", "chatbot-agent-hosted"]
    spec.update(over)
    return spec


@pytest.fixture
def world(session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    reasoning = make_hosted(session, specs.reference("reasoning"))
    chatbot = make_hosted(session, specs.reference("chatbot"))
    router = make_hosted(session, router_spec())
    return {"router": router, "reasoning": reasoning, "chatbot": chatbot}


def _route_reply(args: dict, **kw) -> Reply:
    return Reply("", model="ollama_chat/qwen3:8b", tool_calls=[tool_call("resolve_route", args)], **kw)


def _rt(session_factory, gw, classification=CLASSIFICATION, calls=None):
    return runtime(session_factory, gw, classifier_transport=classifier_transport(classification, calls))


def _run(session_factory, run_id):
    with session_factory() as s:
        return s.get(HarnessRun, run_id)


# ------------------------------------------------------------------ 5.3 routing step
async def test_the_routing_call_is_forced_onto_resolve_route_with_complexity(world, session_factory):
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "reasoning"}),
                      *[Reply("x") for _ in range(4)]])
    await _rt(session_factory, gw).invoke(world["router"].id, "Prove that 2+2=4")
    req = gw.requests[0]
    assert req["model"] == "classifier-router-agent-hosted__routing"
    assert req["tool_choice"] == {"type": "function", "function": {"name": "resolve_route"}}
    assert req["tools"][0]["function"]["parameters"]["required"] == ["classification", "complexity"]
    assert req["messages"][0] == {"role": "system", "content": script.ROUTING_SYSTEM_PROMPT}
    assert req["messages"][1]["content"] == f"Problem:\nProve that 2+2=4\n\nClassifier result:\n{json.dumps(CLASSIFICATION)}"


@pytest.mark.parametrize(
    "text",
    [
        '<think>route it</think>\n<tool_call>\n{"name": "resolve_route", "arguments": '
        '{"classification": {"spam": {"label": "ham"}}, "complexity": "simple"}}\n</tool_call>',
        '```json\n{"name": "resolve_route", "arguments": {"classification": {"spam": {"label": "ham"}}, "complexity": "simple"}}\n```',
        '{"name": "resolve_route", "parameters": {"classification": {"spam": {"label": "ham"}}, "complexity": "simple"}}',
        '{"name": "resolve_route", "arguments": "{\\"classification\\": {\\"spam\\": {\\"label\\": \\"ham\\"}}, \\"complexity\\": \\"simple\\"}"}',
    ],
)
async def test_a_text_written_tool_call_is_recovered_without_a_retry(world, session_factory, text):
    gw = FakeGateway([Reply(text, model="ollama_chat/qwen3:8b"), Reply("Helsinki.")])
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Hi there!")
    assert result.status == "ok" and result.output == "Helsinki."
    assert gw.requests[1]["model"] == "chatbot-agent-hosted__default"  # one routing call, then the chatbot


async def test_a_corrective_retry_then_success_sums_usage_on_one_routing_span(world, session_factory):
    gw = FakeGateway([Reply("The integral evaluates to 26."),
                      _route_reply({"classification": CLASSIFICATION, "complexity": "simple"}), Reply("hi!")])
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Hi there!")
    assert result.status == "ok"
    assert gw.requests[1]["messages"][-2:] == [
        {"role": "assistant", "content": "The integral evaluates to 26."},
        {"role": "user", "content": script.ROUTING_RETRY_PROMPT},
    ]
    spans = _run(session_factory, result.run_id).spans
    routing = [s for s in spans if s.get("kind") == "routing"]
    assert len(routing) == 1 and (routing[0]["prompt_tokens"], routing[0]["completion_tokens"]) == (20, 10)


async def test_a_model_that_never_calls_the_tool_fails_the_turn(world, session_factory):
    gw = FakeGateway([Reply("26"), Reply("still 26")])
    result = await _rt(session_factory, gw).invoke(world["router"].id, "x")
    assert result.status == "error" and "did not call resolve_route after 2 attempt(s)" in result.error
    assert "still 26" in result.error


async def test_the_models_complexity_is_added_with_its_source(world, session_factory):
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "simple"}), Reply("ok")])
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Prove it step by step")
    span = [s for s in _run(session_factory, result.run_id).spans if s["name"] == "handoff_to_chatbot_agent"][0]
    assert span["args"]["target_kind"] == "chatbot"  # the model said simple; the heuristic would say reasoning


@pytest.mark.parametrize("bad", [None, "", "medium"])
async def test_missing_complexity_falls_back_to_the_heuristic(world, session_factory, bad):
    args = {"classification": CLASSIFICATION}
    if bad is not None:
        args["complexity"] = bad
    gw = FakeGateway([_route_reply(args), Reply("Helsinki.")])
    result = await _rt(session_factory, gw).invoke(world["router"].id, "What is the capital of Finland?")
    assert result.output == "Helsinki."


async def test_an_empty_classification_argument_falls_back_to_the_classifier_result(world, session_factory):
    gw = FakeGateway([_route_reply({"classification": {}, "complexity": "simple"}), Reply("ok")])
    result = await _rt(session_factory, gw, classification=SPAM).invoke(world["router"].id, "buy now")
    assert result.output == ROUTES["rules"][0]["response"]  # the spam rule matched the classifier's own result


async def test_an_agent_system_prompt_is_appended_never_replacing_the_contract(session, world, session_factory):
    spec = router_spec(name="router-2", instructions={"system_prompt": "Be terse."})
    router = make_hosted(session, spec)
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "simple"}), Reply("ok")])
    await _rt(session_factory, gw).invoke(router.id, "hi")
    assert gw.requests[0]["messages"][0]["content"] == (
        f"{script.ROUTING_SYSTEM_PROMPT}\n\nAdditional instructions:\nBe terse."
    )


# ------------------------------------------------------------------ 5.4 rules and heuristic, table-driven
FIXTURES = [
    SPAM,
    {"spam": {"label": "spam", "confidence": 0.54}, "ag_news": {"label": "Sports", "confidence": 0.79}},
    {"ag_news": {"label": "World", "confidence": 0.7}},
    {"ag_news": {"label": "Business", "confidence": 0.7}},
    {"complexity": {"label": "simple", "confidence": 1.0}},
    {"complexity": {"label": "reasoning", "confidence": 1.0}, "ag_news": {"label": "Sports"}},
    {"other_task": {"label": "x"}},
    {},
]


@pytest.mark.parametrize("classification", FIXTURES)
def test_inline_resolution_equals_the_routing_server(classification):
    assert resolve_inline(classification, ROUTES["rules"], ROUTES["default"]) == routing_server.resolve(
        classification, ROUTES
    )


PROBLEMS = [
    "What is the capital of Finland?", "Who wrote Hamlet?", "Hi there!",
    "Evaluate the definite integral of 3x^2 from 0 to 2.", "What is 17 * 23?",
    "Compare the pros and cons of SQL and NoSQL databases.",
    "If a train leaves at 3pm going 60 mph, how many miles has it gone by 5pm?",
    "Why? How? When?", "x" * 300, "Write a function to sort a list", "Tell me a joke",
]


@pytest.mark.parametrize("problem", PROBLEMS)
def test_heuristic_equals_the_scripts(problem):
    assert heuristic_complexity(problem) == script.heuristic_complexity(problem)


# ------------------------------------------------------------------ 5.5 classify, short-circuit, unmatched
async def test_spam_is_short_circuited_without_a_further_model_call(world, session_factory):
    calls: list = []
    gw = FakeGateway([_route_reply({"classification": SPAM, "complexity": "simple"})])
    result = await _rt(session_factory, gw, classification=SPAM, calls=calls).invoke(world["router"].id, "WIN $$$")
    assert result.status == "ok" and result.output == ROUTES["rules"][0]["response"]
    assert len(gw.requests) == 1
    assert calls == [("http://classifier.local/classify", "WIN $$$")]
    spans = _run(session_factory, result.run_id).spans
    assert [s["name"] for s in spans] == ["classify", "gen_ai.chat", "short_circuit"]
    assert spans[0]["model"] == "http://classifier.local"
    assert json.loads(spans[1]["output"]) == {"action": "short_circuit", "response": ROUTES["rules"][0]["response"]}


async def test_an_unmatched_classification_is_an_error_never_a_guess(session, world, session_factory):
    spec = router_spec(name="router-3")
    spec["driver"]["rules"] = {"inline": [ROUTES["rules"][0]]}
    router = make_hosted(session, spec)
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "simple"})])
    result = await _rt(session_factory, gw).invoke(router.id, "hello")
    assert result.status == "error" and "no route matched" in result.error
    assert [s["name"] for s in _run(session_factory, result.run_id).spans] == ["classify", "gen_ai.chat"]


# ------------------------------------------------------------------ 5.6 hand-offs
async def test_the_target_records_its_own_turn(world, session_factory):
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "reasoning"}),
                      Reply("easy"), Reply("1. add"), Reply("4"), Reply("Final answer: 4")])
    result = await _rt(session_factory, gw).invoke(world["router"].id, "What is 2+2?")
    assert result.status == "ok" and result.output == "Final answer: 4"
    with session_factory() as s:
        router_turn = s.get(AgentTurn, result.turn_id)
        target_turns = list(s.scalars(select(AgentTurn).where(AgentTurn.agent_id == world["reasoning"].id)))
        assert len(target_turns) == 1 and target_turns[0].output == "Final answer: 4"
        assert target_turns[0].session_id != router_turn.session_id
        router_run = s.get(HarnessRun, result.run_id)
        child = s.scalar(select(HarnessRun).where(HarnessRun.parent_run_id == result.run_id))
        assert child.agent_id == world["reasoning"].id and child.depth == 1
        assert result.child_run_ids == [child.id]
        names = [sp["name"] for sp in router_run.spans]
        assert names == ["classify", "gen_ai.chat", "handoff_to_reasoning_agent"]
        handoff = router_run.spans[-1]
        assert handoff["args"]["target_agent"] == "reasoning-agent-hosted" and handoff["result"] == "Final answer: 4"
        assert router_turn.models == ["ollama_chat/qwen3:8b"]  # only the routing call is the router's own


async def test_a_paused_target_fails_the_handoff_visibly(session, world, session_factory):
    world["chatbot"].status = "paused"
    session.commit()
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "simple"})])
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Hi there!")
    assert result.status == "error" and "'chatbot-agent-hosted'" in result.error and "paused" in result.error
    span = _run(session_factory, result.run_id).spans[-1]
    assert span["name"] == "handoff_to_chatbot_agent" and span["error"] and span["args"]["target_agent"] == "chatbot-agent-hosted"


async def test_a_failed_target_fails_the_router(world, session_factory):
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "simple"}),
                      Reply(status=500, error="down")])
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Hi there!")
    assert result.status == "error" and "ended with status error" in result.error


async def test_handoff_depth_is_bounded(session, world, session_factory):
    spec = router_spec(name="router-4", budgets={"max_handoff_depth": 0})
    router = make_hosted(session, spec)
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "simple"})])
    result = await _rt(session_factory, gw).invoke(router.id, "Hi there!")
    assert result.status == "budget_exceeded" and "max_handoff_depth" in result.error
    assert len(gw.requests) == 1


async def test_a_disallowed_target_kind_is_an_error(session, world, session_factory):
    spec = router_spec(name="router-5")
    spec["driver"]["handoff_kinds"] = ["reasoning"]
    spec["driver"]["handoff_targets"] = ["reasoning-agent-hosted"]
    # A decision (e.g. from a connector's rules) asking for a kind this router does not allow - never guessed.
    spec["driver"]["rules"] = {"inline": [{"task": "ag_news", "label": "*", "action": "handoff", "target_kind": "chatbot"}]}
    router = make_hosted(session, spec)  # bypasses validation, as a connector's rules would
    gw = FakeGateway([_route_reply({"classification": CLASSIFICATION, "complexity": "simple"})])
    result = await _rt(session_factory, gw).invoke(router.id, "Hi there!")
    assert result.status == "error" and "wants a 'chatbot' hand-off target" in result.error
    assert len(gw.requests) == 1
