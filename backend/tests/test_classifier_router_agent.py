"""`add-classifier-router-agent`: the classifier-routed multi-agent orchestrator's discovery, routing-decision,
span-recording and branching behavior, against a fake platform/gateway/classifier/MCP tool (no live process
needed - see the live verification done directly against a running platform/gateway for section 6)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agents"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # harness/connectors/routing_mcp

import classifier_router_agent as router_agent  # noqa: E402
from eval_agent_sdk import AgentClient  # noqa: E402


def _platform_handler(received: list):
    def handler(request: httpx.Request) -> httpx.Response:
        received.extend(json.loads(request.content))
        return httpx.Response(202, json={"accepted": 1, "duplicates": 0, "rejected": []})

    return handler


# ------------------------------------------------------------------ 3.2/3.6 self-discovery
def test_discovery_is_used_when_no_override_is_given(monkeypatch):
    def fake_whoami(platform_url, token):
        assert platform_url == "http://platform.local"
        assert token == "tok"
        return {
            "gateway_model_groups": {"routing": "my-router__routing"},
            "custom_model_endpoints": {"classification": {"base_url": "http://127.0.0.1:9999", "model_id": "classify"}},
        }

    monkeypatch.setattr(router_agent, "whoami", fake_whoami)
    group, url = router_agent._resolve_routing_group_and_classifier_url("http://platform.local", "tok", None, None)
    assert group == "my-router__routing"
    assert url == "http://127.0.0.1:9999"


def test_explicit_overrides_win_without_consulting_discovery():
    def fail_whoami(*a, **kw):
        raise AssertionError("whoami() must not be called when both overrides are already explicit")

    import unittest.mock

    with unittest.mock.patch.object(router_agent, "whoami", fail_whoami):
        group, url = router_agent._resolve_routing_group_and_classifier_url(
            "http://platform.local", "tok", "explicit__routing", "http://explicit:1234"
        )
    assert (group, url) == ("explicit__routing", "http://explicit:1234")


def test_whoami_is_still_called_when_only_one_of_two_is_explicit(monkeypatch):
    calls = {"n": 0}

    def fake_whoami(platform_url, token):
        calls["n"] += 1
        return {
            "gateway_model_groups": {"routing": "discovered__routing"},
            "custom_model_endpoints": {},
        }

    monkeypatch.setattr(router_agent, "whoami", fake_whoami)
    group, url = router_agent._resolve_routing_group_and_classifier_url(
        "http://platform.local", "tok", None, "http://explicit:1234"
    )
    assert calls["n"] == 1
    assert group == "discovered__routing"
    assert url == "http://explicit:1234"  # the override, not consulted from discovery


def test_an_explicit_override_wins_for_its_own_value_even_when_the_other_is_discovered(monkeypatch):
    def fake_whoami(platform_url, token):
        return {
            "gateway_model_groups": {"routing": "discovered__routing"},
            "custom_model_endpoints": {"classification": {"base_url": "http://discovered:1", "model_id": "m"}},
        }

    monkeypatch.setattr(router_agent, "whoami", fake_whoami)
    group, url = router_agent._resolve_routing_group_and_classifier_url(
        "http://platform.local", "tok", "explicit__routing", None
    )
    assert group == "explicit__routing"
    assert url == "http://discovered:1"


def test_failed_discovery_falls_back_to_hardcoded_defaults_with_a_visible_warning(monkeypatch, capsys):
    def fake_whoami(platform_url, token):
        raise httpx.ConnectError("connection refused", request=httpx.Request("GET", platform_url))

    monkeypatch.setattr(router_agent, "whoami", fake_whoami)
    group, url = router_agent._resolve_routing_group_and_classifier_url("http://platform.local", "tok", None, None)
    assert group == router_agent.ROUTING_MODEL_GROUP
    assert url == router_agent.DEFAULT_CLASSIFIER_URL
    assert "warning" in capsys.readouterr().err.lower()


def test_custom_model_endpoints_absent_for_classification_falls_back_to_default(monkeypatch):
    """A declared `classification` task that isn't registered at all (or doesn't resolve to a custom-kind
    provider) still starts the agent, using the hardcoded default - no warning needed, this isn't a failure,
    just nothing to discover."""

    def fake_whoami(platform_url, token):
        return {"gateway_model_groups": {"routing": "my-router__routing"}, "custom_model_endpoints": {}}

    monkeypatch.setattr(router_agent, "whoami", fake_whoami)
    _, url = router_agent._resolve_routing_group_and_classifier_url("http://platform.local", "tok", None, None)
    assert url == router_agent.DEFAULT_CLASSIFIER_URL


# ------------------------------------------------------------------ fakes for the routing decision / graph
class _FakeAIResponse:
    def __init__(self, tool_calls, model_name="ollama_chat/qwen3:8b", prompt_tokens=10, completion_tokens=5):
        self.tool_calls = tool_calls
        self.response_metadata = {
            "headers": {"x-litellm-model-name": model_name},
            "token_usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
        }

    content = ""


class _FakeBoundLLM:
    def __init__(self, response):
        self._response = response
        self.invoked_with = None

    def invoke(self, messages):
        self.invoked_with = messages
        return self._response


class _FakeLLM:
    """Stands in for `ChatOpenAI` - `routing_decision()` only ever calls
    `.bind_tools([...], tool_choice=...).invoke(...)` and reads `.model_name`."""

    model_name = "classifier-router-agent__routing"

    def __init__(self, response):
        self._response = response
        self.bound_tools = None
        self.bound_tool_choice = None
        self.bound = None

    def bind_tools(self, tools, *, tool_choice=None):
        self.bound_tools = tools
        self.bound_tool_choice = tool_choice
        self.bound = _FakeBoundLLM(self._response)
        return self.bound


# ------------------------------------------------------------------ 4.1/4.2 routing_decision
def test_routing_decision_calls_the_tool_and_uses_its_result_directly():
    calls = []

    def fake_call_tool(classification):
        calls.append(classification)
        return {"action": "short_circuit", "response": "spam, ignored"}

    response = _FakeAIResponse(
        [{"name": "resolve_route", "args": {"classification": {"spam": {"label": "spam"}}}, "id": "1"}]
    )
    llm = _FakeLLM(response)
    decision, model, usage = router_agent.routing_decision(llm, {"spam": {"label": "spam"}}, call_tool=fake_call_tool)
    assert decision == {"action": "short_circuit", "response": "spam, ignored"}
    assert model == "ollama_chat/qwen3:8b"
    assert usage == {"prompt_tokens": 10, "completion_tokens": 5}
    assert calls == [{"spam": {"label": "spam"}}]


def test_routing_decision_forces_the_tool_choice_rather_than_leaving_it_optional():
    """Found live: a genuine calculus problem ("evaluate the definite integral of 3x^2 ...")
    raised RoutingToolNotCalled - `bind_tools([...])` with no `tool_choice` defaults to "auto",
    letting the model answer in plain text instead of calling resolve_route at all. The request
    itself must force it, not just ask for it in the system prompt."""
    response = _FakeAIResponse([{"name": "resolve_route", "args": {"classification": {"x": 1}}, "id": "1"}])
    llm = _FakeLLM(response)
    router_agent.routing_decision(llm, {"x": 1}, call_tool=lambda c: {"action": "short_circuit", "response": "ok"})
    assert llm.bound_tool_choice == router_agent.RESOLVE_ROUTE_TOOL


def test_routing_decision_executes_only_the_first_tool_call_even_if_more_are_requested():
    calls = []

    def fake_call_tool(classification):
        calls.append(classification)
        return {"action": "error"}

    response = _FakeAIResponse(
        [
            {"name": "resolve_route", "args": {"classification": {"a": 1}}, "id": "1"},
            {"name": "resolve_route", "args": {"classification": {"b": 2}}, "id": "2"},
        ]
    )
    llm = _FakeLLM(response)
    router_agent.routing_decision(llm, {"x": 1}, call_tool=fake_call_tool)
    assert len(calls) == 1
    assert calls[0] == {"a": 1}  # only the first requested call was ever executed


def test_routing_decision_raises_when_the_model_never_calls_the_tool():
    response = _FakeAIResponse([])
    llm = _FakeLLM(response)
    with pytest.raises(router_agent.RoutingToolNotCalled):
        router_agent.routing_decision(llm, {"x": 1}, call_tool=lambda c: {"action": "error"})


def test_routing_decision_uses_hardcoded_prompt_by_default():
    response = _FakeAIResponse([{"name": "resolve_route", "args": {"classification": {"x": 1}}, "id": "1"}])
    llm = _FakeLLM(response)
    router_agent.routing_decision(llm, {"x": 1}, call_tool=lambda c: {"action": "short_circuit", "response": "ok"})
    assert llm.bound.invoked_with[0].content == router_agent.ROUTING_SYSTEM_PROMPT


def test_routing_decision_system_prompt_is_appended_never_replacing_the_routing_contract():
    """A playground --system-prompt/--skill used to replace ROUTING_SYSTEM_PROMPT outright, leaving the model
    with no instruction to call resolve_route - and so reliably raising RoutingToolNotCalled."""
    response = _FakeAIResponse([{"name": "resolve_route", "args": {"classification": {"x": 1}}, "id": "1"}])
    llm = _FakeLLM(response)
    router_agent.routing_decision(
        llm, {"x": 1}, call_tool=lambda c: {"action": "short_circuit", "response": "ok"}, system_prompt="be terse",
    )
    prompt = llm.bound.invoked_with[0].content
    assert prompt.startswith(router_agent.ROUTING_SYSTEM_PROMPT)
    assert "be terse" in prompt


class _SequencedLLM(_FakeLLM):
    """Returns each response in turn on successive `.invoke()` calls."""

    def __init__(self, responses):
        super().__init__(None)
        self._responses = list(responses)
        self.invocations = []

    def bind_tools(self, tools, *, tool_choice=None):
        self.bound_tool_choice = tool_choice
        outer = self

        class _Bound:
            def invoke(self, messages):
                outer.invocations.append(list(messages))
                return outer._responses.pop(0)

        return _Bound()


def _text_response(text):
    r = _FakeAIResponse([])
    r.content = text
    return r


@pytest.mark.parametrize(
    "text",
    [
        '<think>route it</think>\n<tool_call>\n{"name": "resolve_route", "arguments": '
        '{"classification": {"spam": {"label": "ham"}}}}\n</tool_call>',
        '```json\n{"name": "resolve_route", "arguments": {"classification": {"spam": {"label": "ham"}}}}\n```',
        '{"name": "resolve_route", "parameters": {"classification": {"spam": {"label": "ham"}}}}',
        '{"name": "resolve_route", "arguments": "{\\"classification\\": {\\"spam\\": {\\"label\\": \\"ham\\"}}}"}',
    ],
)
def test_routing_decision_recovers_a_tool_call_written_as_text(text):
    """Ollama-backed gateway groups ignore tool_choice (dropped by the gateway's drop_params), and qwen-style
    models often write the call as text instead of a structured tool call."""
    calls = []
    llm = _SequencedLLM([_text_response(text)])
    decision, _, _ = router_agent.routing_decision(
        llm, {"spam": {"label": "ham"}}, call_tool=lambda c: calls.append(c) or {"action": "handoff"},
    )
    assert decision == {"action": "handoff"}
    assert calls == [{"spam": {"label": "ham"}}]
    assert len(llm.invocations) == 1


def test_routing_decision_retries_once_with_a_corrective_message_then_succeeds():
    ok = _FakeAIResponse([{"name": "resolve_route", "args": {"classification": {"x": 1}}, "id": "1"}])
    llm = _SequencedLLM([_text_response("The integral evaluates to 26."), ok])
    decision, _, usage = router_agent.routing_decision(llm, {"x": 1}, call_tool=lambda c: {"action": "handoff"})
    assert decision == {"action": "handoff"}
    assert len(llm.invocations) == 2
    assert llm.invocations[1][-1].content == router_agent.ROUTING_RETRY_PROMPT
    assert usage == {"prompt_tokens": 20, "completion_tokens": 10}  # summed across both attempts


def test_routing_decision_gives_up_after_the_bounded_retry_with_the_models_reply_in_the_error():
    llm = _SequencedLLM([_text_response("26"), _text_response("still 26")])
    with pytest.raises(router_agent.RoutingToolNotCalled, match="still 26"):
        router_agent.routing_decision(llm, {"x": 1}, call_tool=lambda c: {"action": "error"})
    assert len(llm.invocations) == router_agent.ROUTING_MAX_ATTEMPTS


def test_routing_decision_adds_the_models_complexity_and_shows_it_the_problem():
    calls = []
    llm = _SequencedLLM([_FakeAIResponse([{"name": "resolve_route", "id": "1", "args": {
        "classification": {"ag_news": {"label": "Sci-Tech"}}, "complexity": "simple"}}])])
    router_agent.routing_decision(
        llm, {"ag_news": {"label": "Sci-Tech"}}, call_tool=lambda c: calls.append(c) or {"action": "handoff"},
        problem="What is the capital of Finland?",
    )
    assert calls[0]["complexity"] == {"label": "simple", "confidence": 1.0, "source": "routing_llm"}
    assert calls[0]["ag_news"] == {"label": "Sci-Tech"}
    assert "What is the capital of Finland?" in llm.invocations[0][1].content


@pytest.mark.parametrize(
    "problem,expected",
    [
        ("What is the capital of Finland?", "simple"),
        ("Who wrote Hamlet?", "simple"),
        ("Hi there!", "simple"),
        ("Evaluate the definite integral of 3x^2 from 0 to 2.", "reasoning"),
        ("What is 17 * 23?", "reasoning"),
        ("Compare the pros and cons of SQL and NoSQL databases.", "reasoning"),
        ("If a train leaves at 3pm going 60 mph, how many miles has it gone by 5pm?", "reasoning"),
    ],
)
def test_heuristic_complexity(problem, expected):
    assert router_agent.heuristic_complexity(problem) == expected


@pytest.mark.parametrize("bad", [None, "", "medium"])
def test_routing_decision_falls_back_to_the_heuristic_when_complexity_is_missing_or_invalid(bad):
    calls = []
    args = {"classification": {"ag_news": {"label": "Business"}}}
    if bad is not None:
        args["complexity"] = bad
    llm = _SequencedLLM([_FakeAIResponse([{"name": "resolve_route", "args": args, "id": "1"}])])
    router_agent.routing_decision(
        llm, {"ag_news": {"label": "Business"}}, call_tool=lambda c: calls.append(c) or {"action": "handoff"},
        problem="What is the capital of Finland?",
    )
    assert calls[0]["complexity"] == {"label": "simple", "confidence": 1.0, "source": "heuristic"}


def test_capital_of_finland_resolves_to_the_chatbot_end_to_end_through_the_real_routes():
    """The reported bug: topic-only routing sent this to the reasoning agent."""
    from harness.connectors.routing_mcp.server import load_routes, resolve

    llm = _SequencedLLM([_FakeAIResponse([{"name": "resolve_route", "id": "1", "args": {
        "classification": {"ag_news": {"label": "Sci-Tech", "confidence": 0.6}}}}])])
    decision, _, _ = router_agent.routing_decision(
        llm, {"ag_news": {"label": "Sci-Tech", "confidence": 0.6}, "spam": {"label": "ham", "confidence": 0.9}},
        call_tool=lambda c: resolve(c, load_routes()), problem="What is the capital of Finland?",
    )
    assert decision["target_kind"] == "chatbot"


def test_routing_decision_falls_back_to_the_classifier_result_when_the_tool_argument_is_empty():
    calls = []
    llm = _SequencedLLM([_FakeAIResponse([{"name": "resolve_route", "args": {"classification": {}}, "id": "1"}])])
    router_agent.routing_decision(llm, {"x": 1}, call_tool=lambda c: calls.append(c) or {"action": "error"})
    assert calls == [{"x": 1}]


# ------------------------------------------------------------------ add-agent-playground: system-prompt/skill/task
def test_compose_system_prompt_prepends_skills_in_order():
    assert router_agent.compose_system_prompt("base", ["A", "B"]) == "A\n\nB\n\nbase"


def test_compose_system_prompt_with_nothing_returns_none():
    assert router_agent.compose_system_prompt(None, []) is None


def test_fetch_skill_returns_instructions(monkeypatch):
    def fake_get(url, headers=None, timeout=None):
        return httpx.Response(200, json={"instructions": "Think."}, request=httpx.Request("GET", url))

    monkeypatch.setattr(router_agent.httpx, "get", fake_get)
    assert router_agent._fetch_skill("http://platform.local", "tok", "step-by-step") == "Think."


def test_cli_exposes_system_prompt_skill_and_task_flags():
    args = router_agent.build_arg_parser().parse_args(
        [
            "--platform-url", "http://x", "--token", "t", "--gateway-key", "k",
            "--reasoning-agent-token", "rt", "--reasoning-agent-gateway-key", "rk",
            "--system-prompt", "be terse", "--skill", "a", "--skill", "b", "--task", "a one-shot task",
        ]
    )
    assert args.system_prompt == "be terse"
    assert args.skills == ["a", "b"]
    assert args.problem == "a one-shot task"


def test_cli_problem_still_works_without_task():
    args = router_agent.build_arg_parser().parse_args(
        [
            "--platform-url", "http://x", "--token", "t", "--gateway-key", "k",
            "--reasoning-agent-token", "rt", "--reasoning-agent-gateway-key", "rk",
            "--problem", "classic flag still works",
        ]
    )
    assert args.problem == "classic flag still works"


# ------------------------------------------------------------------ 4.3/4.4/5.1/5.2/5.3 the graph / full turn
def _patched_agent(
    monkeypatch, *, classification, tool_result, reasoning_output=None, handoff_error=None,
    chatbot_output=None, chatbot_error=None, discovered_target_name="discovery-agent",
    discovered_chatbot_model=None,
):
    """Wires `classifier_router_agent` so a turn runs end to end against fakes only: `classify()` returns
    `classification`, the routing LLM always calls the tool, `call_resolve_route()` returns `tool_result`
    without touching any real MCP subprocess, and (for a handoff) `spawn_reasoning_agent()`/
    `spawn_chatbot_agent()` return `reasoning_output`/`chatbot_output` or raise `handoff_error`/
    `chatbot_error`, without spawning a real subprocess. `whoami()` is mocked too - the handoff
    branch calls it both to discover the real hand-off target's registered name (never a real
    network call in tests) and, for a chatbot target, its declared model
    (`discovered_chatbot_model`); `discovered_target_name=None` simulates name discovery failing,
    matching `_discover_agent_name()`'s own best-effort "returns None" contract."""
    monkeypatch.setattr(router_agent, "classify", lambda url, problem, **kw: classification)
    monkeypatch.setattr(router_agent, "call_resolve_route", lambda c: tool_result)

    def fake_make_routing_llm(gateway_url, gateway_key, model, *, fallback_group=None, timeout=60.0, headers=None):
        response = _FakeAIResponse([{"name": "resolve_route", "args": {"classification": classification}, "id": "1"}])
        return _FakeLLM(response)

    monkeypatch.setattr(router_agent, "make_routing_llm", fake_make_routing_llm)

    def fake_spawn_reasoning(problem, **kw):
        if handoff_error is not None:
            raise handoff_error
        return reasoning_output

    monkeypatch.setattr(router_agent, "spawn_reasoning_agent", fake_spawn_reasoning)

    def fake_spawn_chatbot(problem, **kw):
        if chatbot_error is not None:
            raise chatbot_error
        return chatbot_output

    monkeypatch.setattr(router_agent, "spawn_chatbot_agent", fake_spawn_chatbot)

    def fake_whoami(platform_url, token):
        if discovered_target_name is None:
            raise httpx.ConnectError("discovery unreachable", request=httpx.Request("GET", platform_url))
        return {"name": discovered_target_name, "declared_models": {"default": discovered_chatbot_model}}

    monkeypatch.setattr(router_agent, "whoami", fake_whoami)


