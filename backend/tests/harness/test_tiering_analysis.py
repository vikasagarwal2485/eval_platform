"""`add-tiered-model-routing` tasks 7.1-7.4: live observations, the recommendation (floor within the hard ceiling,
floor-unmet findings, smoothing, thresholds), applying it as a draft revision, and the tiering routes (spec
`agent-harness-tier-learning`; design.md D8-D10, D12)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import repo
from app.harness.spec import TieredSlot
from app.harness.tiering.analysis import MIN_LIVE_OBSERVATIONS, Objective, live_observations, recommend_slot
from app.main import create_app
from app.models import AgentSession, AgentSpecRevision, AgentTurn, HarnessRun, TurnEvaluation
from app.schemas import CaseIn, SuiteIn
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, make_hosted, runtime, settings
from tests.harness.test_tiering_sweep import _tier_of, _wait

ACTOR = {"X-Actor": "alice"}
SLOT = TieredSlot.model_validate(specs.tiered_slot())


def _cells(**by_bucket):
    """bucket index -> {tier: (score, cost)} with n=3 (enough sweep cases)."""
    return {str(b[1:]): {t: {"n": 3, "score": s, "cost": c} for t, (s, c) in tiers.items()}
            for b, tiers in by_bucket.items()}


def _rec(cells, floor=0.8, ceiling=0.02, live=None, default_difficulty=0.5):
    return recommend_slot("reasoning", SLOT, cells, live or {}, Objective(floor, ceiling), default_difficulty)


# ------------------------------------------------------------------ 7.2 the recommendation
def test_the_cheapest_passing_tier_is_chosen():
    rec, findings = _rec(_cells(b2={"low": (0.72, 0.0), "medium": (0.83, 0.0), "high": (0.91, 0.03)}))
    assert rec["buckets"][2]["choice"] == "medium" and rec["buckets"][2]["reason"] == "meets_objective"
    assert findings == []


def test_a_floor_miss_is_reported_not_hidden():
    rec, findings = _rec(_cells(b4={"low": (0.41, 0.0), "medium": (0.68, 0.0), "high": (0.89, 0.03)}))
    assert rec["buckets"][4]["choice"] == "medium" and rec["buckets"][4]["reason"] == "floor_unmet"
    [f] = findings
    assert f["type"] == "floor_unmet" and f["bucket"] == 4
    assert (f["best_tier_within_ceiling"], f["best_score_within_ceiling"]) == ("medium", 0.68)
    assert (f["tier_meeting_floor"], f["tier_meeting_floor_cost"], f["tier_meeting_floor_score"]) == ("high", 0.03, 0.89)
    assert f["quality_floor"] == 0.8 and f["ceiling"] == 0.02


def test_the_ceiling_is_never_exceeded_by_a_recommendation():
    rec, _ = _rec(_cells(b0={"low": (0.1, 0.0), "high": (0.99, 0.5)}), floor=0.0)
    assert rec["buckets"][0]["choice"] == "low"


def test_no_floor_picks_the_cheapest_within_the_ceiling_and_no_ceiling_the_cheapest_meeting_the_floor():
    cells = _cells(b2={"low": (0.5, 0.0), "medium": (0.85, 0.001), "high": (0.95, 0.03)})
    assert _rec(cells, floor=None)[0]["buckets"][2]["choice"] == "low"
    assert _rec(cells, ceiling=None)[0]["buckets"][2]["choice"] == "medium"


def test_choices_are_smoothed_so_tiers_never_go_down_with_difficulty():
    cells = _cells(b0={"low": (0.9, 0.0)}, b1={"low": (0.5, 0.0), "medium": (0.9, 0.0)},
                   b2={"low": (0.85, 0.0), "medium": (0.9, 0.0)}, b3={"medium": (0.9, 0.0)},
                   b4={"medium": (0.5, 0.0), "high": (0.9, 0.01)})
    rec, _ = _rec(cells)
    assert [b["choice"] for b in rec["buckets"]] == ["low", "medium", "medium", "medium", "high"]
    assert rec["buckets"][2].get("smoothed") is True  # low would have sufficed, raised to medium
    assert rec["thresholds"] == [0.2, 0.8] and rec["default"] == "medium"
    assert rec["current"] == {"thresholds": [0.35, 0.75], "default": "medium"}


def test_insufficient_buckets_inherit_and_unused_tiers_get_threshold_1():
    cells = _cells(b1={"low": (0.9, 0.0)})
    cells["3"] = {"high": {"n": 2, "score": 1.0, "cost": 0.0}}  # below MIN_SWEEP_CASES
    rec, findings = _rec(cells, default_difficulty=0.9)
    assert [b["choice"] for b in rec["buckets"]] == ["low"] * 5
    assert rec["buckets"][0].get("inherited") and rec["buckets"][3]["reason"] == "insufficient"
    assert rec["thresholds"] == [1.0, 1.0] and rec["default"] == "low" and findings == []


def test_a_slot_with_no_data_gets_no_recommendation():
    rec, [f] = _rec({})
    assert rec["thresholds"] is None and f["type"] == "insufficient"


def test_a_lowest_bucket_choosing_a_higher_tier_keeps_thresholds_positive():
    rec, _ = _rec(_cells(b0={"low": (0.1, 0.0), "medium": (0.9, 0.0)}))
    assert rec["thresholds"][0] == 0.01 and rec["thresholds"][1] == 1.0


def test_live_cost_replaces_sweep_cost_once_sufficient():
    cells = _cells(b2={"low": (0.7, 0.0), "medium": (0.85, 0.001), "high": (0.95, 0.001)})
    live = {"tier_cost": {"medium": {"n": MIN_LIVE_OBSERVATIONS, "cost": 0.05}}}
    rec, _ = _rec(cells, live=live)
    assert rec["buckets"][2]["choice"] == "high"  # medium's measured live cost is above the ceiling
    thin = {"tier_cost": {"medium": {"n": MIN_LIVE_OBSERVATIONS - 1, "cost": 0.05}}}
    assert _rec(cells, live=thin)[0]["buckets"][2]["choice"] == "medium"


# ------------------------------------------------------------------ 7.1 live observations
def _live_turn(session, agent, i, *, tier, difficulty, score, cost=0.0):
    sess = session.scalar(select(AgentSession).where(AgentSession.agent_id == agent.id))
    if sess is None:
        sess = AgentSession(agent_id=agent.id, external_id="live")
        session.add(sess)
        session.flush()
    turn = AgentTurn(agent_id=agent.id, session_id=sess.id, external_id=f"turn-{i}", status="ok")
    session.add(turn)
    session.flush()
    session.add(TurnEvaluation(turn_id=turn.id, status="done", value=score))
    session.add(HarnessRun(id=f"run-{i:03d}", agent_id=agent.id, spec_hash="h", traffic="live",
                           turn_external_id=f"turn-{i}", session_external_id="live", status="ok",
                           usage={"cost": cost}, difficulty=difficulty, difficulty_source="router",
                           tier_choices=[{"slot": "default", "selected": tier, "used": tier}]))


def test_a_thinly_observed_cell_is_insufficient_and_produces_no_finding(session):
    from app.harness.spec import AgentSpec

    agent = make_hosted(session, specs.tiered_chatbot())
    for i in range(3):
        _live_turn(session, agent, i, tier="high", difficulty=0.9, score=0.1)
    session.commit()
    spec = AgentSpec.model_validate(specs.tiered_chatbot())
    live = live_observations(session, agent.id, spec)["slots"]["default"]
    assert live["cells"]["4"]["high"] == {"n": 3, "score": 0.1, "cost": 0.0, "sufficient": False}
    rec, findings = recommend_slot("default", spec.models["default"], _cells(b4={"high": (0.9, 0.0)}), live,
                                   Objective(0.8, None), 0.9)
    assert not [f for f in findings if f["type"] == "live_divergence"]


def test_live_quality_below_the_floor_is_flagged(session):
    from app.harness.spec import AgentSpec

    agent = make_hosted(session, specs.tiered_chatbot())
    for i in range(40):
        _live_turn(session, agent, i, tier="medium", difficulty=0.5, score=0.66)
    session.commit()
    spec = AgentSpec.model_validate(specs.tiered_chatbot())
    live = live_observations(session, agent.id, spec)["slots"]["default"]
    rec, findings = recommend_slot("default", spec.models["default"],
                                   _cells(b2={"low": (0.5, 0.0), "medium": (0.85, 0.0)}), live, Objective(0.8, None), 0.5)
    assert rec["buckets"][2]["choice"] == "medium"  # live data never changes the recommendation
    [f] = [f for f in findings if f["type"] == "live_divergence"]
    assert (f["tier"], f["live_score"], f["observations"], f["quality_floor"]) == ("medium", 0.66, 40, 0.8)


# ------------------------------------------------------------------ 7.3 / 7.4 end to end through the API
ANSWERS = {"low": "Final answer: 5", "medium": "Final answer: 4", "high": "Final answer: 4"}


@pytest.fixture
def chat():
    return FakeGateway(lambda b: Reply(ANSWERS.get(_tier_of(b["model"]), "ok"), model="ollama_chat/x"))


@pytest.fixture
def client(session_factory, chat):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_gateway_transport=chat.transport, harness_classifier_transport=classifier_transport({}))

    async def judge(*_):
        return None

    app.state.tier_judge = judge
    with TestClient(app) as c:
        yield c


def _flow(client, session, session_factory, floor=0.8):
    agent = make_hosted(session, specs.tiered_chatbot(tiering={"objective": {"quality_floor": floor}}))
    with session_factory() as s:
        cases = [CaseIn(category="reasoning", prompt=f"2+2 #{i}", expected="4", tags=[f"difficulty:{d}"])
                 for i, d in enumerate([0.1, 0.15, 0.12, 0.5, 0.55, 0.45, 0.9, 0.95, 0.85])]
        repo.create_suite(s, SuiteIn(name="tier-suite", cases=cases))
        s.commit()
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/sweeps", headers=ACTOR,
                    json={"revision": 1, "suite": "tier-suite", "confirm_budget_usd": 0})
    sweep = _wait(client, agent.id, r.json()["id"])
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/analyses", headers=ACTOR, json={"sweep_id": sweep["id"]})
    assert r.status_code == 201, r.text
    return agent, r.json()


def test_analysis_then_apply_creates_a_draft_only(client, session, session_factory, chat):
    agent, analysis = _flow(client, session, session_factory)
    rec = analysis["recommendations"]["default"]
    # low fails everything, medium passes everything at $0 -> medium everywhere
    assert [b["choice"] for b in rec["buckets"] if b["reason"] == "meets_objective"] == ["medium"] * 3
    assert rec["thresholds"] == [0.01, 1.0] and rec["default"] == "medium"
    assert analysis["objective"] == {"quality_floor": 0.8, "max_cost_per_turn_usd": None}

    r = client.post(f"/api/harness/agents/{agent.id}/tiering/analyses/{analysis['id']}/apply", headers=ACTOR)
    assert r.status_code == 201, r.text
    assert r.json()["revision"]["number"] == 2 and r.json()["revision"]["status"] == "draft" and r.json()["created"]
    with session_factory() as s:
        revs = {rv.number: rv for rv in s.scalars(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id))}
        assert revs[1].status == "active" and revs[2].status == "draft"
        assert revs[2].note == f"tiering analysis {analysis['id']}"
        new, old = revs[2].spec, revs[1].spec
        assert new["models"]["default"]["thresholds"] == [0.01, 1.0]
        assert {k: v for k, v in new.items() if k != "models"} == {k: v for k, v in old.items() if k != "models"}
        assert new["models"]["default"]["tiers"] == old["models"]["default"]["tiers"]
    audit = client.get("/api/harness/audit").json()
    assert audit[0]["action"] == "tiering.apply" and audit[0]["details"]["analysis"] == analysis["id"]
    assert client.get(f"/api/harness/agents/{agent.id}/tiering/analyses/{analysis['id']}").json()["applied_revision"] == 2


async def test_live_behaviour_changes_only_on_promotion(client, session, session_factory, chat):
    agent, analysis = _flow(client, session, session_factory)
    client.post(f"/api/harness/agents/{agent.id}/tiering/analyses/{analysis['id']}/apply", headers=ACTOR)
    chat.requests.clear()
    gw = FakeGateway([Reply("x")])
    await runtime(session_factory, gw).invoke(agent.id, "q", difficulty=0.1)
    assert gw.requests[0]["model"] == "tiered-bot__default__low"  # still revision 1's thresholds [0.35, 0.75]


def test_tiering_route_errors(client, session, session_factory):
    agent = make_hosted(session, specs.tiered_chatbot())
    base = f"/api/harness/agents/{agent.id}/tiering"
    assert client.get(f"{base}/sweeps/999").status_code == 404
    assert client.get(f"{base}/analyses/999").status_code == 404
    assert client.post(f"{base}/analyses", json={"sweep_id": 999}).status_code == 404
    assert client.post(f"{base}/analyses/999/apply").status_code == 404
    assert client.post(f"{base}/sweeps", json={"revision": 1, "suite": "x"}).status_code == 422  # budget required
    assert client.get(f"{base}/sweeps").json() == [] and client.get(f"{base}/analyses").json() == []
    assert client.get("/api/harness/agents/999/tiering/sweeps").status_code == 404


def test_an_unfinished_sweep_cannot_be_analysed(client, session, session_factory):
    from app.models import HarnessTierSweep

    agent = make_hosted(session, specs.tiered_chatbot())
    row = HarnessTierSweep(agent_id=agent.id, revision_number=1, status="running", budget_usd=0, estimate={})
    session.add(row)
    session.commit()
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/analyses", json={"sweep_id": row.id})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "sweep_not_finished"


def test_an_analysis_with_no_recommendation_cannot_be_applied(client, session, session_factory):
    from app.models import HarnessTierAnalysis

    agent = make_hosted(session, specs.tiered_chatbot())
    row = HarnessTierAnalysis(agent_id=agent.id, source_revision=1,
                              recommendations={"default": {"thresholds": None, "default": None}})
    session.add(row)
    session.commit()
    r = client.post(f"/api/harness/agents/{agent.id}/tiering/analyses/{row.id}/apply")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_recommendation"
