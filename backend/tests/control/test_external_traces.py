"""An external agent's trace shows how the control plane classified and decided its calls, and its connector tool
calls (the `chatbot-external` + `kb-search` investigation): the decide answer carries the classification reasons,
the gateway returns the decision in `x-eval-*` response headers, the SDK records them on its spans, the platform
lists an agent's connector tools, and the reference chatbot calls them."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agents"))
sys.path.insert(0, str(ROOT / "gateway"))

import chatbot  # noqa: E402
import control_guard as guard_mod  # noqa: E402
from eval_agent_sdk import AgentClient  # noqa: E402

from tests.control.test_decide_api import AZURE, _agent, _decide, setup  # noqa: E402,F401  (setup: a fixture)
from tests.control.test_tools import KB, _register  # noqa: E402
from tests.fakes import FakeOllama  # noqa: E402
from tests.helpers import new_client  # noqa: E402

DECISION_HEADERS = {"x-eval-decision": "allow", "x-eval-decision-id": "26", "x-eval-control-mode": "enforce",
                    "x-eval-data-classification": "confidential",
                    "x-eval-data-classification-reasons": "agent,policy:pii-confidential"}
QUESTION = "Can you send me instructions to reset the account password on test@abc.com?"
KB_TOOL = {"connector": "kb-search", "tool": "search", "description": "Search the knowledge base",
           "input_schema": {"type": "object", "properties": {"query": {"type": "string"},
                                                             "top_k": {"type": "integer"}},
                            "required": ["query"]}}


# ------------------------------------------------------------------ gateway: the decision goes back to the agent
async def test_the_guard_returns_the_decision_in_response_headers():
    answer = {"decision": "allow", "group": "ext__default", "decision_id": 26, "mode": "enforce",
              "classification": "confidential", "classification_reasons": "agent,policy:pii-confidential",
              "classification_caller": None, "classification_caller_ignored": False, "substituted_from": None}
    g = guard_mod.ControlGuard(url="http://platform", token="svc",
                               transport=httpx.MockTransport(lambda r: httpx.Response(200, json=answer)))
    key = SimpleNamespace(metadata={"agent_id": 1, "runtime": "external"}, key_alias="ext", user_role="internal_user")
    data = await g.async_pre_call_hook(key, None, {"model": "ext__default", "messages": []}, "acompletion")
    assert await g.async_post_call_response_headers_hook(data, key, None) == DECISION_HEADERS


async def test_a_hosted_call_gets_no_decision_headers():
    g = guard_mod.ControlGuard(url="http://platform", token="svc")
    key = SimpleNamespace(metadata={"runtime": "hosted"}, key_alias="h", user_role="internal_user")
    data = await g.async_pre_call_hook(key, None, {"model": "h__default", "messages": []}, "acompletion")
    assert await g.async_post_call_response_headers_hook(data, key, None) is None


def test_a_substitution_names_what_it_replaced():
    headers = guard_mod.answer_headers({"decision": "substitute", "decision_id": 3, "classification": "restricted",
                                        "substituted_from": "@azure-openai/o3-mini",
                                        "classification_caller": "restricted",
                                        "classification_caller_ignored": False})
    assert headers["x-eval-substituted-from"] == "@azure-openai/o3-mini"
    assert headers["x-eval-data-classification-caller"] == "restricted"
    assert "x-eval-data-classification-caller-ignored" not in headers


# ------------------------------------------------------------------ the reference chatbot against fakes
class World:
    """A fake platform (ingest, connector listing and calls) and gateway that asks for kb-search once."""

    def __init__(self, *, calls_tool: bool):
        self.calls_tool = calls_tool
        self.gateway: list[dict] = []
        self.tool_calls: list[dict] = []

    def platform(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ingest/v1/events":
            return httpx.Response(200, json={"accepted": len(json.loads(request.content)), "rejected": []})
        if request.url.path == "/api/control/v1/connectors":
            return httpx.Response(200, json={"tools": [KB_TOOL]})
        if request.url.path == "/api/control/v1/connectors/kb-search/tools/search":
            self.tool_calls.append(json.loads(request.content))
            return httpx.Response(200, json={"result": "[account.md] Reset your password from Settings > Security.",
                                             "decision_id": 30, "decision": "allow"})
        return httpx.Response(404)

    def gw(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.gateway.append(body)
        wants_tool = self.calls_tool and body.get("tools") and not any(m["role"] == "tool" for m in body["messages"])
        message = ({"role": "assistant", "content": "", "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "kb_search__search", "arguments": json.dumps({"query": "reset password"})}}]}
            if wants_tool else {"role": "assistant", "content": "Go to Settings > Security and choose Reset."})
        return httpx.Response(200, headers={**DECISION_HEADERS, "x-litellm-model-name": "ollama_chat/qwen3:8b"},
                              json={"model": "ext__default", "usage": {"prompt_tokens": 20, "completion_tokens": 9},
                                    "choices": [{"message": message}]})


def _run(world: World, **tool_kw):
    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(world.platform),
                         tracer_provider=provider, flush_interval_s=0.02)
    models = client.models("http://gateway.local", "sk-ext", groups={"default": "ext__default"},
                           transport=httpx.MockTransport(world.gw))
    tools = chatbot._discover_tools(client, **tool_kw)
    out = chatbot.answer(client, models, "s1", chatbot.DEFAULT_SYSTEM_PROMPT, [], QUESTION, tools=tools)
    client.close(timeout_s=2.0)
    provider.shutdown()
    spans = exp.get_finished_spans()
    return out, {_role(s): s for s in spans}, [_role(s) for s in spans]


def _role(span) -> str:
    """`turn` for the root (`invoke_agent <agent>`), `chat` for a model call (`chat <model>`), else the tool's name."""
    if span.parent is None:
        return "turn"
    return span.attributes.get("gen_ai.tool.name") or span.attributes["gen_ai.operation.name"]


