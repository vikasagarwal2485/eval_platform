"""The gateway's control guard (add-shared-control-plane D1, D3, D6; spec `agent-llm-gateway`).

A LiteLLM proxy callback, registered in `config.yaml` (`litellm_settings.callbacks: control_guard.proxy_handler_instance`).
Before every request made with an **external** agent's virtual key it asks the platform's decision service
(`POST {EVAL_CONTROL_URL}/api/control/v1/decide`) and applies the answer:

- `allow` - the request goes on unchanged;
- `substitute` - `model` is rewritten to the fallback group the decision names;
- `redact` - the messages are replaced with the redacted ones;
- `deny` - the request is rejected with HTTP 403 and `{code, reason, decision_id}`; nothing reaches a provider.

After the call, the success and failure hooks report usage (`/api/control/v1/usage`) for per-turn budgets, and
the response carries the decision back to the agent in `x-eval-*` headers (decision, classification and its
reasons, any substitution), which the agent SDK records on the call's span.

- **Hosted keys** (metadata `runtime: hosted`) are not checked again: the hosted runtime made the same decision
  in-process and recorded it. The same holds for a router's platform-held `control` key and the platform's
  `evaluation` key (the live evaluator).
- **Failure (D6).** When the decision service does not answer within `EVAL_CONTROL_TIMEOUT_S` (default 2), an agent
  last seen in `monitor` mode (cached 60 s) is let through and the failure logged; every other request is refused
  with 503 `control_plane_unavailable`. `EVAL_CONTROL_FAIL_MODE=open` (local development only) lets every request
  through instead.

- **Gateway span (add-external-agent-policy-specs D11).** With `EVAL_OTEL_ENDPOINT` set (an OTLP gRPC endpoint, as for
  the agents), each decided call gets a `chat <group>` span in the agent's own trace (the SDK sends `traceparent`):
  the decision, its redaction counts and revision, and `gen_ai.input.messages` - the messages exactly as forwarded to
  the provider, so after any redaction. The agent cannot record those itself: it only ever has the text it sent. The
  span's id goes back in `x-eval-gateway-span-id`, and the SDK links its own chat span to it.
  `EVAL_GATEWAY_CAPTURE_MESSAGES=false` keeps the span but leaves the messages out.

Configuration (the gateway's environment): `EVAL_CONTROL_URL`, `EVAL_CONTROL_TOKEN`, `EVAL_CONTROL_TIMEOUT_S`,
`EVAL_CONTROL_FAIL_MODE`, `EVAL_OTEL_ENDPOINT`, `EVAL_GATEWAY_CAPTURE_MESSAGES`.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any

import httpx

try:  # the proxy's base class; absent when the guard's logic is unit-tested outside the gateway
    from litellm.integrations.custom_logger import CustomLogger
except ImportError:  # pragma: no cover - exercised only without litellm installed
    class CustomLogger:  # type: ignore[no-redef]
        pass

try:
    from fastapi import HTTPException
except ImportError:  # pragma: no cover
    class HTTPException(Exception):  # type: ignore[no-redef]
        def __init__(self, status_code: int, detail: Any = None):
            super().__init__(detail)
            self.status_code, self.detail = status_code, detail

log = logging.getLogger("control_guard")

# `x-eval-test-grant` (add-external-agent-policy-specs D4): a Test console spawn's grant - the decision service alone
# checks it and decides under the staged revision only when it is valid
CONTROL_HEADERS = ("x-eval-turn-id", "x-eval-session-id", "x-eval-data-classification", "x-eval-route-id",
                   "x-eval-test-grant")
MODE_CACHE_S = 60.0
DECISION_KEY = "control_decision_id"
ANSWER_KEY = "control_answer_headers"
SPAN_KEY = "control_gateway_span"  # a string key into the guard's open spans (metadata must stay serialisable)
SPAN_HEADER = "x-eval-gateway-span-id"
SPAN_MAX_AGE_S = 900.0  # a span whose call never reported back is ended after this long
MESSAGES_MAX_CHARS = 64_000

# span attribute names - the same as the agent SDK's (`agents/eval_agent_sdk/tracing.py`) and the hosted runtime's
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_INPUT_MESSAGES = "gen_ai.input.messages"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_AGENT_ID = "gen_ai.agent.id"
CONTROL_DECISION = "control.decision"
CONTROL_DECISION_ID = "control.decision_id"
CONTROL_MODE = "control.mode"
HARNESS_POLICY_REDACTIONS = "harness.policy.redactions"
HARNESS_GOVERNANCE_REVISION = "harness.governance.revision"
HARNESS_DATA_CLASSIFICATION = "harness.data_classification"
HARNESS_SUBSTITUTED_FROM = "harness.model.substituted_from"
HARNESS_INPUT_MESSAGES_TRUNCATED = "harness.input_messages_truncated"
ERROR_TYPE = "error.type"
TURN_ID = "turn.id"


def semconv_messages(messages: list[dict]) -> str:
    """Chat messages in the GenAI semconv JSON form for `gen_ai.input.messages` - the hosted runtime's format
    (`app/harness/telemetry.py` `semconv_messages`)."""
    out = []
    for m in messages:
        content = m.get("content")
        parts = [{"type": "text", "content": content}] if isinstance(content, str) and content else []
        if isinstance(content, list):  # content parts: keep the text ones
            parts = [{"type": "text", "content": p.get("text")} for p in content
                     if isinstance(p, dict) and p.get("type") == "text" and p.get("text")]
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            parts.append({"type": "tool_call", "id": tc.get("id"), "name": fn.get("name"),
                          "arguments": fn.get("arguments")})
        out.append({"role": m.get("role"), "parts": parts})
    return json.dumps(out, ensure_ascii=False)


def _setup_tracer_provider():
    """The gateway's own tracer provider from `EVAL_OTEL_ENDPOINT`, or None (tracing off, or the OTel SDK missing)."""
    endpoint = os.environ.get("EVAL_OTEL_ENDPOINT")
    if not endpoint:
        return None
    try:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=Resource.create({"service.name": "llm-gateway"}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, insecure=True, timeout=2)))
        return provider
    except Exception:  # pragma: no cover - a missing or broken OTel SDK never stops the gateway
        log.warning("gateway tracing is off: the OpenTelemetry SDK could not be set up", exc_info=True)
        return None


