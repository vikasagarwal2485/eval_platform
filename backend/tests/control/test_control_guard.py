"""add-shared-control-plane task 3.2: the gateway's control guard, against a stub decision service."""

from __future__ import annotations

import importlib.util
import json
import pathlib
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

GUARD = pathlib.Path(__file__).resolve().parents[3] / "gateway" / "control_guard.py"
spec = importlib.util.spec_from_file_location("control_guard_under_test", GUARD)
guard_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard_mod)


def _key(**metadata):
    return SimpleNamespace(metadata=metadata, key_alias="ext-chat", user_role="internal_user")


def _data(**over):
    return {"model": "ext-chat__default", "messages": [{"role": "user", "content": "hi"}],
            "proxy_server_request": {"headers": {"X-Eval-Turn-Id": "t1", "x-eval-data-classification": "restricted",
                                                 "x-other": "ignored"}}, **over}


def _guard(answer=None, *, fail=False, calls=None, **kw):
    def handler(request: httpx.Request):
        if calls is not None:
            calls.append((request.url.path, json.loads(request.content), request.headers.get("authorization")))
        if fail:
            raise httpx.ConnectTimeout("timed out", request=request)
        return httpx.Response(200, json=answer or {})

    return guard_mod.ControlGuard(url="http://platform", token="svc", transport=httpx.MockTransport(handler), **kw)


async def test_an_allowed_call_goes_on_unchanged_and_carries_its_decision():
    calls = []
    g = _guard({"decision": "allow", "group": "ext-chat__default", "decision_id": 7, "mode": "enforce"}, calls=calls)
    out = await g.async_pre_call_hook(_key(agent_id=1, runtime="external"), None, _data(), "acompletion")
    assert out["model"] == "ext-chat__default" and out["metadata"]["control_decision_id"] == 7
    path, body, auth = calls[0]
    assert path == "/api/control/v1/decide" and auth == "Bearer svc"
    assert body["headers"] == {"x-eval-turn-id": "t1", "x-eval-data-classification": "restricted"}
    assert body["key_metadata"] == {"agent_id": 1, "runtime": "external"} and body["group"] == "ext-chat__default"


async def test_a_substituted_call_goes_to_the_fallback_group_with_no_request_fallbacks():
    answer = {"decision": "substitute", "group": "ext-chat__default__policy", "decision_id": 8,
              "messages": [{"role": "user", "content": "hi"}], "mode": "enforce"}
    out = await _guard(answer).async_pre_call_hook(_key(agent_id=1), None, _data(fallbacks=["x"]), "acompletion")
    assert out["model"] == "ext-chat__default__policy" and "fallbacks" not in out


async def test_a_redacted_call_sends_the_redacted_messages():
    answer = {"decision": "redact", "group": "ext-chat__default", "decision_id": 9, "mode": "enforce",
              "messages": [{"role": "user", "content": "card [REDACTED]"}]}
    out = await _guard(answer).async_pre_call_hook(_key(agent_id=1), None, _data(), "acompletion")
    assert out["messages"] == [{"role": "user", "content": "card [REDACTED]"}]


async def test_a_refused_call_raises_403_with_the_reason():
    answer = {"decision": "deny", "code": "provider_not_allowed", "reason": "Azure is not allowed for confidential",
              "decision_id": 10, "classification": "confidential", "mode": "enforce"}
    with pytest.raises(HTTPException) as exc:
        await _guard(answer).async_pre_call_hook(_key(agent_id=1), None, _data(), "acompletion")
    assert exc.value.status_code == 403
    assert exc.value.detail["error"]["code"] == "provider_not_allowed" and exc.value.detail["error"]["decision_id"] == 10


async def test_hosted_keys_and_the_master_key_are_not_checked_again():
    calls = []
    g = _guard({"decision": "deny"}, calls=calls)
    data = _data()
    assert await g.async_pre_call_hook(_key(agent_id=2, runtime="hosted"), None, data, "acompletion") is data
    admin = SimpleNamespace(metadata={}, key_alias=None, user_role="proxy_admin")
    assert await g.async_pre_call_hook(admin, None, _data(), "acompletion") is not None
    assert calls == []


async def test_the_platform_evaluator_key_is_not_decided_again():
    """route-live-evaluation-through-gateway task 1.3."""
    calls = []
    g = _guard({"decision": "deny"}, calls=calls)
    data = _data()
    key = SimpleNamespace(metadata={"runtime": "evaluation", "owner": "platform"}, key_alias="platform-evaluator",
                          user_role="internal_user")
    assert await g.async_pre_call_hook(key, None, data, "acompletion") is data and calls == []