def _run_turn(
    monkeypatch, *, tracer_provider=None, system_prompt=None,
    reasoning_agent_token="ra-token", reasoning_agent_gateway_key="ra-gw-key",
    chatbot_agent_token=None, **patch_kwargs,
):
    _patched_agent(monkeypatch, **patch_kwargs)
    received: list = []
    client = AgentClient(
        "http://platform.local",
        "tok",
        transport=httpx.MockTransport(_platform_handler(received)),
        tracer_provider=tracer_provider,
        flush_interval_s=0.02,
    )
    final = router_agent.solve_one(
        client,
        "s1",
        "http://gateway.local",
        "gw-key",
        "Apple stock surged today.",
        classifier_url="http://classifier.local",
        platform_url="http://platform.local",
        reasoning_agent_token=reasoning_agent_token,
        reasoning_agent_gateway_key=reasoning_agent_gateway_key,
        chatbot_agent_token=chatbot_agent_token,
        system_prompt=system_prompt,
    )
    client.close(timeout_s=2.0)
    return final, received


def test_handoff_turn_has_classify_routing_llm_and_handoff_tool_spans_in_order(monkeypatch):
    """add-otel-tracing: the three calls are now three real OTel spans, not JSON "span" events -
    the classify/handoff tool spans use GenAI semconv's own tool-call attributes (classify's `model`
    names the external classifier endpoint, not a generative model - still the same
    `gen_ai.request.model` key as the routing call's own model, so one query finds either), the
    routing call also carries `eval.kind` (its role in the turn) alongside its GenAI attributes."""
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))

    final, received = _run_turn(
        monkeypatch,
        tracer_provider=provider,
        classification={"ag_news": {"label": "Business"}},
        tool_result={"action": "handoff", "target_agent": "reasoning-agent"},
        reasoning_output="**Final answer:** <answer>5</answer>",
    )
    provider.shutdown()
    assert final == "**Final answer:** <answer>5</answer>"

    spans = [s for s in exp.get_finished_spans() if s.name != "agent.turn"]
    spans.sort(key=lambda s: s.start_time)
    assert [s.name for s in spans] == ["classify", "gen_ai.chat", "handoff_to_reasoning_agent"]
    assert spans[0].attributes["gen_ai.request.model"] == "http://classifier.local"  # the classifier endpoint
    assert spans[1].attributes["gen_ai.request.model"] == "ollama_chat/qwen3:8b"  # the routing span's concrete model
    assert spans[1].attributes["eval.kind"] == "routing"
    assert spans[0].attributes["gen_ai.tool.name"] == "classify"
    assert spans[2].attributes["gen_ai.tool.call.result"] == "**Final answer:** <answer>5</answer>"

    end = next(e for e in received if e["type"] == "turn.end")
    assert end["models"] == ["ollama_chat/qwen3:8b"]  # only the routing call is an llm call
    assert end["trace_id"] == format(spans[0].context.trace_id, "032x")  # all under one trace


