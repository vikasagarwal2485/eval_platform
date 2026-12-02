"""Records a hosted turn exactly as `eval_agent_sdk.Turn` records an external one (spec `agent-harness-runtime`,
"Hosted turns are recorded through the same contract as external turns"; design.md D2/D3).

`TurnRecorder` is a line-for-line counterpart of the SDK's `Turn`: the same `turn.start` / `turn.end` event dicts
(validated against the platform's own `TurnStartEvent` / `TurnEndEvent`), the same accumulation of models, token
totals, cost and thinking text, and - when tracing is configured - the same span tree: an `agent.turn` root with one
`gen_ai.chat` child per model call and one span per tool call, carrying the SDK's exact attribute names. The only
additions are the `harness.*` root attributes.

Events go to `emit` (the runtime applies live events through the shared ingest function; test and gate traffic
never reaches ingest). Every call is also kept as a plain dict in `spans`, which the run ledger stores for test and
gate runs and the parity tests compare.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import SpanKind, Status, StatusCode, set_span_in_context

from app.core.cost import compute_cost
from app.harness import telemetry as T
from app.traces.schemas import TurnEndEvent, TurnStartEvent


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _iso_to_ns(iso: str) -> int:
    try:
        return int(datetime.fromisoformat(iso).timestamp() * 1e9)
    except ValueError:
        return time.time_ns()


def _status_for(error: str | None) -> Status:
    return Status(StatusCode.ERROR, error) if error else Status(StatusCode.OK)


def approx_reasoning_tokens(thinking: str | None, output: str, completion_tokens: int | None) -> int | None:
    """The SDK's apportionment of `completion_tokens` to reasoning by character share (never provider-reported)."""
    if thinking and completion_tokens is not None:
        total_chars = len(thinking) + len(output)
        if total_chars > 0:
            return round(completion_tokens * len(thinking) / total_chars)
    return None


