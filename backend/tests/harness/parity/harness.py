"""The golden parity harness (`add-config-first-agent-harness` task 10.4; spec `reference-harness-agents`, "A golden
parity suite proves behavioural equivalence"; design.md D11/D12).

Each case drives a script agent from `agents/` (imported, never modified) and its hosted reference spec with the
same input against the same scripted model, classifier and tool responses:

- **script side**: the script's own entry function (`chatbot.answer`, `reasoning_agent.solve_one`,
  `classifier_router_agent.solve_one`) with its LLM seams faked (the gateway's chat endpoint, `litellm.completion`, the
  `ChatOpenAI` routing LLM, the classifier call, the routing tool, the hand-off spawns), its events captured through a
  stub `AgentClient` transport and its spans through an in-memory exporter;
- **hosted side**: the reference spec run by the real runtime against a `FakeGateway` answering with the same
  replies, the real routing connector (the `harness/connectors/routing_mcp` server) and an in-memory exporter.

`compare` normalises both (ids, timestamps and `harness.*` attributes dropped) and asserts equality of the
`turn.start` fields, the `turn.end` status / output / error presence / models / tokens / cost / thinking, the ordered
span sequence `(name, eval.kind, model, tool name, arguments, result, status)`, the outgoing messages of every model
call, and the final output. Documented deviations (design.md D12) are asserted explicitly, never silently skipped.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from tests.harness.fakes import FakeGateway, Reply, classifier_transport, runtime

AGENTS = Path(__file__).resolve().parents[4] / "agents"
if str(AGENTS) not in sys.path:
    sys.path.insert(0, str(AGENTS))
if str(AGENTS.parent) not in sys.path:
    sys.path.insert(0, str(AGENTS.parent))  # the repository root (harness/connectors/routing_mcp)

import chatbot  # noqa: E402
import classifier_router_agent as router_script  # noqa: E402
import reasoning_agent  # noqa: E402
from eval_agent_sdk import AgentClient  # noqa: E402
from harness.connectors.routing_mcp.server import load_routes, resolve  # noqa: E402

VOLATILE_EVENT_FIELDS = {"event_id", "ts", "session_id", "turn_id", "trace_id"}
HARNESS_ATTRS = {"harness.run_id", "harness.revision", "harness.spec_hash", "harness.traffic", "harness.data_classification",
                 "harness.data_classification.reasons", "harness.data_classification.caller",
                 "harness.data_classification.caller_ignored", "harness.data_classification.pii_types"}


# ------------------------------------------------------------------ shared scripted replies
@dataclass
class Call:
    """One scripted model reply, served identically to the script's fake client and to the hosted fake gateway."""

    content: str = ""
    thinking: str | None = None
    prompt_tokens: int = 10
    completion_tokens: int = 5
    model: str = "ollama_chat/qwen3:8b"
    tool_calls: list[dict] | None = None  # [{"name", "args"}]
    fail: str | None = None

    def reply(self) -> Reply:
        if self.fail:
            return Reply(status=500, error=self.fail)
        return Reply(
            self.content, model=self.model, thinking=self.thinking, prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            tool_calls=[{"name": t["name"], "arguments": t["args"]} for t in self.tool_calls or []] or None,
        )


@dataclass
class Capture:
    events: list[dict] = field(default_factory=list)
    spans: list = field(default_factory=list)
    requests: list[dict] = field(default_factory=list)  # {"messages": [...], "fallback": str | None}
    output: str | None = None
    error: str | None = None


def _provider() -> tuple[TracerProvider, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


def _client(received: list, provider, *, agent_name: str, workflow_name: str | None) -> AgentClient:
    def handler(request: httpx.Request) -> httpx.Response:
        received.extend(json.loads(request.content))
        return httpx.Response(202, json={"accepted": 1, "duplicates": 0, "rejected": []})

    return AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(handler), flush_interval_s=0.01,
                       tracer_provider=provider, agent_name=agent_name, workflow_name=workflow_name)


def _close(client: AgentClient, received: list) -> None:
    client.close(timeout_s=5.0)