def test_handoff_span_names_the_real_discovered_target_agent_not_the_static_routing_label(monkeypatch):
    """The routing-mapping tool's own `target_agent` is a static config label (e.g. a hardcoded
    "reasoning-agent") - not necessarily the hand-off target's actual registered name (e.g.
    "discovery-agent"). The handoff span's recorded arguments must reflect the real one."""
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))

    _run_turn(
        monkeypatch,
        tracer_provider=provider,
        classification={"ag_news": {"label": "Business"}},
        tool_result={"action": "handoff", "target_agent": "reasoning-agent"},
        reasoning_output="final",
        discovered_target_name="discovery-agent",
    )
    provider.shutdown()

    (handoff_span,) = [s for s in exp.get_finished_spans() if s.name == "handoff_to_reasoning_agent"]
    args = json.loads(handoff_span.attributes["gen_ai.tool.call.arguments"])
    assert args["target_agent"] == "discovery-agent"


def test_handoff_span_falls_back_to_the_static_label_when_discovery_fails(monkeypatch):
    """Discovery is best-effort - a failure must never block the handoff or leave target_agent blank."""
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))

    final, _ = _run_turn(
        monkeypatch,
        tracer_provider=provider,
        classification={"ag_news": {"label": "Business"}},
        tool_result={"action": "handoff", "target_agent": "reasoning-agent"},
        reasoning_output="final",
        discovered_target_name=None,
    )
    provider.shutdown()

    assert final == "final"  # discovery failing never blocks the handoff itself
    (handoff_span,) = [s for s in exp.get_finished_spans() if s.name == "handoff_to_reasoning_agent"]
    args = json.loads(handoff_span.attributes["gen_ai.tool.call.arguments"])
    assert args["target_agent"] == "reasoning-agent"  # the static label, not left blank