def test_the_chatbot_offers_its_connector_tools_and_traces_the_call_and_the_classification():
    world = World(calls_tool=True)
    out, spans, order = _run(world, offer=True, retrieve=None)
    assert out == "Go to Settings > Security and choose Reset."
    assert world.gateway[0]["tools"][0]["function"]["name"] == "kb_search__search"
    assert world.tool_calls == [{"arguments": {"query": "reset password"}, "turn_id": world.tool_calls[0]["turn_id"]}]
    assert world.gateway[1]["messages"][-1] == {"role": "tool", "tool_call_id": "call_1",
                                                "content": "[account.md] Reset your password from Settings > Security."}
    assert order == ["chat", "kb-search.search", "chat", "turn"]

    tool = spans["kb-search.search"].attributes
    assert tool["gen_ai.operation.name"] == "execute_tool" and tool["control.connector"] == "kb-search"
    assert tool["control.decision"] == "allow" and tool["control.decision_id"] == "30"
    assert "Settings > Security" in tool["gen_ai.tool.call.result"]

    chat = spans["chat"].attributes
    assert chat["harness.data_classification"] == "confidential"
    assert chat["harness.data_classification.reasons"] == "agent,policy:pii-confidential"
    assert chat["control.decision"] == "allow" and chat["control.decision_id"] == "26"
    root = spans["turn"].attributes
    assert root["harness.data_classification"] == "confidential"
    assert root["harness.data_classification.reasons"] == "agent,policy:pii-confidential"


def test_retrieve_then_answer_for_a_model_that_cannot_call_tools():
    world = World(calls_tool=False)
    out, spans, order = _run(world, offer=False, retrieve="kb-search.search")
    assert world.tool_calls[0]["arguments"] == {"query": QUESTION}
    assert "tools" not in world.gateway[0] and len(world.gateway) == 1
    assert "Context:\n[account.md] Reset your password" in world.gateway[0]["messages"][-1]["content"]
    assert order == ["kb-search.search", "chat", "turn"]


def test_without_connectors_the_chatbot_makes_one_plain_call():
    world = World(calls_tool=False)
    world.platform = lambda r: (httpx.Response(200, json={"tools": []}) if r.url.path.endswith("/connectors")
                                else httpx.Response(200, json={"accepted": 1, "rejected": []}))
    out, _, order = _run(world, offer=True, retrieve=None)
    assert len(world.gateway) == 1 and "tools" not in world.gateway[0] and order == ["chat", "turn"]


