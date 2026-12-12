"""`add-harness-task-catalog` tasks 12.1-12.3 (design.md D15): producers instead of sources, the catalog's difficulty
estimation order with its LLM confidence floor, and flat route-span attributes (spec `agent-harness-catalog-routing`,
"Difficulty is estimated in the catalog's declared order", "Every routed turn records its signal")."""

from __future__ import annotations

import pytest

from app import repo
from app.harness.catalog import prompts, signal
from app.harness.catalog import store as catalog_store
from app.harness.catalog.model import TaskCatalog, validate_catalog
from app.harness.hashing import content_hash
from app.models import HarnessRun
from tests.harness import specs
from tests.harness.catalog_fixtures import catalog, shipped
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, make_hosted, runtime, tool_call

SPORTS = {"spam": {"label": "ham", "confidence": 0.97}, "label": {"label": "sports", "confidence": 0.9}}


# ------------------------------------------------------------------ 12.1 the catalog
def test_the_shipped_catalog_declares_the_estimation_order():
    cat = TaskCatalog.model_validate(shipped())
    assert cat.difficulty.estimate == ["classifier", "llm", "heuristic"] and cat.difficulty.llm_min_confidence == 0.6


def test_a_catalog_saved_before_the_order_existed_keeps_its_hash_and_behaviour():
    doc = catalog()
    del doc["difficulty"]["estimate"]
    del doc["difficulty"]["llm_min_confidence"]
    cat = TaskCatalog.model_validate(doc)
    assert cat.difficulty.estimate == ["llm", "heuristic"] and cat.difficulty.llm_min_confidence is None
    assert "estimate" not in cat.normalized()["difficulty"] and content_hash(cat.normalized()) == cat.hash()
    assert TaskCatalog.model_validate(cat.normalized()).hash() == cat.hash()


@pytest.mark.parametrize("difficulty,rule_path", [
    ({"estimate": ["llm", "llm"]}, "difficulty.estimate"),
    ({"estimate": ["guess"]}, "difficulty.estimate[0]"),
    ({"estimate": []}, "difficulty.estimate"),
    ({"llm_min_confidence": 1.5}, "difficulty.llm_min_confidence"),
])
def test_the_estimation_order_is_validated(difficulty, rule_path):
    doc = catalog()
    doc["difficulty"].update(difficulty)
    paths = [e["path"] for e in validate_catalog(doc).as_dict()["errors"]]
    assert rule_path in paths, paths


def test_difficulty_signal_maps_need_scores_in_range():
    doc = catalog()
    i = len(doc["signals"])
    doc["signals"].append({"head": "effort", "difficulty": {"easy": 0.1, "hard": 1.4}})
    errors = validate_catalog(doc).as_dict()["errors"]
    assert {"path": f"signals[{i}].difficulty.hard", "message": "difficulty score 1.4 is outside [0, 1]",
            "rule": "difficulty_score"} in errors


# ------------------------------------------------------------------ 12.2 the order, unit level
CAT = TaskCatalog.model_validate(shipped())


def _cand(value, method, confidence=None):
    return {"value": value, "confidence": confidence, "producer": {"method": method, "step": "x"}}


def _final(cat, candidates, heuristic=0.42):
    sig = signal.empty()
    sig["intent"] = {"value": "qa", "confidence": None, "producer": {"method": "llm_estimate"}}
    sig["difficulty_candidates"] = candidates
    return signal.finalize(cat, sig, lambda: heuristic)


def test_an_llm_estimate_without_a_confidence_falls_through_to_the_heuristic():
    out = _final(CAT, [_cand(0.0, "llm_estimate")])
    assert out["difficulty"] == {"value": 0.42, "confidence": None, "band": "moderate",
                                 "producer": {"method": "heuristic", "step": "fallback"}}
    assert [(d["value"], d["reason"]) for d in out["discarded"] if d["dimension"] == "difficulty"] == [(0.0, "no_confidence")]


def test_a_confident_llm_estimate_is_used_and_a_weak_one_is_not():
    assert _final(CAT, [_cand(0.7, "llm_estimate", 0.8)])["difficulty"]["value"] == 0.7
    weak = _final(CAT, [_cand(0.7, "llm_estimate", 0.5)])
    assert weak["difficulty"]["producer"]["method"] == "heuristic"
    assert any(d["reason"] == "below_min_confidence" for d in weak["discarded"])


def test_a_classifier_difficulty_head_comes_first():
    out = _final(CAT, [_cand(0.3, "llm_estimate", 0.9), _cand(0.85, "classifier_head", 0.9)])
    assert out["difficulty"]["value"] == 0.85 and out["difficulty"]["band"] == "complex"
    assert sorted(d["reason"] for d in out["discarded"] if d["dimension"] == "difficulty") == [
        "lower_in_order", "lower_in_order"]


def test_without_any_method_the_difficulty_is_absent():
    doc = catalog()
    doc["difficulty"]["estimate"] = ["classifier"]
    out = _final(TaskCatalog.model_validate(doc), [])
    assert out["difficulty"] == {"value": None, "band": None, "producer": {"method": "default", "step": "fallback"}}