# ------------------------------------------------------------------ script runners
def run_chatbot_script(monkeypatch, calls: list[Call], exchanges: list[str], *, system_prompt: str,
                       agent_name: str) -> list[Capture]:
    """One Capture per exchange; history is kept exactly like the REPL (successful exchanges only)."""
    from eval_agent_sdk.control import GovernedModels

    queue = list(calls)
    out: list[Capture] = []
    history: list[dict] = []
    for text in exchanges:
        cap = Capture()

        def handler(request: httpx.Request, _cap=cap) -> httpx.Response:
            # add-shared-control-plane: the script answers through the gateway, like the hosted runtime
            _cap.requests.append({"messages": __import__("json").loads(request.content)["messages"], "fallback": None})
            call = queue.pop(0)
            if call.fail:
                return httpx.Response(500, json={"error": {"message": call.fail}})
            return httpx.Response(200, json={"model": call.model, "choices": [{"message": {"content": call.content}}],
                                             "usage": {"prompt_tokens": call.prompt_tokens,
                                                       "completion_tokens": call.completion_tokens}})

        models = GovernedModels("http://gateway.local", "sk", groups={"default": "x__default"},
                                transport=httpx.MockTransport(handler))
        provider, exporter = _provider()
        client = _client(cap.events, provider, agent_name=agent_name, workflow_name=None)
        try:
            cap.output = chatbot.answer(client, models, "s", system_prompt, history, text)
            history += [{"role": "user", "content": text}, {"role": "assistant", "content": cap.output}]
        except httpx.HTTPError as exc:
            cap.error = str(exc)
        _close(client, cap.events)
        cap.spans = list(exporter.get_finished_spans())
        out.append(cap)
    monkeypatch.undo()
    return out


class _LiteLLMResponse:
    def __init__(self, call: Call):
        message = type("Msg", (), {"content": call.content, "reasoning_content": call.thinking})()
        self.choices = [type("Choice", (), {"message": message})()]
        self.usage = type("Usage", (), {"prompt_tokens": call.prompt_tokens, "completion_tokens": call.completion_tokens})()
        self._hidden_params = {"additional_headers": {"llm_provider-x-litellm-model-name": call.model}}


def run_reasoning_script(monkeypatch, calls: list[Call], problem: str, *, agent_name: str, groups: dict[str, str],
                         fallbacks: dict[str, str] | None = None, system_prompt: str | None = None,
                         reference: str | None = None) -> Capture:
    import openai

    queue = list(calls)
    cap = Capture()

    def fake_completion(**kwargs):
        fb = kwargs.get("fallbacks")
        cap.requests.append({"messages": kwargs["messages"], "group": kwargs["model"].removeprefix("openai/"),
                             "fallback": fb[0].removeprefix("openai/") if fb else None})
        call = queue.pop(0)
        if call.fail:
            raise openai.APIConnectionError(message=call.fail, request=httpx.Request("POST", "http://gw"))
        return _LiteLLMResponse(call)

    monkeypatch.setattr(reasoning_agent.litellm, "completion", fake_completion)
    provider, exporter = _provider()
    client = _client(cap.events, provider, agent_name=agent_name, workflow_name="reasoning-pipeline")
    fallbacks = fallbacks or {}
    try:
        cap.output = reasoning_agent.solve_one(
            client, "s", None, "http://gateway.local", "sk", problem, reference=reference,
            reasoning_group=groups["reasoning"], generation_group=groups["generation"],
            classification_group=groups["classification"],
            reasoning_fallback_group=fallbacks.get("reasoning"), generation_fallback_group=fallbacks.get("generation"),
            classification_fallback_group=fallbacks.get("classification"), system_prompt=system_prompt,
        )
    except openai.OpenAIError as exc:
        cap.error = str(exc)
    _close(client, cap.events)
    cap.spans = list(exporter.get_finished_spans())
    monkeypatch.undo()
    return cap