async def test_it_fails_closed_when_the_control_plane_is_down():
    with pytest.raises(HTTPException) as exc:
        await _guard(fail=True).async_pre_call_hook(_key(agent_id=1), None, _data(), "acompletion")
    assert exc.value.status_code == 503 and exc.value.detail["error"]["code"] == "control_plane_unavailable"


async def test_a_monitored_agent_is_let_through_when_the_control_plane_is_down():
    g = _guard({"decision": "allow", "group": "ext-chat__default", "decision_id": 1, "mode": "monitor"})
    await g.async_pre_call_hook(_key(agent_id=5), None, _data(), "acompletion")  # learns the mode
    g._transport = httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r)))
    out = await g.async_pre_call_hook(_key(agent_id=5), None, _data(), "acompletion")
    assert out["model"] == "ext-chat__default"


async def test_fail_open_is_for_local_development():
    out = await _guard(fail=True, fail_mode="open").async_pre_call_hook(_key(agent_id=1), None, _data(), "acompletion")
    assert out["model"] == "ext-chat__default"


async def test_usage_is_reported_after_the_call():
    calls = []
    g = _guard({}, calls=calls)
    kwargs = {"litellm_params": {"metadata": {"control_decision_id": 11}}, "response_cost": 0.002}
    response = SimpleNamespace(usage=SimpleNamespace(total_tokens=42), model="ollama_chat/qwen3:8b")
    await g.async_log_success_event(kwargs, response, None, None)
    assert calls == [("/api/control/v1/usage", {"decision_id": 11, "tokens": 42, "cost": 0.002,
                                                "model": "ollama_chat/qwen3:8b"}, "Bearer svc")]


async def test_embeddings_input_is_decided_as_a_user_message():
    calls = []
    g = _guard({"decision": "allow", "group": "ext-chat__default", "decision_id": 1}, calls=calls)
    data = {"model": "ext-chat__default", "input": ["jane@example.com"]}
    await g.async_pre_call_hook(_key(agent_id=1), None, data, "aembedding")
    assert calls[0][1]["messages"] == [{"role": "user", "content": "jane@example.com"}]


async def test_the_test_grant_is_forwarded_and_the_redactions_come_back_as_a_header():
    """add-external-agent-policy-specs: the grant reaches the decision service (which alone checks it), and the
    policy redactions travel back to the agent as counts."""
    calls = []
    answer = {"decision": "redact", "group": "ext-chat__default", "decision_id": 9, "mode": "enforce",
              "messages": [{"role": "user", "content": "mail [REDACTED_EMAIL]"}], "governance_revision": 2,
              "redactions_header": "pre_model:request-pii:agent:email=1"}
    data = _data()
    data["proxy_server_request"]["headers"]["x-eval-test-grant"] = "g-123"
    out = await _guard(answer, calls=calls).async_pre_call_hook(_key(agent_id=1), None, data, "acompletion")
    assert calls[0][1]["headers"]["x-eval-test-grant"] == "g-123"
    headers = out["metadata"]["control_answer_headers"]
    assert headers["x-eval-policy-redactions"] == "pre_model:request-pii:agent:email=1"
    assert headers["x-eval-governance-revision"] == "2"


# ------------------------------------------------------------------ add-external-agent-policy-specs D11: gateway span
def _traced_guard(answer, **kw):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return _guard(answer, tracer_provider=provider, **kw), exporter


TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
PARENT_ID = "00f067aa0ba902b7"
REDACTED = {"decision": "redact", "group": "ext-chat__default", "decision_id": 9, "mode": "enforce",
            "messages": [{"role": "system", "content": "be brief"},
                         {"role": "user", "content": "I am [REDACTED_PERSON], mail [REDACTED_EMAIL]"}],
            "governance_revision": 2, "redactions_header": "pre_model:request-pii:agent:email=1,person=1"}


def _traced_data():
    data = _data(messages=[{"role": "system", "content": "be brief"},
                           {"role": "user", "content": "I am Maria, mail maria@xyz.com"}])
    data["proxy_server_request"]["headers"]["traceparent"] = f"00-{TRACE_ID}-{PARENT_ID}-01"
    return data