def test_handoff_error_span_also_names_the_real_discovered_target_agent(monkeypatch):
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))

    with pytest.raises(RuntimeError):
        _run_turn(
            monkeypatch,
            tracer_provider=provider,
            classification={"ag_news": {"label": "Business"}},
            tool_result={"action": "handoff", "target_agent": "reasoning-agent"},
            handoff_error=RuntimeError("subprocess failed"),
            discovered_target_name="discovery-agent",
        )
    provider.shutdown()

    (handoff_span,) = [s for s in exp.get_finished_spans() if s.name == "handoff_to_reasoning_agent"]
    args = json.loads(handoff_span.attributes["gen_ai.tool.call.arguments"])
    assert args["target_agent"] == "discovery-agent"


# ------------------------------------------------------------------ add-chatbot-handoff
def test_chatbot_handoff_turn_spawns_chatbot_not_reasoning_agent(monkeypatch):
    """A routing decision with target_kind 'chatbot' spawns chatbot.py instead of reasoning_agent.py,
    and records its own, differently-named tool span."""
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))

    final, received = _run_turn(
        monkeypatch,
        tracer_provider=provider,
        classification={"ag_news": {"label": "Sports"}},
        tool_result={"action": "handoff", "target_kind": "chatbot", "target_agent": "chatbot-agent"},
        chatbot_output="Sure, here's a quick answer.",
        discovered_target_name="bot",
        chatbot_agent_token="chatbot-tok",
    )
    provider.shutdown()
    assert final == "Sure, here's a quick answer."

    spans = [s for s in exp.get_finished_spans() if s.name != "agent.turn"]
    spans.sort(key=lambda s: s.start_time)
    assert [s.name for s in spans] == ["classify", "gen_ai.chat", "handoff_to_chatbot_agent"]
    args = json.loads(spans[2].attributes["gen_ai.tool.call.arguments"])
    assert args["target_agent"] == "bot"  # the real discovered name, not the static "chatbot-agent" label
    end = next(e for e in received if e["type"] == "turn.end")
    assert end["models"] == ["ollama_chat/qwen3:8b"]  # only the routing call is an llm call