class _AIResponse:
    def __init__(self, call: Call):
        self.tool_calls = [{"name": t["name"], "args": t["args"], "id": f"call_{i}"}
                           for i, t in enumerate(call.tool_calls or [])]
        self.content = call.content
        self.response_metadata = {
            "headers": {"x-litellm-model-name": call.model},
            "token_usage": {"prompt_tokens": call.prompt_tokens, "completion_tokens": call.completion_tokens},
        }


_ROLES = {"SystemMessage": "system", "HumanMessage": "user", "AIMessage": "assistant"}


def run_router_script(monkeypatch, calls: list[Call], problem: str, *, agent_name: str, classification: dict,
                      targets: dict[str, tuple[str, str]], system_prompt: str | None = None,
                      paused: set[str] | None = None, routes: dict | None = None) -> Capture:
    """`targets`: kind -> (registered name, the answer that target produces). A kind absent from `targets` has no
    credentials (the script's "missing target" case); a kind in `paused` fails its spawn."""
    queue = list(calls)
    cap = Capture()

    class _Bound:
        def invoke(self, messages):
            cap.requests.append({
                "messages": [{"role": _ROLES[type(m).__name__], "content": m.content} for m in messages],
                "fallback": None,
            })
            return _AIResponse(queue.pop(0))

    class _LLM:
        model_name = f"{agent_name}__routing"

        def bind_tools(self, tools, *, tool_choice=None):
            cap.tool_choice = tool_choice
            return _Bound()

    monkeypatch.setattr(router_script, "make_routing_llm", lambda *a, **kw: _LLM())
    monkeypatch.setattr(router_script, "classify", lambda url, text: classification)
    monkeypatch.setattr(router_script, "call_resolve_route", lambda c: resolve(c, routes or load_routes()))
    names = {tok: name for kind, (name, _) in targets.items() for tok in [f"tok-{kind}"]}
    monkeypatch.setattr(router_script, "_discover_agent_name", lambda url, token: names.get(token))
    paused = paused or set()

    def spawn(kind):
        def _spawn(problem_, **kw):
            if kind in paused:
                raise RuntimeError(f"{kind} agent is paused")
            return targets[kind][1]

        return _spawn

    monkeypatch.setattr(router_script, "spawn_reasoning_agent", spawn("reasoning"))
    monkeypatch.setattr(router_script, "spawn_chatbot_agent", spawn("chatbot"))
    provider, exporter = _provider()
    client = _client(cap.events, provider, agent_name=agent_name, workflow_name="classifier-router-graph")
    try:
        cap.output = router_script.solve_one(
            client, "s", "http://gateway.local", "sk", problem, platform_url="http://platform.local",
            classifier_url="http://classifier.local",
            reasoning_agent_token="tok-reasoning" if "reasoning" in targets else None,
            reasoning_agent_gateway_key="sk-r" if "reasoning" in targets else None,
            chatbot_agent_token="tok-chatbot" if "chatbot" in targets else None,
            system_prompt=system_prompt,
        )
    except Exception as exc:  # noqa: BLE001 - every failure mode ends the turn in an error; compared below
        cap.error = str(exc)
    _close(client, cap.events)
    cap.spans = list(exporter.get_finished_spans())
    monkeypatch.undo()
    return cap


# ------------------------------------------------------------------ hosted runner
async def run_hosted(session_factory, agent_id: int, inputs: list[str], gateway_script, *,
                     classification: dict | None = None, session_id: str = "parity-session",
                     reference: str | None = None) -> list[Capture]:
    """`gateway_script`: a list of `Call`s served in order, or a function of the request body returning a `Call`."""
    if callable(gateway_script):
        gw = FakeGateway(lambda body: gateway_script(body).reply())
    else:
        replies = [c.reply() for c in gateway_script]
        gw = FakeGateway(replies)
    provider, exporter = _provider()
    rt = runtime(session_factory, gw, tracer_provider=provider,
                 classifier_transport=classifier_transport(classification or {}))
    events: list[tuple[int, dict]] = []
    rt.event_listeners.append(lambda aid, traffic, event: events.append((aid, event)))
    out: list[Capture] = []
    for text in inputs:
        before_events, before_requests = len(events), len(gw.requests)
        result = await rt.invoke(agent_id, text, session_id=session_id, reference=reference)
        cap = Capture(output=result.output if result.status == "ok" else None, error=result.error)
        cap.status = result.status
        cap.events = [e for aid, e in events[before_events:] if aid == agent_id]
        cap.requests = [{"messages": r["messages"], "group": r["model"], "fallback": (r.get("fallbacks") or [None])[0]}
                        for r in gw.requests[before_requests:]]
        out.append(cap)
    spans = list(exporter.get_finished_spans())
    roots = [s for s in spans if s.name == "agent.turn"]
    for cap in out:
        turn_id = cap.events[0]["turn_id"]
        root = next(r for r in roots if r.attributes.get("turn.id") == turn_id)
        cap.spans = [s for s in spans if s.context.trace_id == root.context.trace_id]
    return out