async def test_the_gateway_span_records_the_messages_as_forwarded_in_the_agents_trace():
    g, exporter = _traced_guard(REDACTED)
    out = await g.async_pre_call_hook(_key(agent_id=18, runtime="external"), None, _traced_data(), "acompletion")
    span_hex = out["metadata"]["control_answer_headers"]["x-eval-gateway-span-id"]
    kwargs = {"litellm_params": {"metadata": out["metadata"]}}
    response = SimpleNamespace(usage=SimpleNamespace(total_tokens=30, prompt_tokens=20, completion_tokens=10),
                               model="ollama_chat/qwen3:8b")
    await g.async_log_success_event(kwargs, response, None, None)
    (span,) = exporter.get_finished_spans()
    # in the agent's trace, under the span that sent the traceparent
    assert format(span.context.trace_id, "032x") == TRACE_ID and format(span.parent.span_id, "016x") == PARENT_ID
    assert format(span.context.span_id, "016x") == span_hex and span.name == "chat ext-chat__default"
    a = span.attributes
    sent = json.loads(a["gen_ai.input.messages"])
    assert sent[1] == {"role": "user", "parts": [{"type": "text",
                                                  "content": "I am [REDACTED_PERSON], mail [REDACTED_EMAIL]"}]}
    assert "maria" not in a["gen_ai.input.messages"].lower()  # never the text before redaction
    assert (a["control.decision"], a["control.decision_id"], a["harness.governance.revision"]) == ("redact", 9, 2)
    assert a["harness.policy.redactions"] == "pre_model:request-pii:agent:email=1,person=1"
    assert (a["gen_ai.agent.id"], a["turn.id"], a["gen_ai.response.model"]) == (18, "t1", "ollama_chat/qwen3:8b")
    assert (a["gen_ai.usage.input_tokens"], a["gen_ai.usage.output_tokens"]) == (20, 10)
    assert g._spans == {}  # ended and forgotten


async def test_a_refused_call_gets_a_span_without_messages():
    g, exporter = _traced_guard({"decision": "deny", "code": "provider_not_allowed", "reason": "no", "decision_id": 3,
                                 "mode": "enforce"})
    with pytest.raises(HTTPException):
        await g.async_pre_call_hook(_key(agent_id=18), None, _traced_data(), "acompletion")
    (span,) = exporter.get_finished_spans()
    assert span.attributes["control.decision"] == "deny" and "gen_ai.input.messages" not in span.attributes
    assert span.attributes["error.type"] == "provider_not_allowed" and not span.status.is_ok


async def test_message_capture_can_be_turned_off_and_a_failed_call_ends_its_span():
    g, exporter = _traced_guard(REDACTED, capture_messages=False)
    out = await g.async_pre_call_hook(_key(agent_id=18), None, _traced_data(), "acompletion")
    await g.async_log_failure_event({"litellm_params": {"metadata": out["metadata"]},
                                     "exception": TimeoutError("upstream")}, None, None, None)
    (span,) = exporter.get_finished_spans()
    assert "gen_ai.input.messages" not in span.attributes and span.attributes["control.decision"] == "redact"
    assert span.attributes["error.type"] == "TimeoutError" and not span.status.is_ok


async def test_without_tracing_there_is_no_span_header():
    out = await _guard(REDACTED).async_pre_call_hook(_key(agent_id=18), None, _traced_data(), "acompletion")
    assert "x-eval-gateway-span-id" not in out["metadata"]["control_answer_headers"]


def test_the_gateway_uses_the_sdks_attribute_names():
    import sys

    sys.path.insert(0, str(GUARD.parents[1] / "agents"))
    from eval_agent_sdk import tracing as sdk

    for name in ("GEN_AI_OPERATION_NAME", "GEN_AI_REQUEST_MODEL", "GEN_AI_INPUT_MESSAGES", "GEN_AI_AGENT_ID",
                 "CONTROL_DECISION", "CONTROL_DECISION_ID", "CONTROL_MODE", "HARNESS_POLICY_REDACTIONS",
                 "HARNESS_GOVERNANCE_REVISION", "HARNESS_DATA_CLASSIFICATION", "HARNESS_SUBSTITUTED_FROM",
                 "ERROR_TYPE"):
        assert getattr(guard_mod, name) == getattr(sdk, name), name
    assert sdk.CONTROL_HEADER_ATTRIBUTES[guard_mod.SPAN_HEADER] == sdk.HARNESS_GATEWAY_SPAN_ID
