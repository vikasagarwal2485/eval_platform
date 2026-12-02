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
