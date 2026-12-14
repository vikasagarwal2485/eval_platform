"""`add-tiered-model-routing` tasks 6.1-6.4: tier sweep estimates, the sweep job, hybrid scoring and per-case
difficulty (spec `agent-harness-tier-learning`, "A tier sweep measures every tier on the same inputs"; design.md D7)."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import repo
from app.harness.catalog.prompts import ROUTE_TOOL
from app.main import create_app
from app.models import AgentSpecRevision, AgentTurn, HarnessRun, HarnessTierSweepCase, TurnEvaluation
from app.schemas import CaseIn, SuiteIn
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, make_hosted, settings, tool_call

ACTOR = {"X-Actor": "alice"}
TOPIC = {"ag_news": {"label": "Sci/Tech", "confidence": 0.81}, "spam": {"label": "ham", "confidence": 0.93}}
ANSWERS = {"low": "Final answer: 5", "medium": "Final answer: 4", "high": "Final answer: 4"}


def _tier_of(group: str) -> str | None:
    for tier in ("low", "medium", "high"):
        if group.endswith(f"__{tier}"):
            return tier
    return None


def _reply(body):
    group = body["model"]
    if group.endswith("__routing"):
        return Reply("", model="ollama_chat/qwen3:8b", tool_calls=[tool_call(
            ROUTE_TOOL, {"intent": "reasoning", "difficulty": 0.7, "confidence": {"intent": 0.9, "difficulty": 0.9}})])
    if group.endswith("__rater"):
        return Reply("0.4", model="ollama_chat/qwen2.5:0.5b")
    tier = _tier_of(group)
    return Reply(ANSWERS.get(tier, "ok"), model=f"ollama_chat/{tier}")


@pytest.fixture
def chat():
    return FakeGateway(_reply)


@pytest.fixture
def judged():
    return []


@pytest.fixture
def client(session_factory, chat, judged):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_gateway_transport=chat.transport,
                     harness_classifier_transport=classifier_transport(TOPIC))

    async def judge(agent_id, prompt, output, models):
        judged.append((prompt, output, models))
        return None if "unjudgeable" in prompt else 0.7

    app.state.tier_judge = judge
    with TestClient(app) as c:
        yield c


def _suite(session_factory, cases, name="tier-suite"):
    with session_factory() as s:
        repo.create_suite(s, SuiteIn(name=name, cases=cases))
        s.commit()


def _reasoning_cases(n, difficulty=0.3):
    return [CaseIn(category="reasoning", prompt=f"What is 2+2? (#{i})", expected="4", tags=[f"difficulty:{difficulty}"])
            for i in range(n)]


def _wait(client, aid, sid, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        out = client.get(f"/api/harness/agents/{aid}/tiering/sweeps/{sid}").json()
        if out["status"] in ("done", "stopped", "error"):
            return out
        time.sleep(0.05)
    raise AssertionError(f"sweep {sid} did not finish: {out}")


def _sweep(client, aid, budget=0.0, **body):
    r = client.post(f"/api/harness/agents/{aid}/tiering/sweeps", headers=ACTOR,
                    json={"revision": 1, "suite": "tier-suite", "confirm_budget_usd": budget, **body})
    assert r.status_code == 202, r.text
    return _wait(client, aid, r.json()["id"])


# ------------------------------------------------------------------ 6.1 estimate
def test_the_estimate_reports_calls_and_cost_per_tier_without_running(client, session, session_factory, chat):
    agent = make_hosted(session, specs.tiered_chatbot())
    _suite(session_factory, _reasoning_cases(4))
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/estimate", json={"revision": 1, "suite": "tier-suite"})
    assert r.status_code == 200, r.text
    est = r.json()
    assert set(est["tiers"]) == {"low", "medium", "high"}
    assert est["tiers"]["high"] == {"runs": 4, "calls": 4, "cost_usd": 0.0, "unpriced": []}
    assert est["runs"] == 12 and est["total_cost_usd"] == 0.0 and est["difficulty_source"] == "case_config"
    assert chat.requests == []
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(HarnessRun)) == 0


def test_a_cloud_tier_is_priced_and_its_estimate_must_be_confirmed(client, session, session_factory, chat):
    repo.create_provider(session, kind="openai", name="openai-main", key_env="K", base_url=None, ack_at=None)
    slot = specs.tiered_slot(tiers={"low": "qwen2.5:0.5b", "medium": "qwen3:8b", "high": "@openai-main/gpt-4o"})
    agent = make_hosted(session, specs.chatbot("tiered-bot", models={"default": slot}))
    _suite(session_factory, _reasoning_cases(4))
    est = client.post(f"/api/harness/agents/{agent.id}/tiering/estimate",
                      json={"revision": 1, "suite": "tier-suite"}).json()
    assert est["tiers"]["high"]["cost_usd"] > 0 and est["tiers"]["low"]["cost_usd"] == 0
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/sweeps", headers=ACTOR,
                    json={"revision": 1, "suite": "tier-suite", "confirm_budget_usd": 0})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "budget_not_confirmed"
    assert r.json()["detail"]["estimate"]["tiers"]["high"]["cost_usd"] == est["tiers"]["high"]["cost_usd"]
    assert chat.requests == []


def test_an_unpriced_cloud_tier_is_reported(client, session, session_factory):
    repo.create_provider(session, kind="openai", name="openai-main", key_env="K", base_url=None, ack_at=None)
    slot = specs.tiered_slot(tiers={"low": "qwen2.5:0.5b", "high": "@openai-main/my-deployment"}, thresholds=[0.5])
    agent = make_hosted(session, specs.chatbot("tiered-bot", models={"default": slot}))
    _suite(session_factory, _reasoning_cases(2))
    est = client.post(f"/api/harness/agents/{agent.id}/tiering/estimate",
                      json={"revision": 1, "suite": "tier-suite"}).json()
    assert est["unpriced"] == ["default__high"]


@pytest.mark.parametrize("body,code,status", [
    ({"revision": 1, "suite": "nope"}, "unknown_suite", 422),
    ({"revision": 9, "suite": "tier-suite"}, None, 404),
])
def test_estimate_errors(client, session, session_factory, body, code, status):
    agent = make_hosted(session, specs.tiered_chatbot())
    _suite(session_factory, _reasoning_cases(1))
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/estimate", json=body)
    assert r.status_code == status
    if code:
        assert r.json()["detail"]["code"] == code


def test_an_untiered_revision_cannot_be_swept(client, session, session_factory):
    agent = make_hosted(session, specs.chatbot())
    _suite(session_factory, _reasoning_cases(1))
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/estimate", json={"revision": 1, "suite": "tier-suite"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "not_tiered"


# ------------------------------------------------------------------ 6.2 the sweep job
def test_a_sweep_over_three_tiers(client, session, session_factory, chat):
    agent = make_hosted(session, specs.tiered_chatbot())
    _suite(session_factory, _reasoning_cases(20))
    out = _sweep(client, agent.id)
    assert out["status"] == "done" and (out["total"], out["completed"]) == (60, 60)
    cases = out["cases"]
    assert len(cases) == 60 and {c["tier"] for c in cases} == {"low", "medium", "high"}
    by_tier = {t: [c["score"] for c in cases if c["tier"] == t] for t in ("low", "medium", "high")}
    assert set(by_tier["low"]) == {0.0} and set(by_tier["medium"]) == {1.0} and set(by_tier["high"]) == {1.0}
    assert all(c["method"] == "deterministic" and c["difficulty"] == 0.3 for c in cases)
    groups = [r["model"] for r in chat.requests]
    assert groups.count("tiered-bot__default__high") == 20
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(AgentTurn)) == 0  # never live traffic
        assert s.scalar(select(func.count()).select_from(TurnEvaluation)) == 0
        runs = list(s.scalars(select(HarnessRun)))
        assert len(runs) == 60 and {r.traffic for r in runs} == {"sweep"}
        assert all(r.tier_choices[0]["source"] == "forced" for r in runs)
        revs = list(s.scalars(select(AgentSpecRevision)))
        assert [(r.number, r.status) for r in revs] == [(1, "active")]
    assert client.get(f"/api/agents/{agent.id}/turns").json() == []
    audit = client.get("/api/harness/audit").json()
    assert audit[0]["action"] == "tiering.sweep" and audit[0]["actor"] == "alice"


def test_a_staged_revision_is_swept_on_its_candidate_groups(client, session, session_factory, chat):
    from app.harness.hashing import content_hash
    from app.harness.spec import AgentSpec

    agent = make_hosted(session, specs.tiered_chatbot())
    staged = AgentSpec.model_validate(specs.chatbot("tiered-bot", models={"default": specs.tiered_slot(
        tiers={**specs.TIERS_3, "high": "qwen3:14b"})}))
    session.add(AgentSpecRevision(agent_id=agent.id, number=2, spec=staged.normalized(),
                                  spec_hash=content_hash(staged.normalized()), status="staged"))
    session.commit()
    _suite(session_factory, _reasoning_cases(1))
    out = _sweep(client, agent.id, revision=2)
    assert out["status"] == "done" and out["revision"] == 2
    assert "tiered-bot__candidate__default__high" in [r["model"] for r in chat.requests]


def test_a_draft_revision_cannot_be_swept(client, session, session_factory):
    from app.harness.hashing import content_hash
    from app.harness.spec import AgentSpec

    agent = make_hosted(session, specs.tiered_chatbot())
    draft = AgentSpec.model_validate(specs.tiered_chatbot(description="d"))
    session.add(AgentSpecRevision(agent_id=agent.id, number=2, spec=draft.normalized(),
                                  spec_hash=content_hash(draft.normalized()), status="draft"))
    session.commit()
    _suite(session_factory, _reasoning_cases(1))
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/estimate", json={"revision": 2, "suite": "tier-suite"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "invalid_state"


def test_spending_the_confirmed_budget_stops_the_sweep(client, session, session_factory, chat):
    repo.create_provider(session, kind="openai", name="openai-main", key_env="K", base_url=None, ack_at=None)
    slot = specs.tiered_slot(tiers={"low": "@openai-main/gpt-4o", "high": "@openai-main/gpt-4o"}, thresholds=[0.5])
    agent = make_hosted(session, specs.chatbot("tiered-bot", models={"default": slot}))
    _suite(session_factory, _reasoning_cases(5))
    est = client.post(f"/api/harness/agents/{agent.id}/tiering/estimate",
                      json={"revision": 1, "suite": "tier-suite"}).json()
    # the real calls cost far more than estimated (gpt-4o reported with big token counts)
    chat.script = lambda b: Reply("Final answer: 4", model="gpt-4o", prompt_tokens=20000, completion_tokens=2000)
    out = _sweep(client, agent.id, budget=est["total_cost_usd"] + 0.001)
    assert out["status"] == "stopped" and "budget" in out["error"]
    assert out["completed"] < 10 and out["spent_usd"] >= out["budget_usd"]


# ------------------------------------------------------------------ 6.3 hybrid scoring
def test_a_mixed_suite_records_both_methods(client, session, session_factory, judged):
    agent = make_hosted(session, specs.tiered_chatbot())
    _suite(session_factory, [
        CaseIn(category="reasoning", prompt="What is 2+2?", expected="4", tags=["difficulty:0.2"]),
        CaseIn(category="generation", prompt="Write a haiku", tags=["difficulty:0.6"]),
        CaseIn(category="generation", prompt="unjudgeable request", tags=["difficulty:0.6"]),
    ])
    out = _sweep(client, agent.id)
    methods = {(c["case_id"], c["method"]) for c in out["cases"]}
    by_method = {}
    for c in out["cases"]:
        by_method.setdefault(c["method"], set()).add(c["score"])
    assert by_method == {"deterministic": {0.0, 1.0}, "judge": {0.7}, "unscored": {None}}
    assert len(methods) == 3
    assert {p for p, _, _ in judged} == {"Write a haiku", "unjudgeable request"}
    assert all(models == [f"ollama_chat/{t}"] for (_p, _o, models), t in zip(
        judged, ["low", "medium", "high"] * 2, strict=False))


# ------------------------------------------------------------------ 6.4 difficulty per case
def test_case_tags_give_the_difficulty(client, session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    _suite(session_factory, _reasoning_cases(1, difficulty=0.85))
    out = _sweep(client, agent.id)
    assert {(c["difficulty"], c["difficulty_source"]) for c in out["cases"]} == {(0.85, "case_config")}


def test_a_router_rates_cases_with_its_routing_call_only(client, session, session_factory, chat):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    agent = make_hosted(session, specs.tiered_chatbot())
    make_hosted(session, specs.reference("reasoning"))
    make_hosted(session, specs.catalog_router("classifier-router-agent-hosted",
                                              targets=["tiered-bot", "reasoning-agent-hosted"]))
    _suite(session_factory, [CaseIn(category="reasoning", prompt="2+2?", expected="4")])
    out = _sweep(client, agent.id)
    assert {(c["difficulty"], c["difficulty_source"]) for c in out["cases"]} == {(0.7, "router")}
    groups = [r["model"] for r in chat.requests]
    assert groups.count("classifier-router-agent-hosted__routing") == 1  # rated once, not per tier
    with session_factory() as s:
        router_runs = list(s.scalars(select(HarnessRun).where(HarnessRun.agent_id != agent.id)))
        assert len(router_runs) == 1 and router_runs[0].traffic == "sweep"
        assert not list(s.scalars(select(HarnessRun).where(HarnessRun.parent_run_id.is_not(None))))  # no hand-off


def test_the_agents_estimator_rates_cases(client, session, session_factory):
    spec = specs.tiered_chatbot(tiering={"estimator": {"model": "rater"}})
    spec["models"]["rater"] = "qwen2.5:0.5b"
    agent = make_hosted(session, spec)
    _suite(session_factory, [CaseIn(category="reasoning", prompt="2+2?", expected="4")])
    out = _sweep(client, agent.id)
    assert {(c["difficulty"], c["difficulty_source"]) for c in out["cases"]} == {(0.4, "estimator")}


def test_a_sweep_without_any_difficulty_source_is_rejected(client, session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    _suite(session_factory, [CaseIn(category="reasoning", prompt="2+2?", expected="4")])
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/sweeps", headers=ACTOR,
                    json={"revision": 1, "suite": "tier-suite", "confirm_budget_usd": 0})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "no_difficulty_source"
    assert "difficulty" in r.json()["detail"]["message"] and "tiering.estimator" in r.json()["detail"]["message"]
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(HarnessTierSweepCase)) == 0


async def test_the_sweep_judge_never_lets_a_model_judge_its_own_output(session, session_factory):
    """`make_judge` applies the live evaluator rules: `@ollama-main/gemma4:e4b` is the model that wrote the output."""
    from app.harness.tiering.sweep import make_judge

    repo.create_provider(session, kind="ollama", name="ollama-main", key_env=None, base_url=None, ack_at=None)
    agent = make_hosted(session, specs.tiered_chatbot())
    agent.eval_config = {**agent.eval_config, "evaluators": ["@ollama-main/gemma4:e4b"]}
    session.commit()
    judge = make_judge(session_factory, router=None)  # never reached: no evaluator is eligible
    assert await judge(agent.id, "q", "a", ["ollama_chat/gemma4:e4b"]) is None