def test_the_completion_call_is_asked_for_difficulty_only_when_the_order_needs_it():
    sig = signal.empty()
    assert "difficulty" in signal.missing(CAT, sig)
    sig["difficulty_candidates"] = [_cand(0.85, "classifier_head", 0.9)]
    assert "difficulty" not in signal.missing(CAT, sig)  # an acceptable value ranked before `llm` exists
    sig["difficulty_candidates"] = [_cand(0.5, "llm_estimate")]  # no confidence: not acceptable
    assert "difficulty" in signal.missing(CAT, sig)
    off = catalog()
    off["difficulty"]["estimate"] = ["classifier", "heuristic"]
    assert "difficulty" not in signal.missing(TaskCatalog.model_validate(off), signal.empty())


def test_llm_estimates_can_be_switched_off():
    doc = catalog()
    doc["difficulty"]["estimate"] = ["classifier", "heuristic"]
    cat = TaskCatalog.model_validate(doc)
    assert "difficulty" not in prompts.classify_tool(cat)["function"]["parameters"]["properties"]
    assert "Difficulty:" not in prompts.classifier_instructions(cat)
    out = _final(cat, [_cand(0.9, "llm_estimate", 0.99)])
    assert out["difficulty"]["producer"]["method"] == "heuristic"
    assert any(d["reason"] == "not_in_order" for d in out["discarded"])


def test_a_difficulty_head_is_read_through_its_signal_map():
    doc = catalog()
    doc["signals"].append({"head": "difficulty", "difficulty": {"easy": 0.15, "hard": 0.85}, "min_confidence": 0.7})
    cat = TaskCatalog.model_validate(doc)
    sig = signal.from_custom(cat, {"difficulty": {"label": "hard", "confidence": 0.9}}, model="@m/m")
    [c] = sig["difficulty_candidates"]
    assert c["value"] == 0.85 and c["producer"] == {"method": "classifier_head", "step": "classify", "model": "@m/m",
                                                     "head": "difficulty", "label": "hard"}
    weak = signal.from_custom(cat, {"difficulty": {"label": "easy", "confidence": 0.5}})
    assert weak["difficulty_candidates"] == [] and weak["discarded"][0]["reason"] == "below_min_confidence"


# ------------------------------------------------------------------ 12.2 / 12.3 end to end
@pytest.fixture
def router(session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    make_hosted(session, specs.chatbot("chat-target"))
    make_hosted(session, specs.pipeline("reasoning-target"))
    return make_hosted(session, specs.catalog_router())


def _gw(route_args):
    return FakeGateway(lambda b: Reply("", model="ollama_chat/qwen3:8b",
                                       tool_calls=[tool_call(prompts.ROUTE_TOOL, route_args)])
                       if b["model"].endswith("__routing") else Reply("answer", model="ollama_chat/x"))


async def test_live_shape_a_zero_difficulty_without_confidence_uses_the_heuristic(router, session_factory):
    """The live case behind design.md D15: the model answered 0.0 for a factual question and stated no confidence."""
    rt = runtime(session_factory, _gw({"intent": "qa", "difficulty": 0.0}), classifier_transport=classifier_transport(SPORTS))
    result = await rt.invoke(router.id, "Who won the 2022 FIFA World Cup?")
    with session_factory() as s:
        run = s.get(HarnessRun, result.run_id)
    sig = run.routing_signal["signal"]
    assert sig["difficulty"]["producer"]["method"] == "heuristic"
    assert any(d["reason"] == "no_confidence" and d["value"] == 0.0 for d in sig["discarded"])
    route = [sp for sp in run.spans if sp["name"] == "route"][0]["harness"]
    assert route["harness.route.difficulty.method"] == "heuristic" and "harness.route.difficulty.model" not in route
    assert route["harness.route.intent.method"] == "llm_estimate" and route["harness.route.intent.model"] == "qwen3:8b"
    assert route["harness.route.domain.method"] == "classifier_head"
    assert route["harness.route.domain.model"] == "@classifier_model/classifier_model"
    assert "harness.route.sources" not in route


async def test_flat_attributes_reach_the_otel_span(router, session_factory):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    gw = _gw({"intent": "qa", "difficulty": 0.3, "confidence": {"difficulty": 0.75}})
    rt = runtime(session_factory, gw, classifier_transport=classifier_transport(SPORTS), tracer_provider=provider)
    await rt.invoke(router.id, "Who won the 2022 FIFA World Cup?")
    route = [sp for sp in exporter.get_finished_spans() if sp.name == "execute_tool route"][0]
    assert route.attributes["harness.route.difficulty.method"] == "llm_estimate"
    assert route.attributes["harness.route.difficulty.model"] == "qwen3:8b"
    assert route.attributes["harness.route.band"] == "simple"
    classify = [sp for sp in exporter.get_finished_spans() if sp.name == "execute_tool classify"][0]
    assert classify.attributes["harness.classify.outcome"] == "needs_routing"
    assert tuple(classify.attributes["harness.classify.unresolved"]) == (
        "intent:no_signal", "domain:intent_unresolved", "difficulty:no_signal")


def test_the_live_catalog_can_move_to_the_order_as_a_new_version(session):
    old = catalog()
    del old["difficulty"]["estimate"]
    del old["difficulty"]["llm_min_confidence"]
    row = catalog_store.ensure_catalog_seeded(session)
    row.document, row.hash = TaskCatalog.model_validate(old).normalized(), TaskCatalog.model_validate(old).hash()
    session.flush()
    new, created, _ = catalog_store.save(session, "tasks", shipped(), actor="ops")
    assert created and new.version == 2 and new.document["difficulty"]["estimate"] == ["classifier", "llm", "heuristic"]
