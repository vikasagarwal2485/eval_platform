"""The SDK's side of the shared control plane (add-shared-control-plane D11).

- `GovernedModels` (from `AgentClient.models(...)`): an OpenAI-compatible chat client pointed at the shared gateway.
  It addresses the agent's own model groups by declared key (`chat("default", messages)` calls
  `<slug>__default`), sends the control headers the gateway's guard reads (the turn, the session, any data
  classification the agent received, and the route behind a hand-off), and records each successful call on the
  turn. A refused call raises `ControlDenied` with the platform's reason; an unreachable control plane raises
  `ControlUnavailable`. Neither is ever retried against a provider directly.
- `control_headers(turn)` returns the same headers for a framework client, e.g.
  `ChatOpenAI(base_url=gateway, api_key=key, default_headers=control_headers(turn))`.
- `route(...)` and `tool(...)` call the platform's shared task-catalog routing and registered connectors;
  `connector_tools(...)` lists the connector tools the agent may call (with their input schemas, ready to offer a
  model as function tools).

Every governed call's span records how the control plane decided it: the gateway returns the decision in `x-eval-*`
response headers (decision, data classification and its reasons, any substitution), and a connector call's answer
carries its decision id.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from eval_agent_sdk.tracing import redactions_header

KNOWN_CODES = ("provider_not_allowed", "policy", "budget_exceeded", "unmanaged_key", "group_not_owned",
               "control_plane_unavailable", "connector_not_allowed", "connector_allowlist", "org_connectors",
               "agent_paused",
               # add-human-handoff-ledger: why a hand-off to a person was refused
               "unknown_destination", "destination_not_allowed", "classification_above_destination",
               "pii_detection_failed", "handoff_denied")


class ControlDenied(RuntimeError):
    """The control plane refused a call. `code` names why (e.g. `provider_not_allowed`), `reason` explains it."""

    def __init__(self, code: str, reason: str, decision_id: Any = None, classification: str | None = None):
        super().__init__(f"refused by the control plane ({code}): {reason}")
        self.code, self.reason, self.decision_id, self.classification = code, reason, decision_id, classification


class ControlUnavailable(RuntimeError):
    """The control plane could not decide, so the call was not sent."""


TEST_GRANT_ENV = "EVAL_TEST_GRANT"
TEST_GRANT_HEADER = "x-eval-test-grant"


def test_grant_headers() -> dict[str, str]:
    """add-external-agent-policy-specs (D4): a Test console spawn's platform-issued grant, from the environment the
    platform spawned this process with (inherited by its hand-off children). The platform alone checks it."""
    grant = os.environ.get(TEST_GRANT_ENV)
    return {TEST_GRANT_HEADER: grant} if grant else {}


def control_headers(turn=None, *, data_classification: str | None = None, route_id: Any = None) -> dict[str, str]:
    """The headers the gateway's control guard reads (design.md D3). `turn` supplies its ids, and any classification
    or route id it carries; explicit arguments override them. A Test console spawn's grant is included."""
    out: dict[str, str] = dict(test_grant_headers())
    if turn is not None:
        out["x-eval-turn-id"] = str(turn.turn_id)
        out["x-eval-session-id"] = str(turn.session_id)
        data_classification = data_classification or getattr(turn, "data_classification", None)
        route_id = route_id if route_id is not None else getattr(turn, "route_id", None)
    if data_classification:
        out["x-eval-data-classification"] = data_classification
    if route_id is not None:
        out["x-eval-route-id"] = str(route_id)
    return out


def trace_headers(turn=None) -> dict[str, str]:
    """W3C `traceparent` for the turn's own trace (add-external-agent-policy-specs D11), so the gateway's span of this
    call - the messages as forwarded, after any redaction - lands in the agent's trace under its root span. Empty
    when the turn has no live trace (tracing off)."""
    ctx = getattr(turn, "_root_ctx", None) if turn is not None else None
    if ctx is None:
        return {}
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    carrier: dict[str, str] = {}
    TraceContextTextMapPropagator().inject(carrier, context=ctx)
    return carrier