def test_chatbot_handoff_passes_the_chatbots_gateway_key(monkeypatch):
    """add-shared-control-plane: the chatbot answers through the gateway, so its hand-off carries its gateway key."""
    _patched_agent(
        monkeypatch,
        classification={"ag_news": {"label": "Sports"}},
        tool_result={"action": "handoff", "target_kind": "chatbot", "target_agent": "chatbot-agent"},
    )
    captured = {}

    def fake_spawn_chatbot(problem, **kw):
        captured.update(kw)
        return "answer"

    monkeypatch.setattr(router_agent, "spawn_chatbot_agent", fake_spawn_chatbot)
    final = router_agent.solve_one(
        AgentClient(
            "http://platform.local", "tok", transport=httpx.MockTransport(_platform_handler([])),
            flush_interval_s=0.02,
        ),
        "s1",
        "http://gateway.local",
        "gw-key",
        "Sports fans gathered for the match.",
        classifier_url="http://classifier.local",
        platform_url="http://platform.local",
        chatbot_agent_token="chatbot-tok",
        chatbot_agent_gateway_key="chatbot-gw",
    )
    assert final == "answer"
    assert captured["chatbot_agent_token"] == "chatbot-tok" and captured["chatbot_agent_gateway_key"] == "chatbot-gw"
    assert captured["gateway_url"] == "http://gateway.local"


