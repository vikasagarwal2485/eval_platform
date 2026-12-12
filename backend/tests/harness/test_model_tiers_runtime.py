"""`add-tiered-model-routing` groups 3-5: the router's difficulty signal, the estimator, per-call tier selection, the
per-turn cost ceiling, forced tiers in test mode, candidate tier groups, and tier recording (specs
`agent-harness-model-tiers`; design.md D3-D6)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import repo
from app.harness.drivers.router import heuristic_difficulty
from app.harness.hashing import content_hash
from app.harness.runtime import InvokeRejected
from app.harness.spec import AgentSpec
from app.harness.tiering.difficulty import parse_difficulty
from app.main import create_app
from app.models import AgentSpecRevision, HarnessRun
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, make_hosted, runtime, settings


def _run(session_factory, run_id) -> HarnessRun:
    with session_factory() as s:
        return s.get(HarnessRun, run_id)


# A router passing its difficulty to the child (catalog routers always rate it) is covered by the catalog routing
# tests; classic `emit_difficulty` routers were removed with classic rules routing.


# ------------------------------------------------------------------ 3.2 heuristic difficulty
@pytest.mark.parametrize("text", ["hi", "What is the capital of Finland?", "Tell me a joke", "x" * 280])
def test_simple_inputs_score_low(text):
    assert 0.1 <= heuristic_difficulty(text) <= 0.4


@pytest.mark.parametrize("text", [
    "What is 17 * 23?", "Prove that the square root of 2 is irrational.", "Why? How? When?", "y" * 281,
    "Calculate 3 + 4 and explain why? And then why again?" + "z" * 300,
])
def test_reasoning_inputs_score_high(text):
    assert 0.55 <= heuristic_difficulty(text) <= 0.9


def test_more_reasoning_features_score_higher():
    assert heuristic_difficulty("What is 2 + 2?") < heuristic_difficulty("Calculate 2 + 2. Why? How?" + "a" * 300)


# ------------------------------------------------------------------ 3.4 estimator
def _with_estimator(name="est-bot"):
    spec = specs.tiered_chatbot(name, tiering={"estimator": {"model": "rater"}})
    spec["models"]["rater"] = "qwen2.5:0.5b"
    return spec


@pytest.mark.parametrize("reply,expected", [("0.9", 0.9), ("<think>hmm 0.1</think>0.2", 0.2), ("about .5", 0.5),
                                            ("I think 1", 1.0), ("very hard", None), ("7", None)])
def test_parse_difficulty(reply, expected):
    assert parse_difficulty(reply) == expected


async def test_direct_invocation_uses_the_estimator(session, session_factory):
    agent = make_hosted(session, _with_estimator())
    gw = FakeGateway([Reply("0.9"), Reply("deep answer")])
    result = await runtime(session_factory, gw).invoke(agent.id, "Prove Fermat's last theorem")
    assert [r["model"] for r in gw.requests] == ["est-bot__rater", "est-bot__default__high"]
    run = _run(session_factory, result.run_id)
    assert (run.difficulty, run.difficulty_source) == (0.9, "estimator")
    assert [s["kind"] for s in run.spans] == ["estimate_difficulty", None]


async def test_a_received_signal_skips_the_estimator(session, session_factory):
    agent = make_hosted(session, _with_estimator())
    gw = FakeGateway([Reply("answer")])
    result = await runtime(session_factory, gw).invoke(agent.id, "hi", difficulty=0.1)
    assert [r["model"] for r in gw.requests] == ["est-bot__default__low"]
    assert _run(session_factory, result.run_id).difficulty_source == "router"


async def test_without_estimator_direct_invocation_makes_no_extra_call(session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    gw = FakeGateway([Reply("answer")])
    result = await runtime(session_factory, gw).invoke(agent.id, "hi")
    assert [r["model"] for r in gw.requests] == ["tiered-bot__default__medium"]
    run = _run(session_factory, result.run_id)
    assert run.difficulty is None and run.tier_choices[0]["source"] == "default"


async def test_an_unparseable_estimate_falls_back_to_the_default_tier(session, session_factory):
    agent = make_hosted(session, _with_estimator())
    gw = FakeGateway([Reply("no idea"), Reply("answer")])
    await runtime(session_factory, gw).invoke(agent.id, "hi")
    assert gw.requests[-1]["model"] == "est-bot__default__medium"


# ------------------------------------------------------------------ 4.1 selection
@pytest.mark.parametrize("difficulty,group", [(0.2, "low"), (0.5, "medium"), (0.9, "high")])
async def test_difficulty_maps_to_tiers(session, session_factory, difficulty, group):
    agent = make_hosted(session, specs.tiered_chatbot())
    gw = FakeGateway([Reply("a")])
    await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=difficulty)
    assert gw.requests[0]["model"] == f"tiered-bot__default__{group}"


async def test_slots_choose_independently(session, session_factory):
    agent = make_hosted(session, specs.tiered_pipeline())
    gw = FakeGateway([Reply("easy"), Reply("solved")])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.9)
    assert [r["model"] for r in gw.requests] == ["tiered-reasoner__classification", "tiered-reasoner__reasoning__high"]
    choices = _run(session_factory, result.run_id).tier_choices
    assert [c["slot"] for c in choices] == ["reasoning"]  # the pinned slot records no tier choice


async def test_an_untiered_agent_is_called_exactly_as_before(session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    gw = FakeGateway([Reply("Hello!")])
    result = await runtime(session_factory, gw).invoke(agent.id, "hi", difficulty=0.9)
    assert gw.requests[0]["model"] == "support-bot__default"
    run = _run(session_factory, result.run_id)
    assert run.tier_choices is None and all("harness" not in s for s in run.spans)


# ------------------------------------------------------------------ 4.2 ceiling
def _cloud_tiers(session, ceiling, name="cost-bot", medium="qwen3:8b", high="@openai-main/gpt-4o", **budgets):
    repo.create_provider(session, kind="openai", name="openai-main", key_env="K", base_url=None, ack_at=None)
    spec = specs.chatbot(name, models={"default": specs.tiered_slot(
        tiers={"low": "qwen2.5:0.5b", "medium": medium, "high": high})},
        tiering={"objective": {"max_cost_per_turn_usd": ceiling}} if ceiling else None)
    if not ceiling:
        spec.pop("tiering")
    if budgets:
        spec["budgets"] = budgets
    return make_hosted(session, spec)


async def test_an_expensive_tier_is_stepped_down(session, session_factory):
    # gpt-4o at 512 expected completion tokens is ~$0.0051 - above a $0.002 ceiling; medium is local ($0)
    agent = _cloud_tiers(session, 0.002)
    gw = FakeGateway([Reply("a", model="ollama_chat/qwen3:8b")])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.9)
    assert result.status == "ok" and gw.requests[0]["model"] == "cost-bot__default__medium"
    [choice] = _run(session_factory, result.run_id).tier_choices
    assert (choice["selected"], choice["used"], choice["stepdown_reason"]) == ("high", "medium", "cost_ceiling")
    span = _run(session_factory, result.run_id).spans[0]
    assert span["harness"]["harness.tier.stepdown_reason"] == "cost_ceiling"


async def test_a_tier_within_the_ceiling_is_not_stepped_down(session, session_factory):
    agent = _cloud_tiers(session, 0.05)
    gw = FakeGateway([Reply("a", model="gpt-4o")])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.9)
    assert gw.requests[0]["model"] == "cost-bot__default__high"
    assert _run(session_factory, result.run_id).tier_choices[0]["stepdown_reason"] is None


async def test_nothing_fits_the_ceiling(session, session_factory):
    repo.create_provider(session, kind="openai", name="openai-main", key_env="K", base_url=None, ack_at=None)
    every_tier_cloud = {t: "@openai-main/gpt-4o" for t in ("low", "medium", "high")}  # ~$0.005 each at 512 tokens
    agent = make_hosted(session, specs.chatbot("cost-bot", models={"default": specs.tiered_slot(tiers=every_tier_cloud)},
                                               tiering={"objective": {"max_cost_per_turn_usd": 0.0001}}))
    gw = FakeGateway([])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.9)
    assert result.status == "budget_exceeded" and gw.requests == []
    assert "per-turn tier cost ceiling" in result.error


async def test_the_post_call_cost_budget_still_ends_an_underestimated_turn(session, session_factory):
    # an unpriced cloud tier is estimated as unknown (never stepped down) but its measured cost still counts
    agent = _cloud_tiers(session, 0.01, high="@openai-main/some-deployment", max_cost_usd=0.01)
    gw = FakeGateway([Reply("a", model="gpt-4o", prompt_tokens=100000, completion_tokens=1000)])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.9)
    assert gw.requests[0]["model"] == "cost-bot__default__high"
    assert result.status == "budget_exceeded" and "max_cost_usd" in result.error


async def test_the_ceiling_estimate_uses_recorded_history(session, session_factory):
    agent = _cloud_tiers(session, 0.01, high="@openai-main/my-alias")
    with session_factory() as s:
        for i in range(25):  # history: the alias is really gpt-4o with ~2000 completion tokens (~$0.02/call)
            s.add(HarnessRun(id=f"h{i:02d}", agent_id=agent.id, spec_hash="h", traffic="live", turn_external_id=f"t{i}",
                             session_external_id="s", status="ok",
                             tier_choices=[{"slot": "default", "selected": "high", "used": "high", "model": "gpt-4o",
                                            "completion_tokens": 2000, "prompt_tokens": 10}]))
        s.commit()
    gw = FakeGateway([Reply("a")])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.9)
    assert gw.requests[0]["model"] == "cost-bot__default__medium"
    assert _run(session_factory, result.run_id).tier_choices[0]["stepdown_reason"] == "cost_ceiling"


# ------------------------------------------------------------------ 4.3 forced tiers
async def test_a_forced_tier_in_test_traffic(session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    gw = FakeGateway([Reply("a")])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", traffic="test", force_tier="high", difficulty=0.1)
    assert gw.requests[0]["model"] == "tiered-bot__default__high"
    assert _run(session_factory, result.run_id).tier_choices[0]["source"] == "forced"


async def test_a_forced_difficulty_in_test_traffic(session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    gw = FakeGateway([Reply("a")])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", traffic="test", force_difficulty=0.1)
    assert gw.requests[0]["model"] == "tiered-bot__default__low"
    assert _run(session_factory, result.run_id).difficulty_source == "forced"


async def test_live_traffic_cannot_force_a_tier(session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    gw = FakeGateway([])
    for kw in ({"force_tier": "high"}, {"force_difficulty": 0.5}):
        with pytest.raises(InvokeRejected) as exc:
            await runtime(session_factory, gw).invoke(agent.id, "q", **kw)
        assert exc.value.code == "forced_tier_live"
    assert gw.requests == []


def test_forced_tiers_through_the_api(session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    staged = AgentSpec.model_validate(specs.tiered_chatbot(description="v2"))
    session.add(AgentSpecRevision(agent_id=agent.id, number=2, spec=staged.normalized(),
                                  spec_hash=content_hash(staged.normalized()), status="staged"))
    session.commit()
    gw = FakeGateway(lambda b: Reply(f"from {b['model']}"))
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_gateway_transport=gw.transport, harness_classifier_transport=classifier_transport({}))
    with TestClient(app) as c:
        r = c.post(f"/api/harness/agents/{agent.id}/invoke", json={"input": "q", "force_tier": "high"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "forced_tier_live"
        r = c.post(f"/api/harness/agents/{agent.id}/invoke", json={"input": "q", "mode": "test", "force_tier": "high"})
        assert r.status_code == 200 and r.json()["output"] == "from tiered-bot__default__high"
        r = c.post(f"/api/harness/agents/{agent.id}/invoke", json={"input": "q", "mode": "test", "force_tier": "huge"})
        assert r.status_code == 422
        run = c.get(f"/api/harness/agents/{agent.id}/runs").json()[0]
        assert run["tier_choices"][0]["source"] == "forced"
    assert len(gw.requests) == 1


# ------------------------------------------------------------------ 4.4 candidate tier groups
async def test_a_staged_tiered_revision_calls_candidate_groups(session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    changed = AgentSpec.model_validate(specs.chatbot("tiered-bot", models={"default": specs.tiered_slot(
        tiers={**specs.TIERS_3, "high": "qwen3:14b"})}))
    session.add(AgentSpecRevision(agent_id=agent.id, number=2, spec=changed.normalized(),
                                  spec_hash=content_hash(changed.normalized()), status="staged"))
    session.commit()
    gw = FakeGateway(lambda b: Reply("a"))
    rt = runtime(session_factory, gw)
    await rt.invoke(agent.id, "q", mode="test", force_tier="high")
    await rt.invoke(agent.id, "q", mode="test", force_tier="low")
    assert [r["model"] for r in gw.requests] == ["tiered-bot__candidate__default__high", "tiered-bot__default__low"]


# ------------------------------------------------------------------ 5.2 recording
async def test_a_tiered_call_is_fully_described(session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    gw = FakeGateway([Reply("a", model="ollama_chat/qwen3:8b")])
    result = await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.5)
    run = _run(session_factory, result.run_id)
    assert run.spans[0]["harness"] == {
        "harness.tier.slot": "default", "harness.tier.selected": "medium", "harness.tier.used": "medium",
        "harness.tier.difficulty": 0.5, "harness.tier.difficulty_source": "router",
    }
    [choice] = run.tier_choices
    assert {k: choice[k] for k in ("slot", "selected", "used", "difficulty", "source", "model")} == {
        "slot": "default", "selected": "medium", "used": "medium", "difficulty": 0.5, "source": "router",
        "model": "ollama_chat/qwen3:8b"}
    with session_factory() as s:
        from app.models import AgentTurn

        assert s.get(AgentTurn, result.turn_id).models == ["ollama_chat/qwen3:8b"]


async def test_tier_attributes_reach_the_otel_span(session, session_factory):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    agent = make_hosted(session, specs.tiered_chatbot())
    gw = FakeGateway([Reply("a")])
    await runtime(session_factory, gw, tracer_provider=provider).invoke(agent.id, "q", difficulty=0.9)
    chat = [s for s in exporter.get_finished_spans() if s.attributes.get("gen_ai.operation.name") == "chat"][0]
    assert chat.attributes["harness.tier.used"] == "high" and chat.attributes["harness.tier.difficulty"] == 0.9


async def test_untiered_turn_events_are_unchanged(session, session_factory):
    events = []
    agent = make_hosted(session, specs.chatbot())
    rt = runtime(session_factory, FakeGateway([Reply("Hello!")]))
    rt.event_listeners.append(lambda aid, traffic, e: events.append(e))
    await rt.invoke(agent.id, "hi")
    assert [e["type"] for e in events] == ["turn.start", "turn.end"]
    assert not any("tier" in k or "difficulty" in k for e in events for k in e)


# ------------------------------------------------------------------ 8.4 quality filtered by tier (backend half)
async def test_the_quality_summary_can_be_narrowed_to_one_tier(session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    rt = runtime(session_factory, FakeGateway(lambda b: Reply("a")))
    for d in (0.1, 0.1, 0.9):
        await rt.invoke(agent.id, "q", difficulty=d)
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory)
    with TestClient(app) as c:
        def turns(tier=None):
            return c.get(f"/api/agents/{agent.id}/summary", params={"window": "7d", **({"tier": tier} if tier else {})}
                         ).json()["turns"]["total"]

        assert (turns(), turns("low"), turns("high"), turns("medium")) == (3, 2, 1, 0)
        assert c.get(f"/api/agents/{agent.id}/summary", params={"tier": "huge"}).status_code == 422
