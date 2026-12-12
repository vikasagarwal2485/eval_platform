"""`add-classification-aware-model-routing` tasks 3.1-3.4: allowed providers enforced on every call, policy fallbacks
(slots, the catalog router's classifier and routing, tiers, the shadow), gateway fallbacks, propagation and the API
(spec `agent-harness-data-classification`)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import repo
from app.harness import org_policy
from app.harness.catalog import prompts
from app.main import create_app
from app.models import HarnessRun
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, make_hosted, runtime, settings, tool_call

LOCAL_ONLY_SENSITIVE = {"public": ["*"], "internal": ["*"], "confidential": ["local", "custom"],
                        "restricted": ["local", "custom"]}
PII = {"id": "pii-confidential", "type": "pii", "hooks": ["input"], "action": "classify", "classify_as": "confidential"}
SPORTS = {"spam": {"label": "ham", "confidence": 0.97}, "label": {"label": "sports", "confidence": 0.9}}


def _baseline(session, **doc):
    base = {"allowed_providers": LOCAL_ONLY_SENSITIVE, **doc}
    org_policy.update(session, base, actor="ops")
    session.commit()


def _run(session_factory, run_id) -> HarnessRun:
    with session_factory() as s:
        return s.get(HarnessRun, run_id)


@pytest.fixture
def providers(session):
    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ",
                         base_url="https://x.openai.azure.com", ack_at=None)
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    session.commit()


# ------------------------------------------------------------------ 3.1 enforcement on every call
async def test_a_tightened_baseline_stops_a_cloud_call_immediately(session, session_factory, providers):
    agent = make_hosted(session, specs.chatbot(models={"default": "@azure-main/o3-mini"}))
    org_policy.ensure_seeded(session)
    _baseline(session, allowed_providers={**LOCAL_ONLY_SENSITIVE, "internal": ["local"]})
    gw = FakeGateway([])
    result = await runtime(session_factory, gw).invoke(agent.id, "hi")
    assert result.status == "denied" and gw.requests == []
    [d] = [d for d in result.decisions if d["policy_id"] == "org_allowed_providers"]
    assert d["decision"] == "deny" and d["meta"]["classification"] == "internal"
    assert d["meta"]["from_model"] == "@azure-main/o3-mini" and d["meta"]["baseline_version"] == 2


async def test_allowed_providers_are_called_as_before(session, session_factory, providers):
    agent = make_hosted(session, specs.chatbot(models={"default": "@azure-main/o3-mini"}))
    gw = FakeGateway([Reply("hello")])
    result = await runtime(session_factory, gw).invoke(agent.id, "hi")
    assert result.status == "ok" and gw.requests[0]["model"] == "support-bot__default"
    assert not [d for d in result.decisions if d["policy_id"] == "org_allowed_providers"]
    run = _run(session_factory, result.run_id)
    assert run.data_classification == "internal" and run.classification_reasons["reasons"] == [
        {"source": "agent", "level": "internal"}]


async def test_a_disallowed_gateway_fallback_is_not_sent(session, session_factory, providers):
    spec = specs.chatbot(models={"default": {"model": "qwen3:8b", "fallback": "@azure-main/o3-mini"}},
                         policies=[PII])
    agent = make_hosted(session, spec)
    org_policy.ensure_seeded(session)
    _baseline(session)
    gw = FakeGateway([Reply("ok")])
    result = await runtime(session_factory, gw).invoke(agent.id, "write to a@b.com")
    assert result.status == "ok" and "fallbacks" not in gw.requests[0]
    assert [d["decision"] for d in result.decisions if d["policy_id"] == "org_allowed_providers"] == ["restrict_fallback"]
    gw2 = FakeGateway([Reply("ok")])
    await runtime(session_factory, gw2).invoke(agent.id, "no personal data here")
    assert gw2.requests[0].get("fallbacks") == ["support-bot__default__fallback"]  # internal: allowed


async def test_a_slot_falls_back_to_its_inline_policy_fallback(session, session_factory, providers):
    spec = specs.chatbot(models={"default": {"model": "@azure-main/o3-mini", "policy_fallback": "qwen3:8b"}},
                         policies=[PII])
    agent = make_hosted(session, spec)
    org_policy.ensure_seeded(session)
    _baseline(session)
    gw = FakeGateway(lambda b: Reply(f"from {b['model']}"))
    result = await runtime(session_factory, gw).invoke(agent.id, "my email is jane@example.com")
    assert result.output == "from support-bot__default__policy"
    assert [r["model"] for r in gw.requests] == ["support-bot__default__policy"]
    [d] = [d for d in result.decisions if d["policy_id"] == "org_allowed_providers"]
    assert d["decision"] == "substitute"
    assert (d["meta"]["from_model"], d["meta"]["to_slot"], d["meta"]["to_model"]) == (
        "@azure-main/o3-mini", "default__policy", "qwen3:8b")
    run = _run(session_factory, result.run_id)
    assert run.data_classification == "confidential"
    assert run.spans[0]["harness"]["harness.model.substituted_from"] == "@azure-main/o3-mini"


# ------------------------------------------------------------------ 3.2 the Azure catalog router
def _azure_router():
    spec = specs.catalog_router("azure-router")
    spec["models"] = {
        "classification": {"model": "@azure-main/o3-mini", "policy_fallback": "@classifier_model/classifier_model"},
        "routing": {"model": "@azure-main/o3-mini", "policy_fallback": "gemma4:e4b"},
    }
    spec["driver"]["shadow_classifier"] = "@classifier_model/classifier_model"
    return spec


@pytest.fixture
def azure_router(session, providers):
    make_hosted(session, specs.chatbot("chat-target"))
    make_hosted(session, specs.pipeline("reasoning-target"))
    router = make_hosted(session, _azure_router())
    org_policy.ensure_seeded(session)
    _baseline(session, policies=[PII])
    return router


def _router_gateway():
    def reply(body):
        tool = ((body.get("tool_choice") or {}).get("function") or {}).get("name")
        if tool == prompts.CLASSIFY_TOOL:
            return Reply("", model="azure/o3-mini", tool_calls=[tool_call(prompts.CLASSIFY_TOOL, {
                "intent": "qa", "domain": "sports", "difficulty": 0.2, "guards": {"spam": False},
                "confidence": {"difficulty": 0.9}})])
        if tool == prompts.ROUTE_TOOL:
            return Reply("", model="ollama_chat/gemma4:e4b", tool_calls=[tool_call(prompts.ROUTE_TOOL, {
                "intent": "qa", "difficulty": 0.2, "confidence": {"difficulty": 0.9}})])
        return Reply("answer", model="ollama_chat/x")
    return FakeGateway(reply)


async def test_the_azure_router_uses_local_models_for_a_confidential_request(session_factory, azure_router):
    gw = _router_gateway()
    calls = []
    rt = runtime(session_factory, gw, classifier_transport=classifier_transport(SPORTS, calls))
    result = await rt.invoke(azure_router.id, "Who won the 2022 World Cup? Mail me at jane@example.com")
    assert result.status == "ok", result.error
    groups = [r["model"] for r in gw.requests]
    assert not any(g in ("azure-router__classification", "azure-router__routing") for g in groups)
    assert groups[0] == "azure-router__routing__policy" and calls  # the local classifier was called
    run = _run(session_factory, result.run_id)
    assert run.data_classification == "confidential"
    assert run.classification_reasons["reasons"][-1] == {"source": "policy", "policy": "pii-confidential",
                                                          "level": "confidential", "types": ["email"]}
    subs = [d["meta"] for d in run.decisions if d["decision"] == "substitute"]
    assert [(m["from_slot"], m["to_slot"], m["to_model"]) for m in subs] == [
        ("classification", "classification__policy", "@classifier_model/classifier_model"),
        ("routing", "routing__policy", "gemma4:e4b")]
    assert run.routing_signal["shadow"]["classifier"] == "@classifier_model/classifier_model"
    sig = run.routing_signal["signal"]
    assert sig["domain"]["producer"]["method"] == "classifier_head"  # classified locally
    child = _run(session_factory, result.child_run_ids[0])
    assert child.data_classification == "confidential"
    assert {"source": "parent", "level": "confidential"} in child.classification_reasons["reasons"]


async def test_the_same_router_still_uses_azure_for_internal_requests(session_factory, azure_router):
    gw = _router_gateway()
    calls = []
    rt = runtime(session_factory, gw, classifier_transport=classifier_transport(SPORTS, calls))
    result = await rt.invoke(azure_router.id, "Who won the 2022 World Cup?")
    assert result.status == "ok", result.error
    assert gw.requests[0]["model"] == "azure-router__classification"  # o3-mini classified it
    assert not [d for d in result.decisions if d["decision"] == "substitute"]
    run = _run(session_factory, result.run_id)
    assert run.routing_signal["signal"]["intent"]["producer"]["method"] == "llm_classification"
    assert run.routing_signal["shadow"]["signal"] is not None and len(calls) == 1  # the local model ran as the shadow


async def test_a_disallowed_shadow_is_skipped(session, session_factory, providers):
    make_hosted(session, specs.chatbot("chat-target"))
    make_hosted(session, specs.pipeline("reasoning-target"))
    router = make_hosted(session, specs.catalog_router("shadowed", shadow="@azure-main/o3-mini"))
    org_policy.ensure_seeded(session)
    _baseline(session)
    gw = _router_gateway()
    rt = runtime(session_factory, gw, classifier_transport=classifier_transport(SPORTS))
    result = await rt.invoke(router.id, "Who won?", data_classification="confidential")
    shadow = _run(session_factory, result.run_id).routing_signal["shadow"]
    assert shadow["skipped"].startswith("provider_not_allowed") and "signal" not in shadow
    assert not any(r["model"] == "shadowed__shadow" for r in gw.requests)


# ------------------------------------------------------------------ 3.3 tiers
async def test_a_confidential_hard_question_skips_a_cloud_high_tier(session, session_factory, providers):
    slot = specs.tiered_slot(tiers={"low": "qwen2.5:0.5b", "medium": "qwen3:8b", "high": "@azure-main/o3-mini"})
    agent = make_hosted(session, specs.chatbot("tiered", models={"default": slot}))
    org_policy.ensure_seeded(session)
    _baseline(session)
    gw = FakeGateway(lambda b: Reply("a"))
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.9, data_classification="confidential")
    assert gw.requests[0]["model"] == "tiered__default__medium"
    [c] = _run(session_factory, result.run_id).tier_choices
    assert (c["selected"], c["used"], c["stepdown_reason"]) == ("high", "medium", "provider_not_allowed")
    gw2 = FakeGateway(lambda b: Reply("a"))
    await runtime(session_factory, gw2).invoke(agent.id, "q", difficulty=0.9)  # internal: high is fine
    assert gw2.requests[0]["model"] == "tiered__default__high"


async def test_provider_skip_then_cost_ceiling(session, session_factory, providers):
    repo.create_provider(session, kind="openai", name="openai-main", key_env="K", base_url=None, ack_at=None)
    session.commit()
    slot = specs.tiered_slot(tiers={"low": "qwen2.5:0.5b", "medium": "@openai-main/gpt-4o", "high": "@azure-main/o3-mini"})
    agent = make_hosted(session, specs.chatbot("tiered", models={"default": slot},
                                               tiering={"objective": {"max_cost_per_turn_usd": 0.001}}))
    org_policy.ensure_seeded(session)
    _baseline(session, allowed_providers={**LOCAL_ONLY_SENSITIVE, "confidential": ["local", "openai-main"]})
    gw = FakeGateway(lambda b: Reply("a"))
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.9, data_classification="confidential")
    [c] = _run(session_factory, result.run_id).tier_choices
    assert (c["used"], c["stepdown_reason"]) == ("low", "provider_not_allowed+cost_ceiling")


# ------------------------------------------------------------------ 3.4 API
def test_the_invoke_api_accepts_a_classification_and_ignores_a_looser_one(session, session_factory, providers):
    agent = make_hosted(session, specs.chatbot())
    gw = FakeGateway(lambda b: Reply("a"))
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_gateway_transport=gw.transport, harness_classifier_transport=classifier_transport({}))
    with TestClient(app) as c:
        r = c.post(f"/api/harness/agents/{agent.id}/invoke", json={"input": "q", "data_classification": "restricted"})
        run = c.get(f"/api/harness/agents/{agent.id}/runs/{r.json()['run_id']}").json()
        assert run["data_classification"] == "restricted"
        r = c.post(f"/api/harness/agents/{agent.id}/invoke", json={"input": "q", "data_classification": "public"})
        run = c.get(f"/api/harness/agents/{agent.id}/runs/{r.json()['run_id']}").json()
        assert run["data_classification"] == "internal"
        assert run["classification_reasons"]["ignored"] == [
            {"source": "caller", "level": "public", "reason": "looser_than_agent"}]
        assert c.post(f"/api/harness/agents/{agent.id}/invoke",
                      json={"input": "q", "data_classification": "secret"}).status_code == 422


# ------------------------------------------------------------------ 5.1 recording on the trace
async def test_the_trace_carries_the_classification_and_substitutions(session, session_factory, providers):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    spec = specs.chatbot(models={"default": {"model": "@azure-main/o3-mini", "policy_fallback": "qwen3:8b"}},
                         policies=[PII])
    agent = make_hosted(session, spec)
    org_policy.ensure_seeded(session)
    _baseline(session)
    await runtime(session_factory, FakeGateway([Reply("ok")]), tracer_provider=provider).invoke(agent.id, "a@b.com please")
    finished = exporter.get_finished_spans()
    root_span = next(s for s in finished if s.parent is None)
    chat = next(s for s in finished if s.attributes.get("gen_ai.operation.name") == "chat")
    assert root_span.attributes["harness.data_classification"] == "confidential"
    assert chat.attributes["harness.model.substituted_from"] == "@azure-main/o3-mini"
    root = root_span.attributes
    assert root["harness.data_classification.reasons"] == "agent,policy:pii-confidential"
    assert root["harness.data_classification.pii_types"] == "email"  # the type found, never the value
    assert "a@b.com" not in repr(dict(root))
    assert "harness.data_classification.caller" not in root  # nothing sent by the caller


@pytest.mark.parametrize("declared, level, reasons, ignored", [
    ("restricted", "restricted", "agent,caller", None),   # raised the level
    ("internal", "internal", "agent", None),             # the same as the agent's own: recorded, no effect
    ("public", "internal", "agent", True),               # looser than the agent's own: ignored
])
async def test_the_trace_shows_the_callers_label(session, session_factory, providers, declared, level, reasons, ignored):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    agent = make_hosted(session, specs.chatbot(models={"default": "qwen3:8b"}))
    org_policy.ensure_seeded(session)
    result = await runtime(session_factory, FakeGateway([Reply("ok")]), tracer_provider=provider).invoke(
        agent.id, "hello", data_classification=declared)
    root = next(s for s in exporter.get_finished_spans() if s.parent is None).attributes
    assert root["harness.data_classification"] == level
    assert root["harness.data_classification.reasons"] == reasons
    assert root["harness.data_classification.caller"] == declared
    assert root.get("harness.data_classification.caller_ignored") is ignored
    assert "harness.data_classification.pii_types" not in root  # no pii policy matched
    assert _run(session_factory, result.run_id).classification_reasons["declared"] == declared



# ------------------------------------------------------------------ the deprecated form and the gateway
async def test_a_stored_revision_with_the_deprecated_governance_form_still_falls_back(session, session_factory, providers):
    spec = specs.chatbot(models={"default": "@azure-main/o3-mini", "local": "qwen3:8b"}, policies=[PII],
                         governance={"policy_fallbacks": {"default": "local"}})
    agent = make_hosted(session, spec)  # stored as is (revisions are immutable); not re-validated
    org_policy.ensure_seeded(session)
    _baseline(session)
    gw = FakeGateway(lambda b: Reply("ok"))
    result = await runtime(session_factory, gw).invoke(agent.id, "my email is jane@example.com")
    assert [r["model"] for r in gw.requests] == ["support-bot__local"]
    assert [d["meta"]["to_slot"] for d in result.decisions if d["decision"] == "substitute"] == ["local"]


def test_an_inline_fallback_gets_its_own_gateway_group_and_key_scope(session_factory, monkeypatch, session):
    from tests.test_gateway_sync import _MockGateway, _patch_gateway

    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    session.commit()
    admin = _MockGateway()
    _patch_gateway(monkeypatch, admin)
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_classifier_transport=classifier_transport({}))
    spec = specs.chatbot("fb-bot", models={"default": {"model": "qwen3:8b", "policy_fallback": "gemma4:e4b"}})
    with TestClient(app) as c:
        r = c.post("/api/harness/agents", json={"spec": spec})
        assert r.status_code == 201, r.text
        assert r.json()["declared_models"] == {"default": {"model": "qwen3:8b"}, "default__policy": "gemma4:e4b"}
    groups = {m["model_name"]: m["litellm_params"]["model"] for m in admin.db_models.values()}
    assert groups == {"fb-bot__default": "ollama_chat/qwen3:8b", "fb-bot__default__policy": "ollama_chat/gemma4:e4b"}
    minted = [body["models"] for _m, path, body in admin.calls if path == "/key/generate"][-1]
    assert set(minted) == set(groups)
