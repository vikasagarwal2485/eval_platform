"""`add-harness-task-catalog` groups 4-6: catalog prompts, signal production from either kind of classifier, resolution,
the hand-off, recording and the shadow classifier (spec `agent-harness-catalog-routing`; design.md D5-D9)."""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from app import repo
from app.harness.catalog import prompts, signal
from app.harness.catalog.model import TaskCatalog
from app.harness.catalog.resolve import resolve
from app.models import HarnessRun
from tests.harness import specs
from tests.harness.catalog_fixtures import catalog, shipped
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, make_hosted, runtime, tool_call

CAT = TaskCatalog.model_validate(shipped())
SPORTS = {"spam": {"label": "ham", "confidence": 0.97}, "label": {"label": "sports", "confidence": 0.9}}


@pytest.fixture
def world(session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    session.flush()
    return {
        "chat": make_hosted(session, specs.chatbot("chat-target")),
        "reasoning": make_hosted(session, specs.pipeline("reasoning-target")),
        "router": make_hosted(session, specs.catalog_router()),
    }


def _run(session_factory, run_id) -> HarnessRun:
    with session_factory() as s:
        return s.get(HarnessRun, run_id)


def _rt(session_factory, gw, classification=SPORTS):
    transport = classification if isinstance(classification, httpx.MockTransport) else classifier_transport(classification)
    return runtime(session_factory, gw, classifier_transport=transport)


def _gateway(route_args: dict | None = None, classify_args: dict | None = None, answer: str = "answer"):
    def reply(body):
        group = body["model"]
        tool = ((body.get("tool_choice") or {}).get("function") or {}).get("name")
        if tool == prompts.ROUTE_TOOL:
            return Reply("", model="ollama_chat/qwen3:8b", tool_calls=[tool_call(prompts.ROUTE_TOOL, route_args or {})])
        if tool == prompts.CLASSIFY_TOOL:
            return Reply("", model="azure/gpt-4o-mini", tool_calls=[tool_call(prompts.CLASSIFY_TOOL, classify_args or {})])
        return Reply(f"{answer} from {group}", model="ollama_chat/x")
    return FakeGateway(reply)


# ------------------------------------------------------------------ 4.1 prompts
def test_prompts_and_schemas_are_deterministic_and_use_the_catalogs_ids():
    again = TaskCatalog.model_validate(shipped())
    assert prompts.prompt_hash(CAT) == prompts.prompt_hash(again)
    assert prompts.classifier_instructions(CAT) == prompts.classifier_instructions(again)
    params = prompts.classify_tool(CAT)["function"]["parameters"]
    assert params["properties"]["intent"]["enum"] == list(CAT.intents)
    assert params["properties"]["domain"]["enum"] == sorted(CAT.all_domains()) + ["none"]
    assert set(params["properties"]["guards"]["properties"]) == {"spam"}
    route = prompts.route_tool(CAT, ["intent", "difficulty"])["function"]["parameters"]
    # design.md D15: a confidence is asked for, and required for difficulty since the catalog sets a minimum
    assert set(route["properties"]) == {"intent", "difficulty", "confidence"}
    assert route["required"] == ["intent", "difficulty", "confidence"]
    assert route["properties"]["confidence"]["required"] == ["difficulty"]
    text = prompts.classifier_instructions(CAT)
    assert "- qa: A factual question answered from general knowledge - not about the user's own account or the " \
           'product. Examples: "What is the capital of Finland?"' in text
    assert "Domains: world, sports, business, sci-tech." in text and "Domains: product." in text
    assert "Bands: simple [0-0.35), moderate [0.35-0.75), complex [0.75-1)." in text


def test_a_catalog_edit_changes_the_prompt_hash():
    doc = catalog()
    doc["intents"]["reasoning"]["domains"].append("statistics")
    assert prompts.prompt_hash(TaskCatalog.model_validate(doc)) != prompts.prompt_hash(CAT)


# ------------------------------------------------------------------ 4.2 custom-kind classifier
async def test_the_local_classifier_with_routing_call_completion(world, session_factory):
    gw = _gateway(route_args={"intent": "qa", "difficulty": 0.2, "confidence": {"difficulty": 0.8}})
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Who won the 2022 World Cup?")
    assert result.status == "ok", result.error
    route_req = gw.requests[0]
    assert route_req["model"] == "catalog-router__routing"
    # the domain is asked for too while the intent is unknown; the classifier's `sports` fits `qa`, so it is kept
    assert set(route_req["tools"][0]["function"]["parameters"]["properties"]) == {
        "intent", "domain", "difficulty", "confidence"}
    assert "Already classified" in route_req["messages"][1]["content"] and '"domain": "sports"' in route_req["messages"][1]["content"]
    sig = _run(session_factory, result.run_id).routing_signal["signal"]
    local = "@classifier_model/classifier_model"
    assert sig["guards"]["spam"] == {"triggered": False, "confidence": 0.97, "producer": {
        "method": "classifier_head", "step": "classify", "model": local, "head": "spam", "label": "ham"}}
    assert sig["intent"] == {"value": "qa", "confidence": None, "producer": {
        "method": "llm_estimate", "step": "complete", "model": "qwen3:8b", "tool": "route_request"}}
    assert sig["domain"] == {"value": "sports", "confidence": 0.9, "producer": {
        "method": "classifier_head", "step": "classify", "model": local, "head": "label", "label": "sports"}}
    assert sig["difficulty"] == {"value": 0.2, "confidence": 0.8, "band": "simple", "producer": {
        "method": "llm_estimate", "step": "complete", "model": "qwen3:8b", "tool": "route_request"}}
    # the heuristic was a candidate too, but ranks below the accepted LLM estimate
    assert any(d["dimension"] == "difficulty" and d["reason"] == "lower_in_order" for d in sig["discarded"])
    assert gw.requests[-1]["model"] == "chat-target__default"  # qa -> kind_map -> chatbot


async def test_a_low_confidence_result_is_completed_instead(world, session_factory):
    gw = _gateway(route_args={"intent": "qa", "domain": "business", "difficulty": 0.3, "confidence": {"difficulty": 0.9}})
    low = {"spam": {"label": "ham", "confidence": 0.9}, "label": {"label": "business", "confidence": 0.4}}
    result = await _rt(session_factory, gw, low).invoke(world["router"].id, "What do index funds track?")
    assert "domain" in gw.requests[0]["tools"][0]["function"]["parameters"]["properties"]
    sig = _run(session_factory, result.run_id).routing_signal["signal"]
    assert sig["domain"]["producer"]["method"] == "llm_estimate"
    assert any((d["dimension"], d["value"], d["reason"], d["confidence"], d["producer"]["method"]) == (
        "domain", "business", "below_min_confidence", 0.4, "classifier_head") for d in sig["discarded"])


async def test_a_classifier_domain_that_does_not_fit_the_intent_is_discarded(world, session_factory):
    gw = _gateway(route_args={"intent": "reasoning", "difficulty": 0.8})
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Prove the Monty Hall answer")
    sig = _run(session_factory, result.run_id).routing_signal["signal"]
    assert sig["domain"] is None
    assert any(d["reason"] == "not_a_domain_of_intent" and d["value"] == "sports" for d in sig["discarded"])
    assert gw.requests[-1]["model"].startswith("reasoning-target__")


def test_unmapped_heads_and_guard_floors():
    sig = signal.from_custom(CAT, {"spam": {"label": "spam", "confidence": 0.6}, "toxicity": {"label": "high"}})
    assert sig["guards"]["spam"]["triggered"] is False  # below the guard's 0.8 floor
    assert sig["unmapped"] == [{"head": "toxicity", "label": "high"}]
    assert signal.from_custom(CAT, {"spam": {"label": "spam", "confidence": 0.95}})["guards"]["spam"]["triggered"]


# ------------------------------------------------------------------ the classify span's verdict
def _heads(**heads):
    return {"spam": {"label": "ham", "confidence": 0.97},
            **{h: {"label": label, "confidence": c} for h, (label, c) in heads.items()}}


@pytest.mark.parametrize("heads,expected", [
    # every head over its threshold: nothing is left to the routing call
    ({"intent": ("qa", 0.99), "label": ("world", 0.99), "difficulty": ("simple", 0.94)}, []),
    # a chat intent declares no domains, so an unmapped `none` label leaves nothing; only difficulty is under 0.7
    ({"intent": ("chat", 0.95), "label": ("none", 0.99), "difficulty": ("simple", 0.63)},
     ["difficulty:below_min_confidence"]),
    # intent under its threshold, so the domain is asked too - and the label head said `spam`, which is not mapped
    ({"intent": ("reasoning", 0.70), "label": ("spam", 0.55), "difficulty": ("simple", 0.68)},
     ["intent:below_min_confidence", "domain:unmapped", "difficulty:below_min_confidence"]),
    # a domain the classifier did give is asked again while the intent is unknown
    ({"label": ("sports", 0.9)}, ["intent:no_signal", "domain:intent_unresolved", "difficulty:no_signal"]),
    ({}, ["intent:no_signal", "domain:no_signal", "difficulty:no_signal"]),
])
def test_unresolved_explains_every_field_the_routing_call_is_asked_for(heads, expected):
    sig = signal.from_custom(CAT, _heads(**heads))
    assert signal.unresolved(CAT, sig) == expected
    assert [u.split(":")[0] for u in expected] == signal.missing(CAT, sig)


def _classify_span(run) -> dict:
    return next(sp for sp in run.spans if (sp.get("harness") or {}).get("harness.classify.outcome"))["harness"]


async def test_the_classify_span_says_what_it_left_to_the_routing_call(world, session_factory):
    gw = _gateway(route_args={"intent": "qa", "difficulty": 0.2, "confidence": {"difficulty": 0.8}})
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Who won the 2022 World Cup?")
    span = _classify_span(_run(session_factory, result.run_id))
    assert span == {"harness.classify.outcome": "needs_routing",
                    "harness.classify.unresolved": ["intent:no_signal", "domain:intent_unresolved",
                                                    "difficulty:no_signal"]}


async def test_the_classify_span_of_a_decided_or_guarded_turn(world, session, session_factory):
    decided = _heads(intent=("qa", 0.99), label=("sports", 0.95), difficulty=("simple", 0.95))
    gw = _gateway()
    result = await _rt(session_factory, gw, decided).invoke(world["router"].id, "Who won the 2022 World Cup?")
    assert not any(r["model"].endswith("__routing") for r in gw.requests)
    assert _classify_span(_run(session_factory, result.run_id)) == {
        "harness.classify.outcome": "decided", "harness.classify.unresolved": []}
    spam = {"spam": {"label": "spam", "confidence": 0.99}}
    result = await _rt(session_factory, _gateway(), spam).invoke(world["router"].id, "WINNER!! claim your prize")
    assert _classify_span(_run(session_factory, result.run_id))["harness.classify.outcome"] == "guarded"
    # a chat-model classifier's span carries the verdict too
    router = make_hosted(session, specs.catalog_router("llm-router", classifier="qwen3:8b"))
    gw = _gateway(classify_args={"intent": "reasoning", "domain": "algebra", "difficulty": 0.85,
                                 "guards": {"spam": False}, "confidence": {"intent": 0.9, "difficulty": 0.8}})
    result = await _rt(session_factory, gw).invoke(router.id, "Solve 2x + 3 = 11")
    assert _classify_span(_run(session_factory, result.run_id))["harness.classify.outcome"] == "decided"


# ------------------------------------------------------------------ 4.3 chat-model classifier
async def test_a_chat_model_classifier_provides_every_dimension_in_one_call(world, session, session_factory):
    router = make_hosted(session, specs.catalog_router("llm-router", classifier="qwen3:8b"))
    gw = _gateway(classify_args={"intent": "reasoning", "domain": "algebra", "difficulty": 0.85,
                                 "guards": {"spam": False}, "confidence": {"intent": 0.9, "difficulty": 0.8}})
    result = await _rt(session_factory, gw).invoke(router.id, "Solve 2x + 3 = 11")
    assert result.status == "ok", result.error
    groups = [r["model"] for r in gw.requests]
    assert groups[0] == "llm-router__classification" and not any(g.endswith("__routing") for g in groups)
    sig = _run(session_factory, result.run_id).routing_signal["signal"]
    methods = {d: (sig[d]["producer"]["method"], sig[d]["producer"]["step"], sig[d]["producer"]["model"])
               for d in ("intent", "domain", "difficulty")}
    assert methods == {"intent": ("llm_classification", "classify", "qwen3:8b"),
                       "domain": ("llm_classification", "classify", "qwen3:8b"),
                       "difficulty": ("llm_estimate", "classify", "qwen3:8b")}
    assert (sig["intent"]["value"], sig["intent"]["confidence"], sig["domain"]["value"]) == ("reasoning", 0.9, "algebra")
    assert groups[-1].startswith("reasoning-target__")


async def test_an_off_catalog_value_counts_as_missing(world, session, session_factory):
    router = make_hosted(session, specs.catalog_router("llm-router", classifier="qwen3:8b"))
    gw = _gateway(classify_args={"intent": "shopping", "domain": "none", "difficulty": 0.1, "guards": {"spam": False}},
                  route_args={"intent": "chat"})
    result = await _rt(session_factory, gw).invoke(router.id, "hi")
    route_req = [r for r in gw.requests if r["model"].endswith("__routing")][0]
    # the intent was off-catalog and the difficulty came without a confidence, so the completion call is asked for
    # the intent, a domain to go with it, and the difficulty
    assert set(route_req["tools"][0]["function"]["parameters"]["properties"]) == {
        "intent", "domain", "difficulty", "confidence"}
    sig = _run(session_factory, result.run_id).routing_signal["signal"]
    assert sig["intent"]["value"] == "chat"
    assert any((d["dimension"], d["value"], d["reason"]) == ("intent", "shopping", "not_in_catalog")
               for d in sig["discarded"])
    assert any((d["dimension"], d["value"], d["reason"]) == ("difficulty", 0.1, "no_confidence")
               for d in sig["discarded"])


# ------------------------------------------------------------------ 4.4 completion and the heuristic
async def test_the_heuristic_fills_a_difficulty_the_routing_call_omits(world, session_factory):
    gw = _gateway(route_args={"intent": "chat"})
    result = await _rt(session_factory, gw).invoke(world["router"].id, "hello")
    assert _run(session_factory, result.run_id).routing_signal["signal"]["difficulty"]["producer"] == {
        "method": "heuristic", "step": "fallback"}


async def test_a_routing_call_that_never_names_an_intent_fails_the_turn(world, session_factory):
    gw = FakeGateway(lambda b: Reply("I think it's a question."))
    result = await _rt(session_factory, gw).invoke(world["router"].id, "hello")
    assert result.status == "error" and "route_request" in result.error
    assert len(gw.requests) == 2  # the corrective retry was tried


# ------------------------------------------------------------------ 5.1 resolution
def _sig(intent=None, difficulty=0.2, spam=False, domain=None):
    return {"guards": {"spam": {"triggered": spam}}, "intent": {"value": intent} if intent else None,
            "domain": {"value": domain} if domain else None, "difficulty": {"value": difficulty}}


@pytest.mark.parametrize("sig,kind_map,expected", [
    (_sig("qa", 0.9), {}, {"action": "handoff", "catalog_kind": "reasoning", "routed_kind": "reasoning", "band": "complex"}),
    (_sig("support", 0.2), {"qa": "chatbot"}, {"action": "handoff", "catalog_kind": "qa", "routed_kind": "chatbot"}),
    (_sig("support", 0.2), {"qa": "error"}, {"action": "error", "reason": "kind_mapped_to_error"}),
    (_sig("qa", 0.2), {}, {"action": "handoff", "catalog_kind": "chatbot", "routed_kind": "chatbot"}),
    (_sig("chat", 0.99), {}, {"action": "handoff", "routed_kind": "chatbot"}),
    (_sig("haiku"), {}, {"action": "error", "reason": "unknown_intent"}),
    (_sig("qa", spam=True), {}, {"action": "short_circuit", "guard": "spam"}),
])
def test_resolution(sig, kind_map, expected):
    decision = resolve(CAT, sig, kind_map)
    assert {k: decision.get(k) for k in expected} == expected


async def test_spam_is_guarded_before_routing(world, session_factory):
    gw = _gateway(route_args={"intent": "chat", "difficulty": 0.1})
    spam = {"spam": {"label": "spam", "confidence": 0.99}, "label": {"label": "world", "confidence": 0.5}}
    result = await _rt(session_factory, gw, spam).invoke(world["router"].id, "WIN A FREE CRUISE")
    assert result.output == CAT.guards[0].response and not result.child_run_ids
    assert _run(session_factory, result.run_id).spans[-1]["name"] == "short_circuit"
    assert gw.requests == []  # the classifier's guard decided it: no routing call is spent
    assert [s["name"] for s in _run(session_factory, result.run_id).spans] == ["classify", "route", "short_circuit"]


async def test_same_signal_same_route_whichever_classifier(world, session, session_factory):
    llm_router = make_hosted(session, specs.catalog_router("llm-router", classifier="qwen3:8b"))
    local = _gateway(route_args={"intent": "qa", "difficulty": 0.9, "confidence": {"difficulty": 0.9}})
    a = await _rt(session_factory, local).invoke(world["router"].id, "Why did the 2008 crisis spread globally?")
    llm = _gateway(classify_args={"intent": "qa", "domain": "sports", "difficulty": 0.9, "guards": {"spam": False},
                                  "confidence": {"difficulty": 0.9}})
    b = await _rt(session_factory, llm).invoke(llm_router.id, "Why did the 2008 crisis spread globally?")
    da = _run(session_factory, a.run_id).routing_signal["decision"]
    db = _run(session_factory, b.run_id).routing_signal["decision"]
    keys = ("action", "intent", "domain", "band", "catalog_kind", "routed_kind", "target_agent")
    assert {k: da[k] for k in keys} == {k: db[k] for k in keys}
    assert da["routed_kind"] == "reasoning"  # the qa + complex override


# ------------------------------------------------------------------ 5.2 hand-off
async def test_the_hand_off_carries_difficulty_intent_and_domain(world, session_factory):
    gw = _gateway(route_args={"intent": "qa", "difficulty": 0.2, "confidence": {"difficulty": 0.7}})
    result = await _rt(session_factory, gw).invoke(world["router"].id, "Who won the 2022 World Cup?")
    child = _run(session_factory, result.child_run_ids[0])
    assert (child.difficulty, child.difficulty_source, child.route_intent, child.route_domain) == (
        0.2, "router", "qa", "sports")


async def test_a_turn_the_classifier_decided_names_the_targets_model(world, session_factory):
    """The router makes no model call of its own when the classifier decides, but its answer is the target's: the
    turn names the target's model, so live evaluation can judge it and never lets that model judge it."""
    from app.models import AgentTurn

    decided = _heads(intent=("qa", 0.99), label=("sports", 0.95), difficulty=("simple", 0.95))
    result = await _rt(session_factory, _gateway(), decided).invoke(world["router"].id, "Who won the 2022 World Cup?")
    assert result.status == "ok" and result.usage["llm_calls"] == 0  # the target's calls are counted on its own turn
    assert result.models == ["ollama_chat/x"]
    with session_factory() as s:
        assert s.get(AgentTurn, result.turn_id).models == ["ollama_chat/x"]


async def test_the_hand_off_span_follows_the_genai_agent_transfer_convention(world, session_factory):
    """The router's trace reads: the router (caller) ran a hand-off tool that transferred the request to a named target
    agent, whose own turn - its model and tool calls - is nested inside that tool span, in the same trace."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    gw = _gateway(route_args={"intent": "qa", "difficulty": 0.2, "confidence": {"difficulty": 0.7}})
    rt = runtime(session_factory, gw, classifier_transport=classifier_transport(SPORTS), tracer_provider=provider)
    result = await rt.invoke(world["router"].id, "Who won the 2022 World Cup?")
    assert result.status == "ok"
    spans = {s.name: s for s in exporter.get_finished_spans()}
    router_name = world["router"].name

    (router_root,) = [s for s in exporter.get_finished_spans() if s.parent is None]
    # the router's driver defines its steps in code, so its turn is a workflow invocation
    assert router_root.name == f"invoke_workflow {router_name}"
    assert router_root.attributes["gen_ai.operation.name"] == "invoke_workflow"
    assert router_root.attributes["gen_ai.agent.invocation.root"] is True
    assert router_root.attributes["gen_ai.agent.id"] == str(world["router"].id)

    handoff = spans["execute_tool handoff_to_chatbot_agent"]
    a = handoff.attributes
    assert handoff.kind.name == "INTERNAL" and handoff.parent.span_id == router_root.context.span_id
    # the caller is the router; the target is named only as the transfer target, never as gen_ai.agent.*
    assert (a["gen_ai.agent.name"], a["gen_ai.transfer.target.name"], a["gen_ai.transfer.mode"]) == (
        router_name, "chat-target", "return_to_caller")
    assert (a["gen_ai.tool.name"], a["gen_ai.tool.type"]) == ("handoff_to_chatbot_agent", "extension")
    assert "target_agent" not in a["gen_ai.tool.call.arguments"]
    assert a["gen_ai.tool.call.result"] == result.output

    target_root = spans["invoke_agent chat-target"]
    assert target_root.context.trace_id == router_root.context.trace_id
    assert target_root.parent.span_id == handoff.context.span_id
    assert "gen_ai.agent.invocation.root" not in target_root.attributes  # nested, so not the root invocation
    target_chat = next(s for s in exporter.get_finished_spans()
                       if s.parent is not None and s.parent.span_id == target_root.context.span_id)
    assert target_chat.name.startswith("chat ")
    # the hand-off span lasts as long as the target's turn
    assert handoff.start_time <= target_root.start_time and handoff.end_time >= target_root.end_time

    classify = spans["execute_tool classify"].attributes
    assert classify["gen_ai.request.model"] == "@classifier_model/classifier_model"  # the model, not its URL
    assert (classify["server.address"], classify["gen_ai.tool.type"]) == ("classifier.local", "extension")
    assert spans["execute_tool route"].attributes["gen_ai.tool.type"] == "function"


# ------------------------------------------------------------------ 6.1 recording
async def test_the_signal_is_visible_on_the_run(world, session_factory):
    events = []
    gw = _gateway(route_args={"intent": "qa", "difficulty": 0.2})
    rt = _rt(session_factory, gw)
    rt.event_listeners.append(lambda aid, traffic, e: events.append(e))
    result = await rt.invoke(world["router"].id, "Who won the 2022 World Cup?")
    run = _run(session_factory, result.run_id)
    rec = run.routing_signal
    assert rec["catalog"]["name"] == "tasks" and rec["catalog"]["version"] == 1 and len(rec["catalog"]["hash"]) == 64
    assert rec["prompt_hash"] == prompts.prompt_hash(CAT) and rec["classifier"] == "@classifier_model/classifier_model"
    assert rec["decision"]["target_agent"] == "chat-target"
    route = [s for s in run.spans if s["name"] == "route"][0]
    assert route["harness"]["harness.route.intent"] == "qa" and route["harness"]["harness.route.kind"] == "chatbot"
    assert route["harness"]["harness.route.catalog_version"] == 1
    assert [s["name"] for s in run.spans][:3] == ["classify", "gen_ai.chat", "route"]
    router_events = [e for e in events if e.get("turn_id") == run.turn_external_id]
    assert [e["type"] for e in router_events] == ["turn.start", "turn.end"]


# ------------------------------------------------------------------ 6.2 shadow
async def test_shadowing_the_local_classifier(world, session, session_factory):
    router = make_hosted(session, specs.catalog_router(
        "llm-router", classifier="qwen3:8b", shadow="@classifier_model/classifier_model"))
    gw = _gateway(classify_args={"intent": "qa", "domain": "world", "difficulty": 0.2, "guards": {"spam": False}})
    result = await _rt(session_factory, gw).invoke(router.id, "Who won the 2022 World Cup?")
    rec = _run(session_factory, result.run_id).routing_signal
    assert rec["decision"]["domain"] == "world"  # the route follows the classifier, not the shadow
    shadow = rec["shadow"]
    assert shadow["classifier"] == "@classifier_model/classifier_model"
    assert shadow["signal"]["domain"]["value"] == "sports" and shadow["signal"]["intent"] is None
    assert "shadow_classify" in [s["name"] for s in _run(session_factory, result.run_id).spans]


async def test_a_failing_shadow_never_fails_the_turn(world, session, session_factory):
    router = make_hosted(session, specs.catalog_router(
        "llm-router", classifier="qwen3:8b", shadow="@classifier_model/classifier_model"))
    gw = _gateway(classify_args={"intent": "chat", "difficulty": 0.1, "guards": {"spam": False}})
    broken = httpx.MockTransport(lambda request: httpx.Response(500))
    result = await _rt(session_factory, gw, broken).invoke(router.id, "hi")
    assert result.status == "ok"
    shadow = _run(session_factory, result.run_id).routing_signal["shadow"]
    assert "failed" in shadow["error"] and "signal" not in shadow


async def test_a_shadow_over_budget_is_skipped_not_the_turn(world, session, session_factory):
    spec = specs.catalog_router("llm-router", classifier="qwen3:8b", shadow="gemma4:e4b")
    spec["budgets"] = {"max_llm_calls": 1, "max_handoff_depth": 1}
    router = make_hosted(session, spec)
    gw = _gateway(classify_args={"intent": "chat", "difficulty": 0.1, "guards": {"spam": False},
                                 "confidence": {"difficulty": 0.9}})
    result = await _rt(session_factory, gw).invoke(router.id, "hi")
    assert result.status == "ok", result.error
    shadow = _run(session_factory, result.run_id).routing_signal["shadow"]
    assert shadow["skipped"].startswith("budget:") and "max_llm_calls" in shadow["skipped"]
    assert [r["model"] for r in gw.requests][0] == "llm-router__classification"


# ------------------------------------------------------------------ 11.1 the README's catalog section
def test_the_readmes_catalog_example_matches_a_valid_router():
    import re

    import yaml

    text = (specs.ROOT / "harness" / "README.md").read_text()
    section = text.split("## Task catalog", 1)[1].split("\n## ", 1)[0]
    blocks = [yaml.safe_load(b) for b in re.findall(r"```yaml\n(.*?)```", section, re.DOTALL)]
    [driver] = [b["driver"] for b in blocks if "driver" in b]
    [difficulty] = [b["difficulty"] for b in blocks if "difficulty" in b]
    doc = catalog()
    doc["difficulty"].update(difficulty)  # the README's estimation-order example is a valid catalog setting
    assert TaskCatalog.model_validate(doc).difficulty.estimate == ["classifier", "llm", "heuristic"]
    spec = specs.catalog_router(shadow="@classifier_model/classifier_model")
    spec["models"]["local_classifier"] = spec["models"].pop("shadow")
    spec["driver"].update(driver)
    from app.harness.validate import validate_document

    report = validate_document(None, spec)
    assert report.ok, report.as_dict()
    assert report.spec.driver.rules.catalog == "tasks" and report.spec.driver.shadow_classifier == "local_classifier"



async def test_a_classifier_domain_that_does_not_fit_gives_way_to_the_routing_calls(world, session_factory):
    """Found live (then with the news-topic head): a maths problem labelled `sci-tech`, which `reasoning` does not
    declare."""
    gw = _gateway(route_args={"intent": "reasoning", "domain": "algebra", "difficulty": 0.5,
                              "confidence": {"difficulty": 0.7}})
    sci = {"spam": {"label": "ham", "confidence": 0.94}, "label": {"label": "sci-tech", "confidence": 0.85}}
    result = await _rt(session_factory, gw, sci).invoke(world["router"].id, "Solve 2x + 3 = 11")
    sig = _run(session_factory, result.run_id).routing_signal["signal"]
    assert (sig["domain"]["value"], sig["domain"]["producer"]["method"]) == ("algebra", "llm_estimate")
    assert any((d["dimension"], d["value"], d["reason"], d["confidence"], d["producer"]["head"]) == (
        "domain", "sci-tech", "not_a_domain_of_intent", 0.85, "label") for d in sig["discarded"])
    child = _run(session_factory, result.child_run_ids[0])
    assert (child.route_intent, child.route_domain) == ("reasoning", "algebra")


async def test_a_chat_model_classifier_with_intent_is_not_asked_again_for_a_domain(world, session, session_factory):
    router = make_hosted(session, specs.catalog_router("llm-router", classifier="qwen3:8b"))
    gw = _gateway(classify_args={"intent": "qa", "domain": "none", "difficulty": 0.3, "guards": {"spam": False},
                                 "confidence": {"difficulty": 0.8}})
    await _rt(session_factory, gw).invoke(router.id, "What's the boiling point of water?")
    assert not any(r["model"].endswith("__routing") for r in gw.requests)


# ------------------------------------------------------------------ add-classifier-improvement-loop 1.1
async def test_the_routing_record_keeps_the_classifiers_own_answer_even_below_its_threshold(world, session_factory):
    """The classifier said `qa` at 0.55 (below 0.8); the routing call decided `support`. The improvement loop compares
    the classifier's own answer, so the record keeps `qa` at 0.55, marked not confident."""
    heads = _heads(intent=("qa", 0.55), label=("product", 0.95), difficulty=("simple", 0.95))
    gw = _gateway(route_args={"intent": "support", "difficulty": 0.2, "confidence": {"difficulty": 0.9}})
    result = await _rt(session_factory, gw, heads).invoke(world["router"].id, "my promo code isnt working")
    rec = _run(session_factory, result.run_id).routing_signal
    assert rec["signal"]["intent"]["value"] == "support"  # what routed
    assert rec["classifier_signal"] == {
        "intent": {"value": "qa", "confidence": 0.55, "confident": False},
        "domain": {"value": "product", "confidence": 0.95, "confident": True},
        "band": {"value": "simple", "confidence": 0.95, "confident": True},
    }


def test_own_view_reads_a_below_threshold_difficulty_as_its_band():
    sig = signal.from_custom(CAT, _heads(intent=("chat", 0.99), difficulty=("complex", 0.4)))
    view = signal.own_view(CAT, sig)
    assert view["band"] == {"value": "complex", "confidence": 0.4, "confident": False}
    assert view["intent"]["confident"] is True and "domain" not in view


# ------------------------------------------------------------------ add-classifier-improvement-loop 1.2
async def test_the_run_and_the_classify_span_carry_the_classifiers_version(world, session_factory):
    from app.harness import classifier_versions

    versions = {"spam": "sha256:s", "intent": "sha256:i", "label": "sha256:l", "difficulty": "sha256:d"}
    heads = _heads(intent=("qa", 0.99), label=("sports", 0.95), difficulty=("simple", 0.95))
    rt = runtime(session_factory, _gateway(), classifier_transport=classifier_transport(heads, versions=versions))
    result = await rt.invoke(world["router"].id, "Who won the 2022 World Cup?")
    run = _run(session_factory, result.run_id)
    expected = classifier_versions.combined(versions, ["difficulty", "intent", "label", "spam"])
    assert expected.startswith("sha256:") and run.routing_signal["classifier_version"] == expected
    assert _classify_span(run)["harness.classifier.version"] == expected
    # a different bundle for one head is a different classifier
    assert classifier_versions.combined({**versions, "intent": "sha256:i2"}, list(versions)) != expected


async def test_a_classifier_without_versions_is_recorded_without_one(world, session_factory):
    heads = _heads(intent=("qa", 0.99), label=("sports", 0.95), difficulty=("simple", 0.95))
    result = await _rt(session_factory, _gateway(), heads).invoke(world["router"].id, "Who won the 2022 World Cup?")
    run = _run(session_factory, result.run_id)
    assert run.routing_signal["classifier_version"] is None
    assert "harness.classifier.version" not in _classify_span(run)


# ------------------------------------------------------------------ add-classifier-improvement-loop 1.6
async def test_a_chat_classify_span_covers_its_call(world, session, session_factory):
    """The span's start is taken before the call, so a chat classifier's latency is visible in the trace."""
    router = make_hosted(session, specs.catalog_router("slow-llm-router", classifier="qwen3:8b"))

    def reply(body):
        tool = ((body.get("tool_choice") or {}).get("function") or {}).get("name")
        if tool == prompts.CLASSIFY_TOOL:
            return Reply("", model="ollama_chat/qwen3:8b", delay_s=0.3, tool_calls=[tool_call(
                prompts.CLASSIFY_TOOL, {"intent": "chat", "difficulty": 0.1, "guards": {"spam": False},
                                        "confidence": {"difficulty": 0.9}})])
        return Reply("answer", model="ollama_chat/x")

    result = await _rt(session_factory, FakeGateway(reply)).invoke(router.id, "hi")
    [span] = [s for s in _run(session_factory, result.run_id).spans if s.get("kind") == "classify"]
    took = datetime.fromisoformat(span["ended_at"]) - datetime.fromisoformat(span["started_at"])
    assert took.total_seconds() >= 0.25