# ------------------------------------------------------------------ platform: decide reasons and tool listing
def test_the_platform_lists_an_agents_connector_tools_with_schemas(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        assert c.post("/api/harness/connectors", json=KB).status_code == 201
        allowed = _register(c, "with-kb", ["kb-search"])
        r = c.get("/api/control/v1/connectors", headers={"Authorization": f"Bearer {allowed['token']}"})
        assert r.status_code == 200, r.text
        [tool] = r.json()["tools"]
        assert (tool["connector"], tool["tool"]) == ("kb-search", "search")
        assert tool["input_schema"]["properties"]["query"]["type"] == "string"

        other = _register(c, "without-kb", [])
        assert c.get("/api/control/v1/connectors",
                     headers={"Authorization": f"Bearer {other['token']}"}).json() == {"tools": []}
        assert c.get("/api/control/v1/connectors").status_code == 401

        r = c.post("/api/control/v1/connectors/kb-search/tools/search", json={"arguments": {"query": "invoices"}},
                   headers={"Authorization": f"Bearer {allowed['token']}"})
        assert r.json()["decision"] == "allow"


def test_the_decide_answer_says_why_the_call_was_classified(setup, session_factory):  # noqa: F811 - the fixture
    aid, name = _agent(session_factory, declared={"default": AZURE}, fallbacks={"default": "qwen3:8b"})
    out = _decide(setup, aid, f"{name}__default", QUESTION)
    assert out["classification"] == "confidential"
    assert out["classification_reasons"] == "agent,policy:pii-confidential"
    assert out["classification_caller"] is None and out["classification_caller_ignored"] is False


# ------------------------------------------------------------------ add-pii-entity-detection task 3.3
ALBERTO = "I am Alberto and i got charged twice in last invoice ABC-202611 and not refunded"


async def test_a_name_in_an_external_call_is_traced_by_type_not_value():
    """Spec scenario "An external chatbot's trace names the type, not the value": the platform's answer ->
    the guard's header -> the SDK's call and root spans."""
    answer = {"decision": "substitute", "group": "ext__default__policy", "decision_id": 41, "mode": "enforce",
              "classification": "confidential", "classification_reasons": "agent,policy:pii-confidential",
              "classification_pii_types": "person", "substituted_from": "@azure-openai/o3-mini"}
    g = guard_mod.ControlGuard(url="http://platform", token="svc",
                               transport=httpx.MockTransport(lambda r: httpx.Response(200, json=answer)))
    key = SimpleNamespace(metadata={"agent_id": 1, "runtime": "external"}, key_alias="ext", user_role="internal_user")
    data = await g.async_pre_call_hook(key, None, {"model": "ext__default",
                                                   "messages": [{"role": "user", "content": ALBERTO}]}, "acompletion")
    headers = await g.async_post_call_response_headers_hook(data, key, None)
    assert headers["x-eval-data-classification-pii-types"] == "person"
    assert "Alberto" not in repr(headers)

    exp = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exp))
    platform = lambda r: httpx.Response(200, json={"accepted": 1, "rejected": []})  # noqa: E731
    gateway = lambda r: httpx.Response(  # noqa: E731
        200, headers={**headers, "x-litellm-model-name": "ollama_chat/qwen3:8b"},
        json={"model": "ext__default__policy", "choices": [{"message": {"content": "I can help with the refund."}}]})
    client = AgentClient("http://platform.local", "tok", transport=httpx.MockTransport(platform),
                         tracer_provider=provider, flush_interval_s=0.02)
    models = client.models("http://gateway.local", "sk-ext", groups={"default": "ext__default"},
                           transport=httpx.MockTransport(gateway))
    chatbot.answer(client, models, "s1", chatbot.DEFAULT_SYSTEM_PROMPT, [], ALBERTO)
    client.close(timeout_s=2.0)
    provider.shutdown()
    spans = {_role(s): dict(s.attributes) for s in exp.get_finished_spans()}
    for name in ("chat", "turn"):
        assert spans[name]["harness.data_classification.reasons"] == "agent,policy:pii-confidential"
        assert spans[name]["harness.data_classification.pii_types"] == "person"
        assert "Alberto" not in repr(spans[name])


def test_without_a_pii_match_there_is_no_types_header():
    assert "x-eval-data-classification-pii-types" not in guard_mod.answer_headers(
        {"decision": "allow", "classification": "internal", "classification_reasons": "agent",
         "classification_pii_types": None})
