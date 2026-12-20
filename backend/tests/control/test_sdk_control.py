"""add-shared-control-plane task 6.1: the SDK's governed client, against a fake gateway and platform."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "agents"))

from eval_agent_sdk import AgentClient, ControlDenied, ControlUnavailable, control_headers  # noqa: E402


class World:
    """A fake platform (ingest, route, connectors) and gateway (chat completions)."""

    def __init__(self, gateway_status: int = 200, gateway_body: dict | None = None):
        self.events: list[dict] = []
        self.gateway: list[tuple[dict, dict]] = []
        self.platform: list[tuple[str, dict]] = []
        self.gateway_status, self.gateway_body = gateway_status, gateway_body

    def platform_handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/api/ingest/v1/events":
            self.events.extend(body)
            return httpx.Response(200, json={"accepted": len(body), "rejected": []})
        self.platform.append((request.url.path, body))
        if request.url.path == "/api/control/v1/route":
            return httpx.Response(200, json={"route_id": 42, "action": "handoff", "target_kind": "chatbot",
                                             "data_classification": "confidential"})
        if request.url.path == "/api/control/v1/handoff":
            if body["destination"] == "legal-desk":
                return httpx.Response(403, json={"detail": {"code": "unknown_destination", "message": "no such",
                                                            "decision_id": 8}})
            return httpx.Response(200, json={"handoff_id": "h-1", "decision": "redact", "decision_id": 7,
                                             "released": ["email"], "withheld": [{"type": "card", "by": "destination"}],
                                             "text": "mail jane@example.com; card [REDACTED_CARD]"})
        if request.url.path == "/api/control/v1/handoffs/h-1" and request.method == "GET":
            return httpx.Response(200, json={"id": "h-1", "delivery": "delivered", "events": [], "replies": [
                {"turn_id": "reply-1", "message": "Refunded; 3-5 days.", "ts": "2026-12-19T10:00:00+00:00"}]})
        if request.url.path == "/api/control/v1/handoffs/h-2":
            return httpx.Response(404, json={"detail": {"code": "not_found", "message": "not yours"}})
        if request.url.path == "/api/control/v1/handoffs/h-1/reference":
            return httpx.Response(200, json={"id": "h-1", "delivery": "reported", "external_ref": body["external_ref"]})
        if request.url.path.endswith("/tools/search"):
            return httpx.Response(200, json={"result": "found", "decision_id": 3})
        if request.url.path.endswith("/tools/forbidden"):
            return httpx.Response(403, json={"detail": {"code": "connector_allowlist", "message": "not allowed"}})
        return httpx.Response(404)

    def gateway_handler(self, request: httpx.Request) -> httpx.Response:
        self.gateway.append((json.loads(request.content), dict(request.headers)))
        if self.gateway_status != 200:
            return httpx.Response(self.gateway_status, json=self.gateway_body or {})
        return httpx.Response(200, json={"model": "ollama_chat/qwen3:8b", "usage": {"prompt_tokens": 9,
                                                                                  "completion_tokens": 4},
                                         "choices": [{"message": {"content": "Helsinki"}}]})


def _client(world: World) -> AgentClient:
    return AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(world.platform_handler),
                       flush_interval_s=0.05)


def _turn_end(world: World) -> dict:
    deadline = time.time() + 3
    while time.time() < deadline:
        ends = [e for e in world.events if e["type"] == "turn.end"]
        if ends:
            return ends[0]
        time.sleep(0.02)
    raise AssertionError("no turn.end")


def test_a_governed_call_sends_the_control_headers_and_is_counted():
    world = World()
    client = _client(world)
    models = client.models("http://gateway.local", "sk-ext", groups={"default": "ext__default"},
                           transport=httpx.MockTransport(world.gateway_handler))
    with client.turn("s1", input="capital of Finland?", turn_id="t1") as t:
        t.data_classification = "confidential"
        result = models.chat("default", [{"role": "user", "content": "capital of Finland?"}], turn=t, kind="chat")
        t.finish(result.content)
    client.close()
    body, headers = world.gateway[0]
    assert body["model"] == "ext__default" and headers["authorization"] == "Bearer sk-ext"
    assert headers["x-eval-turn-id"] == "t1" and headers["x-eval-session-id"] == "s1"
    assert headers["x-eval-data-classification"] == "confidential"
    end = _turn_end(world)
    assert end["llm_calls"] == 1 and end["models"] == ["ollama_chat/qwen3:8b"] and end["output"] == "Helsinki"


def test_a_refused_call_raises_with_the_reason_and_is_not_counted():
    detail = {"error": {"code": "provider_not_allowed", "message": "Azure is not allowed for confidential",
                        "decision_id": 7}}
    world = World(403, {"detail": detail})
    client = _client(world)
    models = client.models("http://gateway.local", "k", groups={"default": "ext__default"},
                           transport=httpx.MockTransport(world.gateway_handler))
    with pytest.raises(ControlDenied) as exc, client.turn("s1", input="x", turn_id="t2") as t:
        models.chat("default", [{"role": "user", "content": "x"}], turn=t)
    client.close()
    assert exc.value.code == "provider_not_allowed" and exc.value.decision_id == 7
    end = _turn_end(world)
    assert end["llm_calls"] == 0 and end["status"] == "error"


def test_the_gateways_own_error_envelope_is_understood():
    world = World(403, {"error": {"message": "{'error': {'code': 'budget_exceeded', 'message': 'cap'}}",
                                  "type": "None", "code": "403"}})
    models = _client(world).models("http://g", "k", groups={"default": "ext__default"},
                                   transport=httpx.MockTransport(world.gateway_handler))
    with pytest.raises(ControlDenied) as exc:
        models.chat("default", [{"role": "user", "content": "x"}])
    assert exc.value.code == "budget_exceeded"


def test_an_unavailable_control_plane_is_its_own_error():
    world = World(503, {"error": {"message": "control_plane_unavailable", "code": "503"}})
    models = _client(world).models("http://g", "k", groups={"default": "ext__default"},
                                   transport=httpx.MockTransport(world.gateway_handler))
    with pytest.raises(ControlUnavailable):
        models.chat("default", [])


def test_route_sets_the_classification_and_route_id_on_the_turn():
    world = World()
    client = _client(world)
    with client.turn("s1", input="q", turn_id="t3") as t:
        out = client.route("Mail me at jane@example.com", turn=t)
        assert out["target_kind"] == "chatbot"
        assert (t.data_classification, t.route_id) == ("confidential", 42)
        assert control_headers(t)["x-eval-route-id"] == "42"
    client.close()
    path, body = world.platform[0]
    assert path == "/api/control/v1/route" and body == {"text": "Mail me at jane@example.com", "turn_id": "t3",
                                                        "session_id": "s1"}


def test_route_and_tool_calls_wait_longer_than_the_event_client():
    """Routing can call a model through the gateway (a cold local model takes tens of seconds), so a route or tool
    call must not inherit the event client's 5-second timeout - the router recorded 'timed out' while the platform
    was still deciding."""
    seen: dict[str, float] = {}
    world = World()

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request.extensions["timeout"]["read"]
        return world.platform_handler(request)

    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(handler))
    client.route("q")
    client.tool("kb-search", "search", {"query": "x"})
    client.close()
    assert seen["/api/control/v1/route"] >= 60
    assert seen["/api/control/v1/connectors/kb-search/tools/search"] >= 60


def test_tool_calls_and_refusals():
    world = World()
    client = _client(world)
    assert client.tool("kb-search", "search", {"query": "x"}) == "found"
    with pytest.raises(ControlDenied) as exc:
        client.tool("kb-search", "forbidden", {})
    assert exc.value.code == "connector_allowlist"
    client.close()


def test_unknown_declared_keys_fail_before_any_call():
    world = World()
    models = _client(world).models("http://g", "k", groups={"default": "ext__default"},
                                   transport=httpx.MockTransport(world.gateway_handler))
    with pytest.raises(KeyError):
        models.chat("reasoning", [])
    assert world.gateway == []


def test_a_providers_own_403_is_a_call_failure_not_a_control_refusal():
    world = World(403, {"error": {"message": "AzureException - A Virtual Network is configured", "code": "403"}})
    models = _client(world).models("http://g", "k", groups={"default": "ext__default"},
                                   transport=httpx.MockTransport(world.gateway_handler))
    with pytest.raises(httpx.HTTPStatusError):
        models.chat("default", [{"role": "user", "content": "x"}])


def test_the_concrete_model_comes_from_the_gateways_header():
    def handler(request):
        return httpx.Response(200, headers={"x-litellm-model-name": "ollama_chat/qwen3:8b"},
                              json={"model": "ext__default", "choices": [{"message": {"content": "hi"}}]})

    world = World()
    models = _client(world).models("http://g", "k", groups={"default": "ext__default"},
                                   transport=httpx.MockTransport(handler))
    assert models.chat("default", [{"role": "user", "content": "x"}]).model == "ollama_chat/qwen3:8b"


def test_a_test_grant_travels_on_every_platform_and_gateway_call(monkeypatch):
    """add-external-agent-policy-specs D4: the platform-issued grant (EVAL_TEST_GRANT) is sent on ingest, route,
    tool and gateway calls - the platform alone decides what it is worth."""
    monkeypatch.setenv("EVAL_TEST_GRANT", "g-123")
    seen: dict[str, str | None] = {}

    def platform(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request.headers.get("x-eval-test-grant")
        if request.url.path == "/api/control/v1/route":
            return httpx.Response(200, json={"route_id": 1, "action": "handoff", "data_classification": "internal"})
        if request.url.path.endswith("/tools/search"):
            return httpx.Response(200, json={"result": "ok", "decision_id": 2})
        return httpx.Response(200, json={"accepted": 1, "rejected": []})

    world = World()
    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(platform),
                         flush_interval_s=0.05)
    models = client.models("http://gateway.local", "sk", groups={"default": "ext__default"},
                           transport=httpx.MockTransport(world.gateway_handler))
    with client.turn("s1", input="hi", turn_id="t1") as t:
        client.route("hi", turn=t)
        client.tool("kb-search", "search", {"query": "hi"}, turn=t)
        models.chat("default", [{"role": "user", "content": "hi"}], turn=t)
        t.finish("ok")
    client.close()
    assert seen["/api/control/v1/route"] == seen["/api/control/v1/connectors/kb-search/tools/search"] == "g-123"
    assert seen["/api/ingest/v1/events"] == "g-123"
    assert world.gateway[0][1]["x-eval-test-grant"] == "g-123"


def test_no_grant_header_without_a_grant(monkeypatch):
    monkeypatch.delenv("EVAL_TEST_GRANT", raising=False)
    assert "x-eval-test-grant" not in control_headers(None)


def test_redactions_are_recorded_as_counts_on_chat_and_tool_spans():
    from eval_agent_sdk import control_attributes
    from eval_agent_sdk.control import tool
    from eval_agent_sdk.tracing import HARNESS_POLICY_REDACTIONS, redactions_header

    assert control_attributes({"x-eval-policy-redactions": "pre_model:request-pii:agent:email=1"}) == {
        HARNESS_POLICY_REDACTIONS: "pre_model:request-pii:agent:email=1"}
    items = [{"hook": "pre_tool", "policy_id": "request-pii", "source": "agent", "type": "email", "count": 1},
             {"hook": "pre_tool", "policy_id": "request-pii", "source": "agent", "type": "person", "count": 2}]
    assert redactions_header(items) == "pre_tool:request-pii:agent:email=1,person=2"

    recorded = {}

    class FakeTurn:
        turn_id, session_id = "t1", "s1"

        def tool_call(self, **kw):
            recorded.update(kw)

    def platform(request):
        return httpx.Response(200, json={"result": "ok", "decision_id": 5, "decision": "redact", "redactions": items})

    tool(httpx.Client(transport=httpx.MockTransport(platform)), "http://p", "tok", "kb-search", "search",
         {"query": "x"}, turn=FakeTurn())
    assert recorded["control"]["x-eval-policy-redactions"] == "pre_tool:request-pii:agent:email=1,person=2"


def test_a_governed_call_sends_its_trace_context_and_links_the_gateway_span():
    """add-external-agent-policy-specs D11: the gateway's span lands in the agent's trace, and the agent's chat span
    links to it - the span with the messages as forwarded, after any redaction."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    world = World()
    gateway_span = "a1b2c3d4e5f60718"

    def gateway(request):
        world.gateway_handler(request)
        return httpx.Response(200, headers={"x-eval-decision": "redact", "x-eval-gateway-span-id": gateway_span},
                              json={"model": "ollama_chat/qwen3:8b", "usage": {"prompt_tokens": 9,
                                                                             "completion_tokens": 4},
                                    "choices": [{"message": {"content": "Helsinki"}}]})

    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(world.platform_handler),
                         flush_interval_s=0.05, tracer_provider=provider)
    models = client.models("http://gw.local", "sk-agent", groups={"default": "ext__default"},
                           transport=httpx.MockTransport(gateway))
    with client.turn("s1", input="capital of Finland?") as turn:
        models.chat("default", [{"role": "user", "content": "capital of Finland?"}], turn=turn)
        root = turn._root_span.get_span_context()
    client.close()
    _, headers = world.gateway[0]
    version, trace_hex, parent_hex, _flags = headers["traceparent"].split("-")
    assert trace_hex == format(root.trace_id, "032x") and parent_hex == format(root.span_id, "016x")
    chat = next(s for s in exporter.get_finished_spans() if s.name.startswith("chat"))
    assert chat.attributes["harness.gateway.span_id"] == gateway_span
    (link,) = chat.links
    assert format(link.context.span_id, "016x") == gateway_span and link.context.trace_id == root.trace_id