def answer_headers(answer: dict) -> dict[str, str]:
    """The response headers that carry a decision back to the agent (spec `agent-llm-gateway`). Empty values are
    left out; header values are ASCII-safe because every field is an identifier, a level or a code."""
    fields = {
        "x-eval-decision": answer.get("decision"),
        "x-eval-decision-id": answer.get("decision_id"),
        "x-eval-control-mode": answer.get("mode"),
        "x-eval-would-decision": answer.get("would_decision"),
        "x-eval-data-classification": answer.get("classification"),
        "x-eval-data-classification-reasons": answer.get("classification_reasons"),
        "x-eval-data-classification-caller": answer.get("classification_caller"),
        "x-eval-data-classification-caller-ignored": "true" if answer.get("classification_caller_ignored") else None,
        "x-eval-data-classification-pii-types": answer.get("classification_pii_types"),
        "x-eval-substituted-from": answer.get("substituted_from"),
        # add-external-agent-policy-specs D7: what the policies redacted, as counts - never any text
        "x-eval-policy-redactions": answer.get("redactions_header"),
        "x-eval-governance-revision": answer.get("governance_revision"),
    }
    return {k: str(v) for k, v in fields.items() if v not in (None, "", False)}


def _messages(data: dict) -> list[dict]:
    """The request's messages, or its input/prompt as one user message (embeddings, text completions)."""
    if isinstance(data.get("messages"), list):
        return data["messages"]
    for field in ("input", "prompt"):
        value = data.get(field)
        if isinstance(value, str):
            return [{"role": "user", "content": value}]
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            return [{"role": "user", "content": "\n".join(value)}]
    return []


def _headers(data: dict) -> dict[str, str]:
    raw = ((data.get("proxy_server_request") or {}).get("headers") or {})
    lower = {str(k).lower(): v for k, v in raw.items()}
    return {h: str(lower[h]) for h in CONTROL_HEADERS if h in lower}