# ------------------------------------------------------------------ normalisation and comparison
def normalize_events(events: list[dict]) -> list[dict]:
    out = []
    for e in events:
        d = {k: v for k, v in e.items() if k not in VOLATILE_EVENT_FIELDS}
        if d["type"] == "turn.end":
            d["error"] = d.get("error") is not None
        out.append(d)
    return out


def span_tuples(spans) -> tuple[dict, list[tuple]]:
    root = next(s for s in spans if s.name == "agent.turn")
    root_view = {k: v for k, v in root.attributes.items() if k not in HARNESS_ATTRS | {"session.id", "turn.id"}}
    root_view["status"] = root.status.status_code.name
    children = sorted((s for s in spans if s.name != "agent.turn"), key=lambda s: s.start_time)
    tuples = []
    for s in children:
        a = s.attributes
        args = a.get("gen_ai.tool.call.arguments")
        tuples.append((
            s.name, a.get("eval.kind"), a.get("gen_ai.request.model"), a.get("gen_ai.tool.name"),
            json.loads(args) if args else None, a.get("gen_ai.tool.call.result"),
            a.get("gen_ai.usage.input_tokens"), a.get("gen_ai.usage.output_tokens"), s.status.status_code.name,
        ))
    return root_view, tuples


def first_divergence(a: list, b: list) -> str:
    for i, (x, y) in enumerate(zip(a, b, strict=False)):
        if x != y:
            return f"span #{i}: script {x!r} != hosted {y!r}"
    return f"span count: script {len(a)} != hosted {len(b)}"


def compare(script: Capture, hosted: Capture, *, model_map: dict[str, str] | None = None) -> None:
    """Asserts parity. `model_map` maps a hosted-recorded model to the script's for a documented deviation (D12.1);
    the caller asserts that deviation explicitly before passing it."""
    model_map = model_map or {}

    def unmap(value):
        return model_map.get(value, value) if isinstance(value, str) else value

    s_events, h_events = normalize_events(script.events), normalize_events(hosted.events)
    for e in h_events:
        if "models" in e:
            e["models"] = [unmap(m) for m in e["models"]]
    assert [e["type"] for e in s_events] == ["turn.start", "turn.end"]
    assert s_events == h_events, f"events differ:\nscript {s_events}\nhosted {h_events}"

    s_root, s_spans = span_tuples(script.spans)
    h_root, h_spans = span_tuples(hosted.spans)
    h_spans = [(t[0], t[1], unmap(t[2]), *t[3:]) for t in h_spans]
    assert s_spans, "the script recorded no child span - the capture is broken, not a parity pass"
    assert s_root == h_root, f"root span differs: script {s_root} != hosted {h_root}"
    assert s_spans == h_spans, first_divergence(s_spans, h_spans)

    assert [r["messages"] for r in script.requests] == [r["messages"] for r in hosted.requests], "messages differ"
    assert [r["fallback"] for r in script.requests] == [r["fallback"] for r in hosted.requests], "fallbacks differ"
    assert script.output == hosted.output
    assert (script.error is None) == (hosted.error is None)


def any_reply(calls: list[Call]):
    """For the router's hosted run: route gateway requests to the scripted replies in order."""
    queue = list(calls)
    return lambda body: queue.pop(0)


def parse(value: Any):
    return json.loads(value) if isinstance(value, str) else value