def test_no_trace_context_without_tracing():
    world = World()
    client = _client(world)
    models = client.models("http://gw.local", "sk-agent", groups={"default": "ext__default"},
                           transport=httpx.MockTransport(world.gateway_handler))
    with client.turn("s1", input="hi") as turn:
        models.chat("default", [{"role": "user", "content": "hi"}], turn=turn)
    client.close()
    assert "traceparent" not in world.gateway[0][1]


def test_a_turn_hands_off_to_a_person_and_reports_the_ticket():
    """add-human-handoff-ledger task 4.3: `Turn.handoff` asks the platform, `Turn.handoff_reference` reports back."""
    world = World()
    client = _client(world)
    with client.turn("s1", input="q", turn_id="t7") as t:
        out = t.handoff("billing-support", "duplicate charge", "mail jane@example.com; card 4111 1111 1111 1111",
                        summary="double charge")
        assert out["decision"] == "redact" and "[REDACTED_CARD]" in out["text"]
        assert t.handoff_reference(out["handoff_id"], "HD-1")["delivery"] == "reported"
        with pytest.raises(ControlDenied) as exc:
            t.handoff("legal-desk", "r", "x")
        assert exc.value.code == "unknown_destination"
    client.close()
    path, body = world.platform[0]
    assert path == "/api/control/v1/handoff"
    assert (body["turn_id"], body["session_id"], body["summary"]) == ("t7", "s1", "double charge")
    assert world.platform[1] == ("/api/control/v1/handoffs/h-1/reference", {"external_ref": "HD-1"})


def test_an_external_agent_reads_the_persons_reply():
    """add-human-handoff-ledger task 9.5: `handoff_status` returns the replies; another agent's hand-off is 404."""
    world = World()
    client = _client(world)
    status = client.handoff_status("h-1")
    assert status["replies"][0]["message"] == "Refunded; 3-5 days."
    with pytest.raises(ControlDenied) as exc:
        client.handoff_status("h-2")
    assert exc.value.code == "not_found"
    client.close()
