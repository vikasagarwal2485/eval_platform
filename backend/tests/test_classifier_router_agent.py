"""`add-classifier-router-agent`: the reference router script - it asks the platform for a route from the shared task
catalog, then short-circuits or hands off - against a fake platform (no live process needed)."""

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

import classifier_router_agent as router_agent  # noqa: E402
from eval_agent_sdk import AgentClient  # noqa: E402


def _platform(received: list, route: dict):
    """The platform: `POST /api/control/v1/route` answers `route`; every ingest batch is recorded in `received`."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/api/control/v1/route":
            received.append(("route", body))
            return httpx.Response(200, json=route)
        received.extend(body if isinstance(body, list) else [body])
        return httpx.Response(202, json={"accepted": 1, "duplicates": 0, "rejected": []})

    return handler


def _events(received: list) -> list[dict]:
    return [e for e in received if isinstance(e, dict)]


def _patched_agent(monkeypatch, *, reasoning_output=None, handoff_error=None, chatbot_output=None, chatbot_error=None,
                   discovered_target_name="discovery-agent"):
    """Hand-offs return `reasoning_output` / `chatbot_output` (or raise the errors) without spawning a subprocess;
    `whoami()` names the target (`None` simulates discovery failing)."""

    def fake_spawn_reasoning(problem, **kw):
        if handoff_error is not None:
            raise handoff_error
        return reasoning_output

    def fake_spawn_chatbot(problem, **kw):
        if chatbot_error is not None:
            raise chatbot_error
        return chatbot_output

    def fake_whoami(platform_url, token):
        if discovered_target_name is None:
            raise httpx.ConnectError("discovery unreachable", request=httpx.Request("GET", platform_url))
        return {"name": discovered_target_name}

    monkeypatch.setattr(router_agent, "spawn_reasoning_agent", fake_spawn_reasoning)
    monkeypatch.setattr(router_agent, "spawn_chatbot_agent", fake_spawn_chatbot)
    monkeypatch.setattr(router_agent, "whoami", fake_whoami)


def _run_turn(monkeypatch, route: dict, *, tracer_provider=None, system_prompt=None,
              reasoning_agent_token="ra-token", reasoning_agent_gateway_key="ra-gw-key", chatbot_agent_token=None,
              chatbot_agent_gateway_key=None, **patch_kwargs):
    _patched_agent(monkeypatch, **patch_kwargs)
    received: list = []
    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(_platform(received, route)),
                         tracer_provider=tracer_provider, flush_interval_s=0.02)
    try:
        final = router_agent.solve_one(
            client, "s1", "http://gateway.local", "Apple stock surged today.",
            platform_url="http://platform.local",
            reasoning_agent_token=reasoning_agent_token, reasoning_agent_gateway_key=reasoning_agent_gateway_key,
            chatbot_agent_token=chatbot_agent_token, chatbot_agent_gateway_key=chatbot_agent_gateway_key,
            system_prompt=system_prompt,
        )
    finally:
        client.close(timeout_s=2.0)
    return final, received


def _spans(provider_exporter) -> list:
    spans = [s for s in provider_exporter.get_finished_spans() if s.parent is not None]
    return sorted(spans, key=lambda s: s.start_time)


def _tracer():
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    return exp, provider


REASONING = {"route_id": 7, "action": "handoff", "target_kind": "reasoning", "target_agent": "reasoning-agent",
             "intent": "reasoning", "catalog": {"name": "tasks", "version": 2}}
CHATBOT = {"route_id": 8, "action": "handoff", "target_kind": "chatbot", "target_agent": "chatbot-agent",
           "intent": "qa", "catalog": {"name": "tasks", "version": 2}}
SPAM = {"route_id": 9, "action": "short_circuit", "response": "This looks like spam.",
        "catalog": {"name": "tasks", "version": 2}}


# ------------------------------------------------------------------ the route comes from the platform
def test_the_route_is_asked_of_the_platform_and_the_classification_goes_to_the_child(monkeypatch):
    route = {**CHATBOT, "route_id": 42, "data_classification": "confidential"}
    received: list = []
    captured = {}
    monkeypatch.setattr(router_agent, "whoami", lambda url, token: {"name": "chat-bot"})

    def fake_spawn_chatbot(problem, **kw):
        captured.update(kw)
        return "Helsinki"

    monkeypatch.setattr(router_agent, "spawn_chatbot_agent", fake_spawn_chatbot)
    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(_platform(received, route)),
                         flush_interval_s=0.02)
    final = router_agent.solve_one(client, "s1", "http://gateway.local", "Capital of Finland? jane@example.com",
                                   platform_url="http://platform.local", chatbot_agent_token="ct",
                                   chatbot_agent_gateway_key="cg")
    client.close(timeout_s=2.0)
    assert final == "Helsinki"
    (route_call,) = [r for r in received if isinstance(r, tuple)]
    assert route_call == ("route", {"text": "Capital of Finland? jane@example.com",
                                    "turn_id": route_call[1]["turn_id"], "session_id": "s1"})
    assert captured["data_classification"] == "confidential" and captured["route_id"] == 42
    assert captured["chatbot_agent_token"] == "ct" and captured["chatbot_agent_gateway_key"] == "cg"
    assert captured["gateway_url"] == "http://gateway.local"
    end = next(e for e in _events(received) if e.get("type") == "turn.end")
    assert end["llm_calls"] == 0  # the platform made the classification and routing calls, under the control plane


def test_a_qa_route_spawns_the_chatbot_script_with_the_qa_agents_own_credentials(monkeypatch):
    """A `qa` target (support / knowledge base) is the chatbot script registered as kind qa: it is started with the
    qa agent's credentials, never the chatbot target's."""
    route = {**CHATBOT, "target_kind": "qa", "target_agent": "support-qa", "intent": "support"}
    received: list = []
    captured = {}
    monkeypatch.setattr(router_agent, "whoami", lambda url, token: {"name": "support-qa"})

    def fake_spawn_chatbot(problem, **kw):
        captured.update(kw)
        return "Your order ships tomorrow."

    monkeypatch.setattr(router_agent, "spawn_chatbot_agent", fake_spawn_chatbot)
    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(_platform(received, route)),
                         flush_interval_s=0.02)
    final = router_agent.solve_one(client, "s1", "http://gateway.local", "Where is my order?",
                                   platform_url="http://platform.local", chatbot_agent_token="ct",
                                   chatbot_agent_gateway_key="cg", qa_agent_token="qt", qa_agent_gateway_key="qg")
    client.close(timeout_s=2.0)
    assert final == "Your order ships tomorrow."
    assert captured["chatbot_agent_token"] == "qt" and captured["chatbot_agent_gateway_key"] == "qg"


def test_a_qa_route_without_a_token_fails_visibly(monkeypatch):
    route = {**CHATBOT, "target_kind": "qa"}
    received: list = []
    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(_platform(received, route)),
                         flush_interval_s=0.02)
    try:
        with pytest.raises(RuntimeError, match="qa.*--qa-agent-token"):
            router_agent.solve_one(client, "s1", "http://gateway.local", "Where is my order?",
                                   platform_url="http://platform.local", chatbot_agent_token="ct")
    finally:
        client.close(timeout_s=2.0)


def test_a_handoff_turn_records_the_route_and_the_handoff_spans_in_order(monkeypatch):
    exp, provider = _tracer()
    final, received = _run_turn(monkeypatch, REASONING, tracer_provider=provider,
                                reasoning_output="**Final answer:** <answer>5</answer>")
    provider.shutdown()
    assert final == "**Final answer:** <answer>5</answer>"
    spans = _spans(exp)
    assert [s.name for s in spans] == ["execute_tool route", "execute_tool handoff_to_reasoning_agent"]
    assert json.loads(spans[0].attributes["gen_ai.tool.call.result"])["route_id"] == 7
    assert spans[1].attributes["gen_ai.tool.call.result"] == "**Final answer:** <answer>5</answer>"
    end = next(e for e in _events(received) if e.get("type") == "turn.end")
    assert end["trace_id"] == format(spans[0].context.trace_id, "032x")  # all under one trace


def test_the_handoff_span_names_the_real_discovered_target_agent(monkeypatch):
    exp, provider = _tracer()
    _run_turn(monkeypatch, REASONING, tracer_provider=provider, reasoning_output="final",
              discovered_target_name="discovery-agent")
    provider.shutdown()
    (span,) = [s for s in exp.get_finished_spans() if s.name == "execute_tool handoff_to_reasoning_agent"]
    assert json.loads(span.attributes["gen_ai.tool.call.arguments"])["target_agent"] == "discovery-agent"
    # GenAI agent-transfer convention: the target is the transfer target; gen_ai.agent.* stays the caller (the router)
    assert span.attributes["gen_ai.transfer.target.name"] == "discovery-agent"
    assert span.attributes["gen_ai.transfer.mode"] == "return_to_caller"
    assert span.attributes["gen_ai.tool.type"] == "extension"
    assert span.attributes.get("gen_ai.agent.name") != "discovery-agent"


def test_the_handoff_span_falls_back_to_the_decisions_label_when_discovery_fails(monkeypatch):
    exp, provider = _tracer()
    final, _ = _run_turn(monkeypatch, REASONING, tracer_provider=provider, reasoning_output="final",
                         discovered_target_name=None)
    provider.shutdown()
    assert final == "final"  # discovery failing never blocks the handoff itself
    (span,) = [s for s in exp.get_finished_spans() if s.name == "execute_tool handoff_to_reasoning_agent"]
    assert json.loads(span.attributes["gen_ai.tool.call.arguments"])["target_agent"] == "reasoning-agent"


def test_a_handoff_error_span_also_names_the_real_target_and_fails_the_turn(monkeypatch):
    exp, provider = _tracer()
    with pytest.raises(RuntimeError, match="reasoning_agent exited"):
        _run_turn(monkeypatch, REASONING, tracer_provider=provider,
                  handoff_error=RuntimeError("reasoning_agent exited with 1: boom"))
    provider.shutdown()
    (span,) = [s for s in exp.get_finished_spans() if s.name == "execute_tool handoff_to_reasoning_agent"]
    assert json.loads(span.attributes["gen_ai.tool.call.arguments"])["target_agent"] == "discovery-agent"
    assert span.attributes["error.type"] == "RuntimeError" and span.attributes["gen_ai.transfer.target.name"]


def test_a_chatbot_route_spawns_the_chatbot_not_the_reasoning_agent(monkeypatch):
    exp, provider = _tracer()
    final, _ = _run_turn(monkeypatch, CHATBOT, tracer_provider=provider, chatbot_output="Sure, here's a quick answer.",
                         discovered_target_name="bot", chatbot_agent_token="chatbot-tok")
    provider.shutdown()
    assert final == "Sure, here's a quick answer."
    spans = _spans(exp)
    assert [s.name for s in spans] == ["execute_tool route", "execute_tool handoff_to_chatbot_agent"]
    assert json.loads(spans[1].attributes["gen_ai.tool.call.arguments"])["target_agent"] == "bot"


def test_a_failed_chatbot_handoff_fails_the_turn(monkeypatch):
    with pytest.raises(RuntimeError, match="chatbot exited"):
        _run_turn(monkeypatch, CHATBOT, chatbot_error=RuntimeError("chatbot exited with 1: boom"),
                  chatbot_agent_token="chatbot-tok")


def test_a_chatbot_route_without_a_token_fails_visibly(monkeypatch):
    with pytest.raises(RuntimeError, match="chatbot.*--chatbot-agent-token"):
        _run_turn(monkeypatch, CHATBOT, chatbot_agent_token=None)


def test_a_reasoning_route_without_credentials_fails_visibly(monkeypatch):
    with pytest.raises(RuntimeError, match="reasoning.*--reasoning-agent-token"):
        _run_turn(monkeypatch, REASONING, reasoning_agent_token=None, reasoning_agent_gateway_key=None)


def test_an_unsupported_target_kind_fails_visibly_rather_than_guessing(monkeypatch):
    with pytest.raises(ValueError, match="unsupported hand-off target_kind"):
        _run_turn(monkeypatch, {**REASONING, "target_kind": "router"})


def test_a_handoff_without_a_kind_is_no_match(monkeypatch):
    with pytest.raises(router_agent.NoRouteMatched):
        _run_turn(monkeypatch, {"action": "handoff", "intent": "qa"})


def test_a_short_circuit_turn_answers_from_the_decision_with_no_handoff(monkeypatch):
    exp, provider = _tracer()
    final, _ = _run_turn(monkeypatch, SPAM, tracer_provider=provider)
    provider.shutdown()
    assert final == "This looks like spam."
    spans = _spans(exp)
    assert [s.name for s in spans] == ["execute_tool route", "execute_tool short_circuit"]
    assert spans[1].attributes["gen_ai.tool.call.result"] == "This looks like spam."


def test_an_unmatched_request_ends_the_turn_in_a_visible_error_not_a_guess(monkeypatch):
    with pytest.raises(router_agent.NoRouteMatched):
        _run_turn(monkeypatch, {"action": "error", "catalog": {"name": "tasks", "version": 2}})


def test_the_branch_follows_the_decisions_action_only(monkeypatch):
    assert _run_turn(monkeypatch, REASONING, reasoning_output="handoff answer")[0] == "handoff answer"
    assert _run_turn(monkeypatch, {**SPAM, "response": "short-circuit answer"})[0] == "short-circuit answer"


def test_turn_start_carries_the_system_prompt(monkeypatch):
    _, received = _run_turn(monkeypatch, SPAM, system_prompt="be terse")
    start = next(e for e in _events(received) if e.get("type") == "turn.start")
    assert start["system_prompt"] == "be terse"


def test_turn_start_omits_system_prompt_by_default(monkeypatch):
    _, received = _run_turn(monkeypatch, SPAM)
    start = next(e for e in _events(received) if e.get("type") == "turn.start")
    assert start["system_prompt"] is None


# ------------------------------------------------------------------ hand-off processes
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


def _capture(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        return type("R", (), {"returncode": 0, "stdout": "ok\n", "stderr": ""})()

    monkeypatch.setattr(router_agent.subprocess, "run", fake_run)
    return seen


def test_a_hand_off_child_gets_its_own_test_grant_never_the_routers(monkeypatch):
    """add-external-test-run-ledger (spec `reference-agents`): each child presents the grant issued for its kind."""
    monkeypatch.setenv("EVAL_TEST_GRANT", "ROUTER-GRANT")
    monkeypatch.setenv("EVAL_REASONING_AGENT_TEST_GRANT", "REASONING-GRANT")
    monkeypatch.setenv("EVAL_QA_AGENT_TEST_GRANT", "QA-GRANT")
    seen = _capture(monkeypatch)
    router_agent.spawn_reasoning_agent("q", platform_url="http://p", reasoning_agent_token="t",
                                       gateway_url="http://g", reasoning_agent_gateway_key="k")
    env = seen["env"]
    assert env["EVAL_TEST_GRANT"] == "REASONING-GRANT"
    assert "ROUTER-GRANT" not in env.values() and "QA-GRANT" not in env.values()
    assert not any("GRANT" in part for part in seen["cmd"])
    router_agent.spawn_chatbot_agent("q", platform_url="http://p", chatbot_agent_token="t", target_kind="qa")
    assert seen["env"]["EVAL_TEST_GRANT"] == "QA-GRANT"
    # no grant issued for the chatbot kind: the child gets none, not the router's
    router_agent.spawn_chatbot_agent("q", platform_url="http://p", chatbot_agent_token="t")
    assert "EVAL_TEST_GRANT" not in seen["env"]


def test_a_terminal_run_passes_no_grant(monkeypatch):
    for var in ("EVAL_TEST_GRANT", *router_agent.HANDOFF_TEST_GRANT_ENV.values()):
        monkeypatch.delenv(var, raising=False)
    seen = _capture(monkeypatch)
    router_agent.spawn_reasoning_agent("q", platform_url="http://p", reasoning_agent_token="t",
                                       gateway_url="http://g", reasoning_agent_gateway_key="k")
    assert not any("GRANT" in k for k in seen["env"])


# ------------------------------------------------------------------ CLI and playground flags
BASE_ARGS = ["--platform-url", "http://platform.local", "--token", "tok",
             "--reasoning-agent-token", "ra-token", "--reasoning-agent-gateway-key", "ra-gw-key"]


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
        [*BASE_ARGS, "--system-prompt", "be terse", "--skill", "a", "--skill", "b", "--task", "a one-shot task"])
    assert (args.system_prompt, args.skills, args.problem) == ("be terse", ["a", "b"], "a one-shot task")


def test_cli_problem_still_works_without_task():
    assert router_agent.build_arg_parser().parse_args([*BASE_ARGS, "--problem", "p"]).problem == "p"


@pytest.mark.parametrize("flag", ["--routing", "--routing-model-group", "--routing-fallback-group", "--classifier-url",
                                  "--gateway-key"])
def test_the_rules_mode_flags_are_gone(flag, capsys):
    with pytest.raises(SystemExit):
        router_agent.build_arg_parser().parse_args([*BASE_ARGS, flag, "x", "--problem", "p"])


def test_otel_endpoint_falls_back_to_the_env_var_when_the_flag_is_omitted(monkeypatch):
    monkeypatch.setenv("EVAL_OTEL_ENDPOINT", "localhost:4317")
    assert router_agent.build_arg_parser().parse_args([*BASE_ARGS, "--problem", "x"]).otel_endpoint == "localhost:4317"


def test_otel_endpoint_defaults_to_none_when_the_env_var_is_unset(monkeypatch):
    monkeypatch.delenv("EVAL_OTEL_ENDPOINT", raising=False)
    assert router_agent.build_arg_parser().parse_args([*BASE_ARGS, "--problem", "x"]).otel_endpoint is None


def test_main_routes_through_the_platform_with_a_fixed_workflow_name(monkeypatch, capsys):
    _patched_agent(monkeypatch)
    captured = {}

    def fake_agent_client(*_a, **kw):
        captured.update(kw)
        return AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(_platform([], SPAM)),
                           flush_interval_s=0.02)

    monkeypatch.setattr(router_agent, "AgentClient", fake_agent_client)
    router_agent.main([*BASE_ARGS, "--problem", "WIN A PRIZE"])
    assert captured["workflow_name"] == "classifier-router-graph"
    assert capsys.readouterr().out.strip() == "This looks like spam."