class ControlGuard(CustomLogger):
    def __init__(self, *, url: str | None = None, token: str | None = None, timeout_s: float | None = None,
                 fail_mode: str | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 tracer_provider: Any = None, capture_messages: bool | None = None):
        super().__init__()
        self.url = (url or os.environ.get("EVAL_CONTROL_URL") or "http://127.0.0.1:8000").rstrip("/")
        self.token = token if token is not None else os.environ.get("EVAL_CONTROL_TOKEN", "")
        self.timeout_s = timeout_s if timeout_s is not None else float(os.environ.get("EVAL_CONTROL_TIMEOUT_S", "2"))
        self.fail_mode = (fail_mode or os.environ.get("EVAL_CONTROL_FAIL_MODE") or "closed").lower()
        self._transport = transport
        self._modes: dict[Any, tuple[str, float]] = {}  # agent_id -> (mode, seen at)
        self._tracer_provider = tracer_provider if tracer_provider is not None else _setup_tracer_provider()
        if capture_messages is None:
            capture_messages = os.environ.get("EVAL_GATEWAY_CAPTURE_MESSAGES", "true").lower() not in ("0", "false",
                                                                                                    "no")
        self.capture_messages = capture_messages
        self._spans: dict[str, tuple[Any, float]] = {}  # key -> (open span, started at)
        if self.fail_mode == "open":
            log.warning("EVAL_CONTROL_FAIL_MODE=open: external calls are let through when the control plane is down")

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.url, timeout=self.timeout_s, transport=self._transport,
                                 headers={"Authorization": f"Bearer {self.token}"})

    def _cached_mode(self, agent_id) -> str | None:
        hit = self._modes.get(agent_id)
        return hit[0] if hit and time.monotonic() - hit[1] < MODE_CACHE_S else None

    # ---------------------------------------------------------------- before the call
    async def async_pre_call_hook(self, user_api_key_dict, cache, data: dict, call_type, **_kw):
        metadata = dict(getattr(user_api_key_dict, "metadata", None) or {})
        if metadata.get("runtime") in ("hosted", "control", "evaluation"):
            # decided in-process by the platform - the hosted runtime, catalog routing on an external router's behalf
            # with its platform-held control key, or the live evaluator, which already chose only evaluators the
            # turn's classification allows - and recorded there (design.md D2, D8; route-live-evaluation D4)
            return data
        if getattr(user_api_key_dict, "user_role", None) == "proxy_admin" and not metadata:
            return data  # the master key: the platform's own administration, never an agent's call
        agent_id = metadata.get("agent_id")
        body = {"group": data.get("model"), "messages": _messages(data), "key_metadata": metadata,
                "key_alias": getattr(user_api_key_dict, "key_alias", None), "headers": _headers(data)}
        try:
            async with self._client() as client:
                resp = await client.post("/api/control/v1/decide", json=body)
            resp.raise_for_status()
            answer = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            return self._unavailable(data, agent_id, exc)
        if agent_id is not None and answer.get("mode"):
            self._modes[agent_id] = (answer["mode"], time.monotonic())
        decision = answer.get("decision")
        if decision == "deny":
            self._deny_span(data, metadata, answer)
            raise HTTPException(status_code=403, detail={
                "error": {"code": answer.get("code") or "denied", "message": answer.get("reason") or "denied",
                          "decision_id": answer.get("decision_id"), "classification": answer.get("classification")}})
        if decision == "substitute" and answer.get("group"):
            data["model"] = answer["group"]
            data.pop("fallbacks", None)  # a request-named fallback must not route around the decision
        if decision in ("substitute", "redact") and answer.get("messages") is not None and "messages" in data:
            data["messages"] = answer["messages"]
        meta = data.setdefault("metadata", {})
        meta[DECISION_KEY] = answer.get("decision_id")
        meta[ANSWER_KEY] = answer_headers(answer)
        self._start_span(data, metadata, answer)
        return data

    # ---------------------------------------------------------------- the gateway span (D11)
    def _span(self, data: dict, metadata: dict, answer: dict, *, start_time: int | None = None):
        if self._tracer_provider is None:
            return None
        try:
            from opentelemetry.trace import SpanKind
            from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

            raw = ((data.get("proxy_server_request") or {}).get("headers") or {})
            carrier = {str(k).lower(): str(v) for k, v in raw.items()}
            parent = TraceContextTextMapPropagator().extract(carrier)
            span = self._tracer_provider.get_tracer("llm_gateway").start_span(
                f"chat {data.get('model')}", context=parent, kind=SpanKind.SERVER, start_time=start_time)
            attrs = {
                GEN_AI_OPERATION_NAME: "chat", GEN_AI_REQUEST_MODEL: data.get("model"),
                GEN_AI_AGENT_ID: metadata.get("agent_id"), TURN_ID: carrier.get("x-eval-turn-id"),
                CONTROL_DECISION: answer.get("decision"), CONTROL_DECISION_ID: answer.get("decision_id"),
                CONTROL_MODE: answer.get("mode"), HARNESS_POLICY_REDACTIONS: answer.get("redactions_header"),
                HARNESS_GOVERNANCE_REVISION: answer.get("governance_revision"),
                HARNESS_DATA_CLASSIFICATION: answer.get("classification"),
                HARNESS_SUBSTITUTED_FROM: answer.get("substituted_from"),
            }
            for k, v in attrs.items():
                if v not in (None, ""):
                    span.set_attribute(k, v if isinstance(v, bool | int | float | str) else str(v))
            return span
        except Exception:  # tracing never fails a call
            log.warning("could not start the gateway span", exc_info=True)
            return None

    def _set_messages(self, span, messages: list[dict]) -> None:
        if not self.capture_messages or not messages:
            return
        text = semconv_messages(messages)
        if len(text) > MESSAGES_MAX_CHARS:
            text = text[:MESSAGES_MAX_CHARS]
            span.set_attribute(HARNESS_INPUT_MESSAGES_TRUNCATED, True)
        span.set_attribute(GEN_AI_INPUT_MESSAGES, text)

    def _start_span(self, data: dict, metadata: dict, answer: dict) -> None:
        span = self._span(data, metadata, answer)
        if span is None:
            return
        self._set_messages(span, _messages(data))  # as forwarded: after any redaction or substitution
        key = uuid.uuid4().hex
        self._prune()
        self._spans[key] = (span, time.monotonic())
        data["metadata"][SPAN_KEY] = key
        data["metadata"][ANSWER_KEY][SPAN_HEADER] = format(span.get_span_context().span_id, "016x")

    def _deny_span(self, data: dict, metadata: dict, answer: dict) -> None:
        """A refused call reached no model: its span records the decision only, never the messages."""
        span = self._span(data, metadata, answer)
        if span is not None:
            from opentelemetry.trace import Status, StatusCode

            span.set_attribute(ERROR_TYPE, answer.get("code") or "denied")
            span.set_status(Status(StatusCode.ERROR, answer.get("reason") or "denied"))
            span.end()

    def _prune(self) -> None:
        now = time.monotonic()
        for key in [k for k, (_, t) in self._spans.items() if now - t > SPAN_MAX_AGE_S]:
            span, _ = self._spans.pop(key)
            span.end()

    def _finish_span(self, kwargs: dict, response_obj, error: Any = None) -> None:
        params = kwargs.get("litellm_params") or {}
        key = None
        for meta in (params.get("metadata") or {}, kwargs.get("metadata") or {}):
            key = key or meta.get(SPAN_KEY)
        entry = self._spans.pop(key, None) if key else None
        if entry is None:
            return
        span = entry[0]
        try:
            if response_obj is not None:
                if (model := getattr(response_obj, "model", None)) is not None:
                    span.set_attribute(GEN_AI_RESPONSE_MODEL, str(model))
                usage = getattr(response_obj, "usage", None)
                for attr, field in ((GEN_AI_USAGE_INPUT_TOKENS, "prompt_tokens"),
                                    (GEN_AI_USAGE_OUTPUT_TOKENS, "completion_tokens")):
                    value = getattr(usage, field, None) if usage is not None else None
                    if isinstance(value, int):
                        span.set_attribute(attr, value)
            if error is not None:
                from opentelemetry.trace import Status, StatusCode

                span.set_attribute(ERROR_TYPE, type(error).__name__ if isinstance(error, BaseException) else "_OTHER")
                span.set_status(Status(StatusCode.ERROR, str(error)[:500]))
        finally:
            span.end()

    def _unavailable(self, data: dict, agent_id, exc: Exception):
        if self.fail_mode == "open" or self._cached_mode(agent_id) == "monitor":
            log.warning("control plane unavailable (%s); letting a %s call through", exc,
                        "monitored" if self.fail_mode != "open" else "fail-open")
            return data
        raise HTTPException(status_code=503, detail={"error": {
            "code": "control_plane_unavailable",
            "message": f"the control plane did not answer ({type(exc).__name__}); the call was not sent"}})

    # ---------------------------------------------------------------- after the call
    @staticmethod
    def _decision_id(kwargs: dict) -> Any:
        params = kwargs.get("litellm_params") or {}
        for meta in (params.get("metadata") or {}, kwargs.get("metadata") or {}):
            if DECISION_KEY in meta:
                return meta[DECISION_KEY]
        return None

    async def _report(self, kwargs: dict, response_obj) -> None:
        decision_id = self._decision_id(kwargs)
        if decision_id is None:
            return
        usage = getattr(response_obj, "usage", None)
        tokens = getattr(usage, "total_tokens", None) if usage is not None else None
        body = {"decision_id": decision_id, "tokens": tokens, "cost": kwargs.get("response_cost"),
                "model": getattr(response_obj, "model", None)}
        try:
            async with self._client() as client:
                await client.post("/api/control/v1/usage", json=body)
        except httpx.HTTPError as exc:
            log.warning("could not report usage for decision %s: %s", decision_id, exc)

    async def async_post_call_response_headers_hook(self, data, user_api_key_dict, response, request_headers=None):
        """The decision travels back to the agent with the response (`x-eval-*` headers), so the agent's own trace
        can show how the call was classified and decided - as a hosted turn's trace does."""
        return (((data or {}).get("metadata") or {}).get(ANSWER_KEY)) or None

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._finish_span(kwargs, response_obj)
        await self._report(kwargs, response_obj)

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        self._finish_span(kwargs, None, error=kwargs.get("exception") or "call failed")
        await self._report(kwargs, None)


proxy_handler_instance = ControlGuard()