def _is_control_refusal(resp: httpx.Response) -> bool:
    """Whether a 401/403 came from the control plane (the guard names one of its codes) rather than from the
    provider behind the gateway (e.g. a cloud network rule), which is an ordinary call failure."""
    return any(code in resp.text for code in KNOWN_CODES)


def _error_detail(resp: httpx.Response) -> tuple[str, str, Any, str | None]:
    """`(code, reason, decision_id, classification)` out of a refusal, whichever envelope it arrives in: the
    platform's `{"detail": {...}}`, or the gateway's `{"error": {...}}` (whose message may hold the guard's own
    detail as text)."""
    try:
        body = resp.json()
    except ValueError:
        return ("denied", resp.text[:500], None, None)
    for candidate in (body.get("detail"), (body.get("detail") or {}).get("error") if isinstance(body.get("detail"), dict)
                      else None, body.get("error")):
        if isinstance(candidate, dict) and candidate.get("code") in KNOWN_CODES:
            return (candidate["code"], str(candidate.get("message") or candidate.get("reason") or ""),
                    candidate.get("decision_id"), candidate.get("classification"))
    text = json.dumps(body)
    code = next((c for c in KNOWN_CODES if c in text), "denied")
    message = (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else None
    return (code, str(message or text)[:1000], None, None)


@dataclass
class ChatResult:
    content: str
    model: str | None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    raw: dict = field(default_factory=dict)
    tool_calls: list[dict] = field(default_factory=list)  # the model's function calls, as the API returned them
    message: dict = field(default_factory=dict)  # the assistant message, to append to a tool loop's history
    control: dict = field(default_factory=dict)  # the gateway's `x-eval-*` decision headers


class GovernedModels:
    def __init__(self, gateway_url: str, gateway_key: str, *, groups: dict[str, str], timeout_s: float = 300.0,
                 transport: httpx.BaseTransport | None = None):
        self._url = gateway_url.rstrip("/")
        self._key = gateway_key
        self.groups = dict(groups)
        self._client = httpx.Client(timeout=timeout_s, transport=transport)

    def group(self, key: str) -> str:
        if key not in self.groups:
            raise KeyError(f"no gateway model group for declared model '{key}' (known: {', '.join(self.groups)})")
        return self.groups[key]

    def headers(self, turn=None, **kw) -> dict[str, str]:
        return control_headers(turn, **kw)

    def chat(self, key: str, messages: list[dict], *, turn=None, kind: str | None = None, record: bool = True,
             data_classification: str | None = None, **params) -> ChatResult:
        """One chat completion through the gateway on declared model `key`. Raises `ControlDenied`,
        `ControlUnavailable` or `httpx.HTTPError`; a successful call is recorded on `turn` (when given)."""
        body = {"model": self.group(key), "messages": messages, **params}
        headers = {"Authorization": f"Bearer {self._key}",
                   **control_headers(turn, data_classification=data_classification), **trace_headers(turn)}
        started = _now_iso()
        t0 = time.monotonic()
        resp = self._client.post(f"{self._url}/chat/completions", json=body, headers=headers)
        if resp.status_code in (401, 403) and _is_control_refusal(resp):
            code, reason, decision_id, classification = _error_detail(resp)
            if turn is not None and record:
                turn.llm_call(model=body["model"], error=f"{code}: {reason}", kind=kind, started_at=started,
                              control={"x-eval-decision": "deny", "x-eval-decision-id": decision_id,
                                       "x-eval-data-classification": classification})
            raise ControlDenied(code, reason, decision_id, classification)
        if resp.status_code == 503 or (resp.status_code >= 500 and "control_plane_unavailable" in resp.text):
            raise ControlUnavailable(_error_detail(resp)[1])
        resp.raise_for_status()
        data = resp.json()
        message = ((data.get("choices") or [{}])[0].get("message") or {})
        usage = data.get("usage") or {}
        # the deployment that actually answered (LiteLLM's header), never the group alias - the evaluator
        # self-judging check keys off it, exactly as the hosted runtime's client does
        concrete = resp.headers.get("x-litellm-model-name") or data.get("model") or body["model"]
        control = {k.lower(): v for k, v in resp.headers.items() if k.lower().startswith("x-eval-")}
        result = ChatResult(content=message.get("content") or "", model=concrete,
                            prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                            raw=data, tool_calls=list(message.get("tool_calls") or []), message=message,
                            control=control)
        if turn is not None and record:
            turn.llm_call(model=result.model, output=result.content, prompt_tokens=result.prompt_tokens,
                          completion_tokens=result.completion_tokens, kind=kind, started_at=started,
                          thinking=message.get("reasoning_content") or message.get("reasoning") or None,
                          control=control)
        result.raw.setdefault("_latency_ms", (time.monotonic() - t0) * 1000)
        return result

    def close(self) -> None:
        self._client.close()


def _now_iso() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


# The platform decides a route by running the task catalog - a classifier call and, when a head is not confident
# enough, a model call through the gateway (a cold local model can take tens of seconds) - and a connector tool can
# be slow too, so neither shares the event client's short timeout.
CONTROL_TIMEOUT_S = 180.0


def route(client: httpx.Client, platform_url: str, token: str, text: str, *, turn=None,
          data_classification: str | None = None, timeout_s: float = CONTROL_TIMEOUT_S) -> dict:
    """The shared task catalog's route for `text` (D8). Sets `turn.data_classification` and `turn.route_id` so the
    router can pass both to the agent it hands off to. Raises `ControlDenied` on a refusal."""
    body: dict[str, Any] = {"text": text}
    if turn is not None:
        body.update(turn_id=turn.turn_id, session_id=turn.session_id)
    if data_classification:
        body["data_classification"] = data_classification
    resp = client.post(f"{platform_url.rstrip('/')}/api/control/v1/route", json=body,
                       headers={"Authorization": f"Bearer {token}", **test_grant_headers()}, timeout=timeout_s)
    if resp.status_code >= 400:
        code, reason, decision_id, classification = _error_detail(resp)
        raise ControlDenied(code, reason, decision_id, classification)
    out = resp.json()
    if turn is not None:
        turn.data_classification = out.get("data_classification")
        turn.route_id = out.get("route_id")
    return out


def tool(client: httpx.Client, platform_url: str, token: str, connector: str, name: str, arguments: dict, *,
         turn=None, record: bool = True) -> str:
    """Calls a registered connector's tool through the platform (D10). Raises `ControlDenied` on a refusal. With
    `turn` (and `record`), the call is recorded on it as an `execute_tool` span for tool `<connector>.<tool>` (type `extension`), with its
    arguments, result or refusal, and the platform's decision."""
    body: dict[str, Any] = {"arguments": arguments}
    if turn is not None:
        body["turn_id"] = turn.turn_id
    started = _now_iso()
    resp = client.post(f"{platform_url.rstrip('/')}/api/control/v1/connectors/{connector}/tools/{name}", json=body,
                       timeout=CONTROL_TIMEOUT_S,
                       headers={"Authorization": f"Bearer {token}", **test_grant_headers()})
    span_name = f"{connector}.{name}"
    if resp.status_code >= 400:
        code, reason, decision_id, _ = _error_detail(resp)
        if turn is not None and record:
            turn.tool_call(name=span_name, args=arguments, error=f"{code}: {reason}", started_at=started,
                           tool_type="extension", error_type=code or None, control={"connector": connector, "x-eval-decision": "deny",
                                    "x-eval-decision-id": decision_id})
        raise ControlDenied(code, reason, decision_id)
    out = resp.json()
    if turn is not None and record:
        turn.tool_call(name=span_name, args=arguments, result=out["result"], started_at=started,
                       tool_type="extension", control={"connector": connector, "x-eval-decision": out.get("decision") or "allow",
                                "x-eval-decision-id": out.get("decision_id"),
                                "x-eval-policy-redactions": redactions_header(out.get("redactions"))})
    return out["result"]


def handoff(client: httpx.Client, platform_url: str, token: str, destination: str, reason: str, text: str, *,
            summary: str = "", turn=None) -> dict:
    """add-human-handoff-ledger: asks the platform to decide a hand-off of the conversation to a person. Returns
    `{"handoff_id", "decision", "released", "withheld", "text", ...}` - deliver `text` (withheld types already
    redacted) yourself, then report the ticket with `handoff_reference`. Raises `ControlDenied` on a refusal. With
    `turn`, a `handoff.human` span records the decision (types and ids, never values)."""
    body: dict[str, Any] = {"destination": destination, "reason": reason, "text": text, "summary": summary}
    if turn is not None:
        body.update(turn_id=turn.turn_id, session_id=turn.session_id, trace_id=turn.trace_id)
    started = _now_iso()
    resp = client.post(f"{platform_url.rstrip('/')}/api/control/v1/handoff", json=body, timeout=CONTROL_TIMEOUT_S,
                       headers={"Authorization": f"Bearer {token}", **test_grant_headers()})
    span_args = {"destination": destination, "trigger": "sdk"}
    if resp.status_code >= 400:
        code, reason_text, decision_id, _ = _error_detail(resp)
        if turn is not None:
            turn.tool_call(name="handoff.human", args=span_args, error=f"{code}: {reason_text}", started_at=started,
                           tool_type="extension", error_type=code or None,
                           control={"x-eval-decision": "deny", "x-eval-decision-id": decision_id})
        raise ControlDenied(code, reason_text, decision_id)
    out = resp.json()
    if turn is not None:
        turn.tool_call(name="handoff.human", args=span_args,
                       result=f"{out.get('decision')}: released {', '.join(out.get('released') or []) or 'nothing'}",
                       started_at=started, tool_type="extension",
                       control={"x-eval-decision": out.get("decision"), "x-eval-decision-id": out.get("decision_id"),
                                "handoff.id": out.get("handoff_id"), "handoff.destination": destination,
                                "handoff.released_types": ",".join(out.get("released") or []) or None,
                                "handoff.withheld_types": ",".join(w["type"] for w in out.get("withheld") or [])
                                or None})
    return out


def handoff_reference(client: httpx.Client, platform_url: str, token: str, handoff_id: str, external_ref: str) -> dict:
    """Reports the ticket, case or thread reference your own delivery of a hand-off produced."""
    resp = client.post(f"{platform_url.rstrip('/')}/api/control/v1/handoffs/{handoff_id}/reference",
                       json={"external_ref": external_ref}, headers={"Authorization": f"Bearer {token}"})
    if resp.status_code >= 400:
        code, reason, decision_id, _ = _error_detail(resp)
        raise ControlDenied(code, reason, decision_id)
    return resp.json()


def handoff_status(client: httpx.Client, platform_url: str, token: str, handoff_id: str) -> dict:
    """add-human-handoff-ledger: one of your own hand-offs - `delivery`, `external_ref`, `events` and `replies`
    (`[{"turn_id", "message", "ts"}]`, the person's answers for the customer, to relay through your own channel).
    Raises `ControlDenied` (`not_found`) for a hand-off that is not yours."""
    resp = client.get(f"{platform_url.rstrip('/')}/api/control/v1/handoffs/{handoff_id}",
                      headers={"Authorization": f"Bearer {token}"}, timeout=CONTROL_TIMEOUT_S)
    if resp.status_code == 404:
        raise ControlDenied("not_found", f"hand-off {handoff_id} not found for this agent", None)
    if resp.status_code >= 400:
        code, reason, decision_id, _ = _error_detail(resp)
        raise ControlDenied(code, reason, decision_id)
    return resp.json()


def connector_tools(client: httpx.Client, platform_url: str, token: str) -> list[dict]:
    """The connector tools this agent may call, `[{"connector", "tool", "description", "input_schema"}]` (D10).
    Raises `httpx.HTTPError` when the platform does not answer."""
    resp = client.get(f"{platform_url.rstrip('/')}/api/control/v1/connectors",
                      headers={"Authorization": f"Bearer {token}", **test_grant_headers()})
    resp.raise_for_status()
    return resp.json()["tools"]
