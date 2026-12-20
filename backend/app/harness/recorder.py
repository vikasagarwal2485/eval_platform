"""Records a hosted turn exactly as `eval_agent_sdk.Turn` records an external one (spec `agent-harness-runtime`,
"Hosted turns are recorded through the same contract as external turns"; design.md D2/D3).

`TurnRecorder` is a line-for-line counterpart of the SDK's `Turn`: the same `turn.start` / `turn.end` event dicts
(validated against the platform's own `TurnStartEvent` / `TurnEndEvent`), the same accumulation of models, token
totals, cost and thinking text, and - when tracing is configured - the same GenAI-semconv span tree: an
`invoke_agent <agent>` (or `invoke_workflow <agent>`) root with one `chat <model>` child per model call and one
`execute_tool <tool>` child per tool call, carrying the SDK's exact attribute names. The additions are the `harness.*`
attributes, and nesting: a hand-off target's turn is recorded inside the hand-off's tool span (`parent_context`), so a
router's trace shows the target agent's own calls.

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
        agent_id: str | None = None,
        agent_description: str | None = None,
        parent_context=None,
    ):
        """`parent_context`: the OTel context of the span this turn runs inside (a router's hand-off span); `None`
        for a top-level turn, which is then marked `gen_ai.agent.invocation.root`."""
        self.session_id = session_id
        self.agent_name = agent_name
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
                self._root_span = tracer.start_span(
                    T.root_span_name(agent_name, workflow_name), context=parent_context, start_time=time.time_ns(),
                    kind=SpanKind.INTERNAL,
                )
                root = self._root_span
                root.set_attribute(T.GEN_AI_OPERATION_NAME, T.root_operation(workflow_name))
                if parent_context is None:
                    root.set_attribute(T.GEN_AI_AGENT_INVOCATION_ROOT, True)
                root.set_attribute(T.GEN_AI_CONVERSATION_ID, session_id)
                root.set_attribute("session.id", session_id)
                root.set_attribute("turn.id", turn_id)
                if agent_name is not None:
                    root.set_attribute(T.GEN_AI_AGENT_NAME, agent_name)
                if agent_id is not None:
                    root.set_attribute(T.GEN_AI_AGENT_ID, agent_id)
                if agent_description:
                    root.set_attribute(T.GEN_AI_AGENT_DESCRIPTION, agent_description)
                if workflow_name is not None:
                    root.set_attribute(T.GEN_AI_WORKFLOW_NAME, workflow_name)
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
        input_messages: list[dict] | None = None,
    ) -> None:
        """`attributes` (add-tiered-model-routing, design.md D6): additive `harness.*` attributes, set on the OTel span
        and kept on the ledger span under `harness` - only when given, so untiered spans are unchanged.
        `input_messages`: the messages as sent to the model (after the `pre_model` policies), kept on the ledger span
        and set as `gen_ai.input.messages` - only when given."""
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
                **({"input_messages": input_messages} if input_messages is not None else {}),
            }
        )
        if self._root_span is not None:
            try:
                tracer = self._provider.get_tracer("eval_platform.harness")
                span = tracer.start_span(
                    T.chat_span_name(model), context=self._root_ctx, start_time=_iso_to_ns(started_at),
                    kind=SpanKind.CLIENT,
                )
                for key, value in attributes.items():
                    span.set_attribute(key, value)
                span.set_attribute(T.GEN_AI_OPERATION_NAME, "chat")
                span.set_attribute(T.GEN_AI_REQUEST_MODEL, model)
                if (provider := T.provider_name(model)) is not None:
                    span.set_attribute(T.GEN_AI_PROVIDER_NAME, provider)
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
                if input_messages is not None:
                    span.set_attribute(T.GEN_AI_INPUT_MESSAGES, T.semconv_messages(input_messages))
                if output:
                    span.set_attribute(T.GEN_AI_OUTPUT_MESSAGES,
                                       T.semconv_messages([{"role": "assistant", "content": output}]))
                if error:
                    span.set_attribute(T.ERROR_TYPE, "_OTHER")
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
        tool_type: str = T.TOOL_TYPE_FUNCTION,
        attributes: dict | None = None,
        transfer_target: str | None = None,
        transfer_mode: str = "return_to_caller",
        data_source: str | None = None,
        connector: str | None = None,
        error_type: str | None = None,
        span_attributes: dict | None = None,
    ) -> None:
        """One finished tool call (the SDK's `Turn.tool_call`). `attributes`: additive `harness.*` attributes (the
        routing decision), kept on the ledger span under `harness` and set on the OTel span - only when given."""
        self.start_tool(name=name, args=args, started_at=started_at, model=model, description=description,
                        tool_type=tool_type, attributes=attributes, transfer_target=transfer_target,
                        transfer_mode=transfer_mode, data_source=data_source, connector=connector,
                        span_attributes=span_attributes).end(result=result, error=error, error_type=error_type, ended_at=ended_at)

    def start_tool(
        self,
        *,
        name: str,
        args: dict | None = None,
        started_at: str | None = None,
        model: str | None = None,
        description: str | None = None,
        tool_type: str = T.TOOL_TYPE_FUNCTION,
        attributes: dict | None = None,
        transfer_target: str | None = None,
        transfer_mode: str = "return_to_caller",
        data_source: str | None = None,
        connector: str | None = None,
        span_attributes: dict | None = None,
    ) -> ToolSpan:
        """Opens a tool span now and returns it; `ToolSpan.end` records it. Work done in between under
        `ToolSpan.context` (a hand-off target's turn) is nested inside it, and the span covers its real duration.

        GenAI `execute_tool` convention: named `execute_tool <name>`, kind INTERNAL; `gen_ai.agent.name` is the agent
        that called the tool (this turn's agent), a hand-off's target goes in `gen_ai.transfer.target.name`, a
        connector in `control.connector`, a retrieval source in `gen_ai.data_source.id`. `span_attributes`: other
        OTel attributes (e.g. `server.address`), set on the span only - not kept on the ledger like `attributes`."""
        span = None
        if self._root_span is not None:
            try:
                tracer = self._provider.get_tracer("eval_platform.harness")
                span = tracer.start_span(T.tool_span_name(name), context=self._root_ctx,
                                         start_time=_iso_to_ns(started_at) if started_at else time.time_ns(),
                                         kind=SpanKind.INTERNAL)
                span.set_attribute(T.GEN_AI_OPERATION_NAME, "execute_tool")
                span.set_attribute(T.GEN_AI_TOOL_NAME, name)
                span.set_attribute(T.GEN_AI_TOOL_TYPE, tool_type)
                if self.agent_name is not None:
                    span.set_attribute(T.GEN_AI_AGENT_NAME, self.agent_name)
                if transfer_target is not None:
                    span.set_attribute(T.GEN_AI_TRANSFER_TARGET_NAME, transfer_target)
                    span.set_attribute(T.GEN_AI_TRANSFER_MODE, transfer_mode)
                if data_source is not None:
                    span.set_attribute(T.GEN_AI_DATA_SOURCE_ID, data_source)
                if description is not None:
                    span.set_attribute(T.GEN_AI_TOOL_DESCRIPTION, description)
                if model is not None:
                    span.set_attribute(T.GEN_AI_REQUEST_MODEL, model)
                if connector is not None:
                    span.set_attribute(T.CONTROL_CONNECTOR, connector)
                for key, value in (span_attributes or {}).items():
                    if value is not None:
                        span.set_attribute(key, value)
            except Exception:  # noqa: BLE001 - telemetry being broken never blocks a turn
                span = None
        return ToolSpan(self, span, name=name, args=args, started_at=started_at or _now_iso(), model=model,
                        attributes=attributes)

    # ---------------------------------------------------------------- end
    @property
    def thinking(self) -> str | None:
        return "\n\n".join(self._thinking_parts) if self._thinking_parts else None

    @property
    def models(self) -> list[str]:
        return list(self._models)

    def add_models(self, models: list[str]) -> None:
        """Models that produced part of this turn's answer without being called by it - a hand-off target's - so the
        turn's `models` names every model that wrote its answer and live evaluation never lets one judge it. Its own
        `llm_calls`, tokens and cost are unchanged: those calls are recorded on the target's turn."""
        for model in models:
            if model and model not in self._models:
                self._models.append(model)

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


class ToolSpan:
    """A tool span opened by `TurnRecorder.start_tool`; `end` records it on the ledger and finishes the OTel span."""

    def __init__(self, recorder: TurnRecorder, span, *, name: str, args: dict | None, started_at: str,
                 model: str | None, attributes: dict | None):
        self._recorder, self._span = recorder, span
        self._name, self._args, self._started_at, self._model = name, args, started_at, model
        self._attributes = {k: v for k, v in (attributes or {}).items() if v is not None}
        self.context = set_span_in_context(span) if span is not None else None

    def set_attributes(self, attributes: dict) -> None:
        """Adds `harness.*`-style attributes known only once the work is done (set on `end`)."""
        self._attributes.update({k: v for k, v in attributes.items() if v is not None})

    def end(self, *, result: str | None = None, error: str | None = None, error_type: str | None = None,
            args: dict | None = None, ended_at: str | None = None) -> None:
        ended_at = ended_at or _now_iso()
        args = self._args if args is None else args
        self._recorder.spans.append(
            {
                "name": self._name,
                "type": "tool",
                "tool": self._name,
                "args": args or {},
                "result": result,
                "error": error,
                "model": self._model,
                "started_at": self._started_at,
                "ended_at": ended_at,
                **({"harness": self._attributes} if self._attributes else {}),
            }
        )
        span = self._span
        if span is None:
            return
        try:
            if args:
                span.set_attribute(T.GEN_AI_TOOL_CALL_ARGUMENTS, json.dumps(args, default=str))
            if result is not None:
                span.set_attribute(T.GEN_AI_TOOL_CALL_RESULT, result)
            if error:
                span.set_attribute(T.EVAL_ERROR, error)
                span.set_attribute(T.ERROR_TYPE, error_type or "_OTHER")
            for key, value in self._attributes.items():
                span.set_attribute(key, value)
            span.set_status(_status_for(error))
            span.end(end_time=_iso_to_ns(ended_at))
        except Exception:  # noqa: BLE001
            pass