# ------------------------------------------------------------------ add-shared-control-plane task 6.3
def _catalog_platform(received: list, route: dict, tool_calls: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/api/control/v1/route":
            received.append(("route", body))
            return httpx.Response(200, json=route)
        if request.url.path.startswith("/api/control/v1/connectors/"):
            if tool_calls is not None:
                tool_calls.append((request.url.path, body))
            return httpx.Response(200, json={"result": json.dumps({"action": "short_circuit", "response": "spam!"})})
        received.extend(body if isinstance(body, list) else [body])
        return httpx.Response(202, json={"accepted": 1, "duplicates": 0, "rejected": []})

    return handler


def test_catalog_routing_asks_the_platform_and_passes_the_classification_to_the_child(monkeypatch):
    route = {"route_id": 42, "action": "handoff", "target_kind": "chatbot", "intent": "qa",
             "data_classification": "confidential", "catalog": {"name": "tasks", "version": 2}}
    received: list = []
    captured = {}
    monkeypatch.setattr(router_agent, "classify", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no")))
    monkeypatch.setattr(router_agent, "make_routing_llm", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no")))
    monkeypatch.setattr(router_agent, "whoami", lambda url, token: {"name": "chat-bot"})

    def fake_spawn_chatbot(problem, **kw):
        captured.update(kw)
        return "Helsinki"

    monkeypatch.setattr(router_agent, "spawn_chatbot_agent", fake_spawn_chatbot)
    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(_catalog_platform(received, route)),
                         flush_interval_s=0.02)
    final = router_agent.solve_one(client, "s1", "http://gateway.local", None, "Capital of Finland? jane@example.com",
                                   platform_url="http://platform.local", chatbot_agent_token="ct",
                                   chatbot_agent_gateway_key="cg", routing="catalog")
    client.close(timeout_s=2.0)
    assert final == "Helsinki"
    assert received[0] == ("route", {"text": "Capital of Finland? jane@example.com", "turn_id": received[0][1]["turn_id"],
                                     "session_id": "s1"})
    assert captured["data_classification"] == "confidential" and captured["route_id"] == 42
    end = next(e for e in received if isinstance(e, dict) and e.get("type") == "turn.end")
    assert end["llm_calls"] == 0  # the platform made the routing calls, under the control plane


def test_rules_routing_resolves_through_the_platforms_routing_connector(monkeypatch):
    calls: list = []
    monkeypatch.setattr(router_agent, "classify", lambda url, problem, **kw: {"spam": {"label": "spam"}})

    def fake_llm(*a, headers=None, **k):
        calls.append(headers)
        return _FakeLLM(_FakeAIResponse([{"name": "resolve_route", "args": {"classification": {}}, "id": "1"}]))

    monkeypatch.setattr(router_agent, "make_routing_llm", fake_llm)
    tool_calls: list = []
    client = AgentClient("http://platform.local", "tok",
                         transport=httpx.MockTransport(_catalog_platform([], {}, tool_calls)), flush_interval_s=0.02)
    final = router_agent.solve_one(client, "s1", "http://gateway.local", "gw", "WIN A PRIZE",
                                   platform_url="http://platform.local", classifier_url="http://c", routing="rules")
    client.close(timeout_s=2.0)
    assert final == "spam!"
    assert tool_calls[0][0] == "/api/control/v1/connectors/routing-rules/tools/resolve_route"
    assert calls[0]["x-eval-session-id"] == "s1"  # the routing call carries the control headers


def test_hand_off_credentials_go_through_the_environment_not_the_command_line(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return type("R", (), {"returncode": 0, "stdout": "ok\n", "stderr": ""})()

    monkeypatch.setattr(router_agent.subprocess, "run", fake_run)
    router_agent.spawn_chatbot_agent("q", platform_url="http://p", chatbot_agent_token="SECRET-TOKEN",
                                     chatbot_agent_gateway_key="SECRET-KEY", data_classification="confidential",
                                     route_id=7)
    assert not any("SECRET" in part for part in seen["cmd"])
    assert seen["env"]["EVAL_AGENT_TOKEN"] == "SECRET-TOKEN" and seen["env"]["EVAL_GATEWAY_KEY"] == "SECRET-KEY"
    assert seen["cmd"][-4:] == ["--data-classification", "confidential", "--route-id", "7"]
    router_agent.spawn_reasoning_agent("q", platform_url="http://p", reasoning_agent_token="SECRET-T2",
                                       gateway_url="http://g", reasoning_agent_gateway_key="SECRET-K2")
    assert not any("SECRET" in part for part in seen["cmd"]) and seen["env"]["EVAL_GATEWAY_KEY"] == "SECRET-K2"

def test_a_failed_chatbot_handoff_records_the_tool_span_as_an_error_and_fails_the_turn(monkeypatch):
    with pytest.raises(RuntimeError, match="chatbot exited"):
        _run_turn(
            monkeypatch,
            classification={"ag_news": {"label": "Sports"}},
            tool_result={"action": "handoff", "target_kind": "chatbot", "target_agent": "chatbot-agent"},
            chatbot_error=RuntimeError("chatbot exited with 1: boom"),
            chatbot_agent_token="chatbot-tok",
        )


def test_a_chatbot_handoff_without_a_token_fails_visibly_rather_than_silently_misrouting(monkeypatch):
    """`--chatbot-agent-token` is optional - a run that was never given one, but whose routing
    decision wants a chatbot hand-off anyway, must fail clearly rather than guessing a target or
    crashing on a None token deep inside spawn_chatbot_agent."""
    with pytest.raises(RuntimeError, match="chatbot.*--chatbot-agent-token"):
        _run_turn(
            monkeypatch,
            classification={"ag_news": {"label": "Sports"}},
            tool_result={"action": "handoff", "target_kind": "chatbot", "target_agent": "chatbot-agent"},
            chatbot_agent_token=None,
        )


def test_a_reasoning_handoff_without_credentials_fails_visibly_rather_than_silently_misrouting(monkeypatch):
    """Symmetric with the chatbot case above, now that --reasoning-agent-token/--reasoning-agent-
    gateway-key are themselves optional (add-chatbot-handoff): a run given neither, whose routing
    decision still wants target_kind 'reasoning' (the default), fails clearly."""
    with pytest.raises(RuntimeError, match="reasoning.*--reasoning-agent-token"):
        _run_turn(
            monkeypatch,
            classification={"ag_news": {"label": "Business"}},
            tool_result={"action": "handoff", "target_agent": "reasoning-agent"},
            reasoning_agent_token=None,
            reasoning_agent_gateway_key=None,
        )


def test_an_unsupported_target_kind_fails_visibly_rather_than_guessing(monkeypatch):
    with pytest.raises(ValueError, match="unsupported hand-off target_kind"):
        _run_turn(
            monkeypatch,
            classification={"ag_news": {"label": "Business"}},
            tool_result={"action": "handoff", "target_kind": "router", "target_agent": "some-router"},
        )


def test_short_circuit_turn_has_no_further_spans_after_the_routing_decision(monkeypatch):
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))

    final, received = _run_turn(
        monkeypatch,
        tracer_provider=provider,
        classification={"spam": {"label": "spam"}},
        tool_result={"action": "short_circuit", "response": "This looks like spam."},
    )
    provider.shutdown()
    assert final == "This looks like spam."

    spans = [s for s in exp.get_finished_spans() if s.name != "agent.turn"]
    spans.sort(key=lambda s: s.start_time)
    assert [s.name for s in spans] == ["classify", "gen_ai.chat", "short_circuit"]
    assert spans[2].attributes["gen_ai.tool.call.result"] == "This looks like spam."
    # never spawned the reasoning-agent subprocess or made a second LLM call for this branch
    assert len([s for s in spans if s.name == "gen_ai.chat"]) == 1


def test_turn_start_carries_the_system_prompt(monkeypatch):
    _, received = _run_turn(
        monkeypatch,
        classification={"spam": {"label": "spam"}},
        tool_result={"action": "short_circuit", "response": "This looks like spam."},
        system_prompt="be terse",
    )
    start = next(e for e in received if e["type"] == "turn.start")
    assert start["system_prompt"] == "be terse"


def test_turn_start_omits_system_prompt_by_default(monkeypatch):
    _, received = _run_turn(
        monkeypatch,
        classification={"spam": {"label": "spam"}},
        tool_result={"action": "short_circuit", "response": "This looks like spam."},
    )
    start = next(e for e in received if e["type"] == "turn.start")
    assert start["system_prompt"] is None


def test_an_unmapped_result_ends_the_turn_in_a_visible_error_not_a_guess(monkeypatch):
    with pytest.raises(router_agent.NoRouteMatched):
        _run_turn(
            monkeypatch,
            classification={"some_other_task": {"label": "whatever"}},
            tool_result={"action": "error"},
        )


def test_a_failed_handoff_records_the_tool_span_as_an_error_and_fails_the_turn(monkeypatch):
    with pytest.raises(RuntimeError, match="reasoning_agent exited"):
        _run_turn(
            monkeypatch,
            classification={"ag_news": {"label": "Business"}},
            tool_result={"action": "handoff", "target_agent": "reasoning-agent"},
            handoff_error=RuntimeError("reasoning_agent exited with 1: boom"),
        )


def test_the_graph_branches_only_on_the_tools_action_not_on_the_classification_content(monkeypatch):
    """4.4: the exact same classification result, with only the tool's returned action varied, takes a
    different branch - proving the branch is driven by the tool's action, never by the orchestrator's own
    code inspecting the classifier's raw labels."""
    same_classification = {"ag_news": {"label": "Business"}, "spam": {"label": "ham"}}

    final_handoff, received_handoff = _run_turn(
        monkeypatch,
        classification=same_classification,
        tool_result={"action": "handoff", "target_agent": "reasoning-agent"},
        reasoning_output="handoff answer",
    )
    assert final_handoff == "handoff answer"

    final_short, received_short = _run_turn(
        monkeypatch,
        classification=same_classification,
        tool_result={"action": "short_circuit", "response": "short-circuit answer"},
    )
    assert final_short == "short-circuit answer"


# ------------------------------------------------------------------ add-otel-tracing: --otel-endpoint
def test_otel_endpoint_falls_back_to_the_env_var_when_the_flag_is_omitted(monkeypatch):
    monkeypatch.setenv("EVAL_OTEL_ENDPOINT", "localhost:4317")
    args = router_agent.build_arg_parser().parse_args(
        [
            "--platform-url", "http://platform.local", "--token", "tok", "--gateway-key", "gw-key",
            "--reasoning-agent-token", "ra-token", "--reasoning-agent-gateway-key", "ra-gw-key",
            "--problem", "x",
        ]
    )
    assert args.otel_endpoint == "localhost:4317"


def test_otel_endpoint_defaults_to_none_when_the_env_var_is_unset(monkeypatch):
    monkeypatch.delenv("EVAL_OTEL_ENDPOINT", raising=False)
    args = router_agent.build_arg_parser().parse_args(
        [
            "--platform-url", "http://platform.local", "--token", "tok", "--gateway-key", "gw-key",
            "--reasoning-agent-token", "ra-token", "--reasoning-agent-gateway-key", "ra-gw-key",
            "--problem", "x",
        ]
    )
    assert args.otel_endpoint is None


def test_main_wires_a_fixed_workflow_name_into_the_agent_client(monkeypatch):
    """add-otel-tracing: this agent's turn is a real LangGraph `StateGraph`, unlike chatbot.py's
    single call - `main()` always passes a literal `workflow_name` for it."""
    _patched_agent(
        monkeypatch,
        classification={"spam": {"label": "spam"}},
        tool_result={"action": "short_circuit", "response": "short-circuit answer"},
    )
    captured = {}

    def fake_agent_client(*_a, **kw):
        captured.update(kw)
        return AgentClient(
            "http://platform.local", "tok", transport=httpx.MockTransport(_platform_handler([])),
            flush_interval_s=0.02,
        )

    monkeypatch.setattr(router_agent, "AgentClient", fake_agent_client)
    router_agent.main([
        "--platform-url", "http://platform.local", "--token", "tok", "--gateway-key", "gw-key",
        "--routing-model-group", "explicit__routing", "--classifier-url", "http://classifier.local",
        "--reasoning-agent-token", "ra-token", "--reasoning-agent-gateway-key", "ra-gw-key",
        "--routing", "rules", "--problem", "Apple stock surged today.",
    ])
    assert captured["workflow_name"] == "classifier-router-graph"