class TurnRecorder:
    def __init__(
        self,
        *,
        session_id: str,
        turn_id: str,
        input_text: str,
        reference: str | None,
        system_prompt: str | None,
        agent_name: str | None,
        workflow_name: str | None = None,
        emit: Callable[[dict], None] | None = None,
        tracer_provider: TracerProvider | None = None,
        harness_attributes: dict | None = None,
    ):
        self.session_id = session_id
        self.turn_id = turn_id
        self._emit = emit or (lambda _event: None)
        self._models: list[str] = []
        self._llm_calls = 0  # add-shared-control-plane D7: the SDK's `turn.end` count, kept identical
        self._prompt_tokens: int | None = None
        self._completion_tokens: int | None = None
        self._cost: float | None = None
        self._thinking_parts: list[str] = []
        self.spans: list[dict] = []
        self.events: list[dict] = []
        self.trace_id: str | None = None
        self._provider = tracer_provider
        self._root_span = None
        self._root_ctx = None

        if tracer_provider is not None:
            try:
                tracer = tracer_provider.get_tracer("eval_platform.harness")
                self._root_span = tracer.start_span("agent.turn", start_time=time.time_ns(), kind=SpanKind.INTERNAL)
                self._root_span.set_attribute("session.id", session_id)
                self._root_span.set_attribute("turn.id", turn_id)
                if agent_name is not None:
                    self._root_span.set_attribute(T.GEN_AI_AGENT_NAME, agent_name)
                if workflow_name is not None:
                    self._root_span.set_attribute(T.GEN_AI_OPERATION_NAME, "invoke_workflow")
                    self._root_span.set_attribute(T.GEN_AI_WORKFLOW_NAME, workflow_name)
                for key, value in (harness_attributes or {}).items():
                    if value is not None:
                        self._root_span.set_attribute(key, value)
                self._root_ctx = set_span_in_context(self._root_span)
                ctx = self._root_span.get_span_context()
                self.trace_id = format(ctx.trace_id, "032x") if ctx.trace_id else None
            except Exception:  # noqa: BLE001 - telemetry being broken never blocks a turn
                self._root_span = self._root_ctx = None
                self.trace_id = None

        start = {
            "v": 1,
            "event_id": uuid.uuid4().hex,
            "ts": _now_iso(),
            "session_id": session_id,
            "turn_id": turn_id,
            "type": "turn.start",
            "input": input_text,
            "reference": reference,
            "system_prompt": system_prompt,
        }
        TurnStartEvent.model_validate(start)  # the exact contract an SDK-instrumented agent sends
        self._send(start)

    def _send(self, event: dict) -> None:
        self.events.append(event)
        self._emit(event)

    # ---------------------------------------------------------------- calls
    def llm_call(
        self,
        *,
        model: str,
        output: str = "",
        thinking: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        started_at: str | None = None,
        ended_at: str | None = None,
        error: str | None = None,
        kind: str | None = None,
        attributes: dict | None = None,
    ) -> None:
        """`attributes` (add-tiered-model-routing, design.md D6): additive `harness.*` attributes, set on the OTel span
        and kept on the ledger span under `harness` - only when given, so untiered spans are unchanged."""
        now = _now_iso()
        started_at, ended_at = started_at or now, ended_at or now
        cost = compute_cost(model, prompt_tokens, completion_tokens)
        attributes = {k: v for k, v in (attributes or {}).items() if v is not None}
        reasoning_tokens = approx_reasoning_tokens(thinking, output, completion_tokens)

        if model and model not in self._models:
            self._models.append(model)
        if error is None:
            self._llm_calls += 1
        if prompt_tokens is not None:
            self._prompt_tokens = (self._prompt_tokens or 0) + prompt_tokens
        if completion_tokens is not None:
            self._completion_tokens = (self._completion_tokens or 0) + completion_tokens
        if cost is not None:
            self._cost = (self._cost or 0.0) + cost
        if thinking:
            self._thinking_parts.append(thinking)

        self.spans.append(
            {
                "name": "gen_ai.chat",
                "type": "llm",
                "kind": kind,
                "model": model,
                "output": output,
                "thinking": thinking,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cost": cost,
                "error": error,
                "started_at": started_at,
                "ended_at": ended_at,
                **({"harness": attributes} if attributes else {}),
            }
        )
        if self._root_span is not None:
            try:
                tracer = self._provider.get_tracer("eval_platform.harness")
                span = tracer.start_span(
                    "gen_ai.chat", context=self._root_ctx, start_time=_iso_to_ns(started_at), kind=SpanKind.CLIENT
                )
                for key, value in attributes.items():
                    span.set_attribute(key, value)
                span.set_attribute(T.GEN_AI_OPERATION_NAME, "chat")
                span.set_attribute(T.GEN_AI_REQUEST_MODEL, model)
                if prompt_tokens is not None:
                    span.set_attribute(T.GEN_AI_USAGE_INPUT_TOKENS, prompt_tokens)
                if completion_tokens is not None:
                    span.set_attribute(T.GEN_AI_USAGE_OUTPUT_TOKENS, completion_tokens)
                if reasoning_tokens is not None:
                    span.set_attribute(T.GEN_AI_USAGE_REASONING_OUTPUT_TOKENS, reasoning_tokens)
                    span.set_attribute(T.EVAL_REASONING_TOKENS_APPROX, True)
                if cost is not None:
                    span.set_attribute(T.EVAL_COST, cost)
                if kind is not None:
                    span.set_attribute(T.EVAL_KIND, kind)
                span.set_status(_status_for(error))
                span.end(end_time=_iso_to_ns(ended_at))
            except Exception:  # noqa: BLE001
                pass

    def tool_call(
        self,
        *,
        name: str,
        args: dict | None = None,
        result: str | None = None,
        started_at: str | None = None,
        ended_at: str | None = None,
        error: str | None = None,
        model: str | None = None,
        description: str | None = None,
        tool_type: str = "function",
        attributes: dict | None = None,
    ) -> None:
        """`attributes`: additive `harness.*` attributes (add-harness-task-catalog: the routing decision), kept on the
        ledger span under `harness` and set on the OTel span - only when given, so other spans are unchanged."""
        now = _now_iso()
        started_at, ended_at = started_at or now, ended_at or now
        attributes = {k: v for k, v in (attributes or {}).items() if v is not None}
        self.spans.append(
            {
                "name": name,
                "type": "tool",
                "tool": name,
                "args": args or {},
                "result": result,
                "error": error,
                "model": model,
                "started_at": started_at,
                "ended_at": ended_at,
                **({"harness": attributes} if attributes else {}),
            }
        )
        if self._root_span is None:
            return
        try:
            tracer = self._provider.get_tracer("eval_platform.harness")
            span = tracer.start_span(name, context=self._root_ctx, start_time=_iso_to_ns(started_at), kind=SpanKind.CLIENT)
            span.set_attribute(T.GEN_AI_OPERATION_NAME, "execute_tool")
            span.set_attribute(T.GEN_AI_TOOL_NAME, name)
            span.set_attribute(T.GEN_AI_TOOL_TYPE, tool_type)
            if description is not None:
                span.set_attribute(T.GEN_AI_TOOL_DESCRIPTION, description)
            if args:
                span.set_attribute(T.GEN_AI_TOOL_CALL_ARGUMENTS, json.dumps(args, default=str))
            if result is not None:
                span.set_attribute(T.GEN_AI_TOOL_CALL_RESULT, result)
            if error:
                span.set_attribute(T.EVAL_ERROR, error)
            if model is not None:
                span.set_attribute(T.GEN_AI_REQUEST_MODEL, model)
            for key, value in attributes.items():
                span.set_attribute(key, value)
            span.set_status(_status_for(error))
            span.end(end_time=_iso_to_ns(ended_at))
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- end
    @property
    def thinking(self) -> str | None:
        return "\n\n".join(self._thinking_parts) if self._thinking_parts else None

    @property
    def models(self) -> list[str]:
        return list(self._models)

    def finish(self, *, output: str, error: str | None) -> dict:
        status = "error" if error else "ok"
        if self._root_span is not None:
            try:
                self._root_span.set_status(_status_for(error))
                self._root_span.end(end_time=time.time_ns())
            except Exception:  # noqa: BLE001
                pass
        end = {
            "v": 1,
            "event_id": uuid.uuid4().hex,
            "ts": _now_iso(),
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "type": "turn.end",
            "status": status,
            "output": output,
            "error": error,
            "models": self._models,
            "llm_calls": self._llm_calls,
            "prompt_tokens": self._prompt_tokens,
            "completion_tokens": self._completion_tokens,
            "cost": self._cost,
            "thinking": self.thinking,
            "trace_id": self.trace_id,
        }
        TurnEndEvent.model_validate(end)
        self._send(end)
        return end
