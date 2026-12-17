"""`add-config-first-agent-harness` tasks 4.2 and 4.4: the recorder produces exactly the events and spans
`eval_agent_sdk` produces for the same simulated calls, and skill composition matches the scripts' helper."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.harness import telemetry
from app.harness.history import compose_system_prompt
from app.harness.recorder import TurnRecorder

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "agents"))

import chatbot  # noqa: E402
import reasoning_agent  # noqa: E402
from eval_agent_sdk import AgentClient  # noqa: E402
from eval_agent_sdk import tracing as sdk_tracing  # noqa: E402

VOLATILE = {"event_id", "ts", "trace_id"}
HARNESS_ATTRS = {"harness.run_id", "harness.revision", "harness.spec_hash", "harness.traffic"}


def _provider():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider, exporter


def _simulate(target) -> None:
    target.llm_call(model="ollama_chat/qwen3:8b", output="plan text", thinking="I think", prompt_tokens=12,
                    completion_tokens=30, kind="plan")
    target.llm_call(model="gpt-4o-2024-08-06", output="final", prompt_tokens=100, completion_tokens=50, kind="verify")
    target.tool_call(name="classify", args={"text": "q"}, result='{"a": 1}', model="http://classifier",
                     description="d")
    target.tool_call(name="handoff_to_reasoning_agent", args={"x": 1}, error="boom", description="h",
                     tool_type="extension", transfer_target="reasoning-hosted", error_type="handoff_failed")
    target.tool_call(name="kb.search", args={"q": "x"}, result="doc", tool_type="datastore", data_source="kb")


def _span_view(spans):
    out = []
    for s in sorted(spans, key=lambda s: (s.parent is not None, s.start_time)):
        # `gen_ai.input.messages` is the hosted runtime's only: it records the input after its `pre_model` policies,
        # which an external agent's SDK never sees (the gateway redacts after it)
        attrs = {k: v for k, v in s.attributes.items() if k not in HARNESS_ATTRS and k != "gen_ai.input.messages"}
        out.append((s.name, s.kind.name, attrs, s.status.status_code.name, s.parent is not None))
    return out


def test_events_and_spans_match_the_sdk():
    received: list[dict] = []
    sdk_provider, sdk_exporter = _provider()
    client = AgentClient(
        "http://platform.local", "tok", transport=httpx.MockTransport(
            lambda r: (received.extend(json.loads(r.content)), httpx.Response(202, json={}))[1]
        ),
        tracer_provider=sdk_provider, agent_name="bot", workflow_name="wf", flush_interval_s=0.01,
    )
    with client.turn("sess", input="q", reference="ref", turn_id="t1", system_prompt="SYS") as t:
        _simulate(t)
        t.finish("final")
    client.close()

    hz_provider, hz_exporter = _provider()
    emitted: list[dict] = []
    rec = TurnRecorder(session_id="sess", turn_id="t1", input_text="q", reference="ref", system_prompt="SYS",
                       agent_name="bot", workflow_name="wf", emit=emitted.append, tracer_provider=hz_provider,
                       harness_attributes={"harness.run_id": "r", "harness.revision": 1})
    _simulate(rec)
    rec.finish(output="final", error=None)

    def strip(e):
        return {k: v for k, v in e.items() if k not in VOLATILE}

    assert [strip(e) for e in emitted] == [strip(e) for e in received]
    assert emitted[1]["cost"] == pytest.approx(0.0025 * 0.1 + 0.01 * 0.05)
    assert emitted[1]["thinking"] == "I think" and emitted[1]["models"] == ["ollama_chat/qwen3:8b", "gpt-4o-2024-08-06"]
    assert _span_view(hz_exporter.get_finished_spans()) == _span_view(sdk_exporter.get_finished_spans())
    root = [s for s in hz_exporter.get_finished_spans() if s.parent is None][0]
    assert root.attributes["harness.run_id"] == "r"  # additive only
    # GenAI semconv shape: "{operation} {subject}" names; the caller in gen_ai.agent.*, a hand-off target in transfer.*
    names = [s.name for s in sorted(hz_exporter.get_finished_spans(), key=lambda s: s.start_time)]
    assert names == ["invoke_workflow bot", "chat ollama_chat/qwen3:8b", "chat gpt-4o-2024-08-06",
                     "execute_tool classify", "execute_tool handoff_to_reasoning_agent", "execute_tool kb.search"]
    assert root.attributes["gen_ai.operation.name"] == "invoke_workflow"
    assert root.attributes["gen_ai.agent.invocation.root"] is True
    assert root.attributes["gen_ai.conversation.id"] == "sess"
    handoff = next(s for s in hz_exporter.get_finished_spans() if s.name.endswith("handoff_to_reasoning_agent"))
    assert handoff.kind.name == "INTERNAL"
    assert {k: handoff.attributes[k] for k in ("gen_ai.agent.name", "gen_ai.tool.type", "gen_ai.transfer.target.name",
                                               "gen_ai.transfer.mode", "error.type")} == {
        "gen_ai.agent.name": "bot", "gen_ai.tool.type": "extension", "gen_ai.transfer.target.name": "reasoning-hosted",
        "gen_ai.transfer.mode": "return_to_caller", "error.type": "handoff_failed"}
    assert emitted[1]["trace_id"] == format(root.context.trace_id, "032x")


def test_telemetry_off_still_records_events():
    emitted: list[dict] = []
    rec = TurnRecorder(session_id="s", turn_id="t", input_text="q", reference=None, system_prompt=None,
                       agent_name="bot", emit=emitted.append, tracer_provider=None)
    rec.llm_call(model="m", output="o", prompt_tokens=1, completion_tokens=1)
    end = rec.finish(output="o", error=None)
    assert end["trace_id"] is None and end["models"] == ["m"] and len(emitted) == 2


def test_attribute_constants_equal_the_sdks():
    for name in telemetry.SDK_CONSTANT_NAMES:
        assert getattr(telemetry, name) == getattr(sdk_tracing, name), name


@pytest.mark.parametrize("model", ["gpt-4o", "gpt-4o-mini-2024-07-18", "o3-mini", "claude-3-5-haiku", "claude-sonnet-5", "qwen3:8b"])
def test_cost_matches_the_sdks(model):
    from app.core.cost import compute_cost

    assert compute_cost(model, 1234, 567) == sdk_tracing.compute_cost(model, 1234, 567)


# ------------------------------------------------------------------ 4.4 skill composition
@pytest.mark.parametrize(
    "base,skills",
    [("Be helpful.", []), ("Be helpful.", ["S1", "S2"]), (None, ["S1"]), (None, []), ("", ["S1", ""])],
)
def test_composition_matches_the_scripts_helper(base, skills):
    assert compose_system_prompt(base, skills) == reasoning_agent.compose_system_prompt(base, skills)
    # chatbot.py returns "" (not None) for "nothing", and always has a base prompt in practice
    assert (compose_system_prompt(base, skills) or "") == chatbot.compose_system_prompt(base or "", skills)


@pytest.mark.parametrize("model, provider", [
    ("ollama_chat/qwen3:8b", "ollama"), ("azure/gpt-4o-mini", "azure.ai.openai"), ("openai/o3-mini", "openai"),
    ("anthropic/claude-sonnet", "anthropic"),
    ("gpt-4o-2024-08-06", None),  # no LiteLLM prefix: not guessed
    ("agent__default", None),  # a group name a call fell back to
    ("custom/thing", None), (None, None),
])
def test_the_provider_name_comes_from_the_gateways_model_prefix(model, provider):
    assert telemetry.provider_name(model) == provider == sdk_tracing.provider_name(model)


def test_every_prefix_the_gateway_writes_maps_to_a_provider_name():
    from app.core.gateway_sync import _LITELLM_PROVIDER_PREFIX

    assert all(telemetry.provider_name(f"{prefix}/m") for prefix in _LITELLM_PROVIDER_PREFIX.values())


def test_a_chat_span_names_its_provider_only_when_known():
    provider, exporter = _provider()
    rec = TurnRecorder(session_id="s", turn_id="t", input_text="q", reference=None, system_prompt=None,
                       agent_name="bot", tracer_provider=provider)
    _simulate(rec)
    rec.finish(output="o", error=None)
    chats = {s.attributes["gen_ai.request.model"]: s.attributes for s in exporter.get_finished_spans()
             if s.attributes.get("gen_ai.operation.name") == "chat"}
    assert chats["ollama_chat/qwen3:8b"]["gen_ai.provider.name"] == "ollama"
    assert "gen_ai.provider.name" not in chats["gpt-4o-2024-08-06"]


def test_a_model_call_span_records_the_messages_as_sent():
    """The input as it reached the model - after `pre_model` - on the ledger span and as `gen_ai.input.messages`, so
    a redaction can be confirmed from the trace; the reply as `gen_ai.output.messages`."""
    import json

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    rec = TurnRecorder(session_id="s", turn_id="t", input_text="hi", reference=None, system_prompt=None, agent_name="a",
                       tracer_provider=provider)
    sent = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "mail [REDACTED_EMAIL]"}]
    rec.llm_call(model="qwen3:8b", output="ok", input_messages=sent)
    rec.finish(output="ok", error=None)
    assert rec.spans[-1]["input_messages"] == sent
    chat = next(s for s in exporter.get_finished_spans() if s.attributes.get("gen_ai.operation.name") == "chat")
    assert json.loads(chat.attributes[telemetry.GEN_AI_INPUT_MESSAGES]) == [
        {"role": "system", "parts": [{"type": "text", "content": "be brief"}]},
        {"role": "user", "parts": [{"type": "text", "content": "mail [REDACTED_EMAIL]"}]}]
    assert json.loads(chat.attributes[telemetry.GEN_AI_OUTPUT_MESSAGES]) == [
        {"role": "assistant", "parts": [{"type": "text", "content": "ok"}]}]
