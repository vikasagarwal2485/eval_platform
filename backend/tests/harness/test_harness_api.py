"""`add-config-first-agent-harness` groups 6.1, 7, 8 and 9: the `/api/harness` surface end to end against a fake
gateway (admin endpoints via `tests/test_gateway_sync`'s mock, chat completions via `FakeGateway`)."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import repo
from app.harness.catalog.prompts import ROUTE_TOOL
from app.main import create_app
from app.models import AgentSpecRevision, AgentTurn, HarnessRun, TurnEvaluation
from app.schemas import CaseIn, SuiteIn
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, settings, tool_call
from tests.test_gateway_sync import _MockGateway, _patch_gateway

ACTOR = {"X-Actor": "alice"}


@pytest.fixture
def admin(monkeypatch):
    gw = _MockGateway()
    _patch_gateway(monkeypatch, gw)
    return gw


@pytest.fixture
def chat():
    return FakeGateway(lambda body: Reply(f"answer from {body['model']}", model="ollama_chat/qwen3:8b"))


@pytest.fixture
def client(session_factory, admin, chat):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_gateway_transport=chat.transport,
                     harness_classifier_transport=classifier_transport({"ag_news": {"label": "Sci/Tech", "confidence": 0.9}}))
    with TestClient(app) as c:
        yield c


def _register(client, spec, **kw):
    r = client.post("/api/harness/agents", json={"spec": spec, **kw}, headers=ACTOR)
    assert r.status_code == 201, r.text
    return r.json()


def _groups(admin) -> set[str]:
    return {m["model_name"] for m in admin.db_models.values()}


def _minted(admin) -> list[list[str]]:
    return [body["models"] for method, path, body in admin.calls if path == "/key/generate"]


def _new_revision(client, agent_id, spec, note=None):
    r = client.post(f"/api/harness/agents/{agent_id}/revisions", json={"spec": spec, "note": note}, headers=ACTOR)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _wait_gate(client, agent_id, number, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        gate = client.get(f"/api/harness/agents/{agent_id}/revisions/{number}/gate").json()["gate"]
        if gate and gate.get("status") in ("passed", "failed", "error"):
            return gate
        time.sleep(0.05)
    raise AssertionError(f"gate did not finish: {gate}")


# ------------------------------------------------------------------ 9.1 schema and validate
def test_schema_route(client):
    schema = client.get("/api/harness/schema/agent-spec.v1.json").json()
    assert schema["properties"]["apiVersion"]["const"] == "harness/v1"


def test_validate_route_reports_every_error_with_its_path(client):
    bad = specs.chatbot(polices=[], instructions={"skills": ["ghost"]})
    body = client.post("/api/harness/validate", json={"spec": bad}).json()
    assert body["ok"] is False and body["errors"][0]["path"] == "polices"
    good = client.post("/api/harness/validate", json={"spec": json.dumps(specs.chatbot())}).json()
    assert good["ok"] is True and len(good["spec_hash"]) == 64


# ------------------------------------------------------------------ 7.1 registration
def test_registering_from_a_spec(client, admin):
    spec = specs.reference("reasoning")
    out = _register(client, spec)
    assert (out["kind"], out["runtime"]) == ("reasoning", "hosted")
    assert out["declared_models"] == spec["models"]
    assert out["active_revision"]["number"] == 1 and out["active_revision"]["status"] == "active"
    assert out["token"] and out["playground_gateway_key_configured"] is True
    assert _groups(admin) == {"reasoning-agent-hosted__classification", "reasoning-agent-hosted__reasoning",
                              "reasoning-agent-hosted__generation"}
    assert sorted(_minted(admin)[-1]) == sorted(_groups(admin))
    assert out["gateway_key_mint"]["status"] == "ok"
    audit = client.get("/api/harness/audit", params={"target_type": "agent"}).json()
    assert audit[0]["action"] == "agent.register_hosted" and audit[0]["actor"] == "alice"


def test_an_invalid_spec_registers_nothing(client):
    bad = specs.chatbot(budgets={"max_llm_calls": 9999}, instructions={"skills": ["ghost"]})
    r = client.post("/api/harness/agents", json={"spec": bad})
    assert r.status_code == 422
    rules = {e["rule"] for e in r.json()["detail"]["errors"]}
    assert rules == {"unknown_skill", "org_budget_cap"}
    assert client.get("/api/agents").json() == []


def test_a_duplicate_name_is_a_conflict(client):
    _register(client, specs.chatbot())
    assert client.post("/api/harness/agents", json={"spec": specs.chatbot()}).status_code == 409


def test_registration_reports_a_minting_failure_without_blocking(client, admin):
    admin.fail = True
    out = _register(client, specs.chatbot())
    assert out["gateway_key_mint"]["status"] == "error"
    assert out["playground_gateway_key_configured"] is False
    r = client.post(f"/api/harness/agents/{out['id']}/invoke", json={"input": "hi"})
    assert (r.status_code, r.json()["detail"]["code"]) == (503, "no_scoped_key")


# ------------------------------------------------------------------ 7.2 direct edits rejected
def test_declared_models_and_targets_of_a_hosted_agent_cannot_be_edited_directly(client):
    out = _register(client, specs.chatbot())
    r = client.patch(f"/api/agents/{out['id']}", json={"declared_models": {"default": "gemma4:e4b"}})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "managed_by_spec"
    r = client.patch(f"/api/agents/{out['id']}", json={"eval_config": {"sample_rate": 0.5}})
    assert r.status_code == 200  # evaluation settings stay editable


def test_a_settings_form_resending_unchanged_managed_fields_can_still_save(client, admin):
    out = _register(client, specs.chatbot())
    agent = client.get(f"/api/agents/{out['id']}").json()
    calls = len(admin.calls)
    r = client.patch(f"/api/agents/{out['id']}", json={
        "kind": agent["kind"], "declared_models": agent["declared_models"], "handoff_agent_names": [],
        "eval_config": {"evaluators": ["gemma4:e4b"]}})
    assert r.status_code == 200, r.text
    assert r.json()["eval_config"]["evaluators"] == ["gemma4:e4b"] and "gateway_sync" not in r.json()
    assert len(admin.calls) == calls  # nothing changed, so nothing is re-synced
    r = client.patch(f"/api/agents/{out['id']}", json={"handoff_agent_names": ["someone"]})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "managed_by_spec"


def test_a_hosted_agent_cannot_be_made_playground_eligible(client):
    out = _register(client, specs.chatbot())
    r = client.post(f"/api/agents/{out['id']}/playground/enable", json={"flavor": "chatbot"})
    assert r.status_code == 422 and "invoke" in r.json()["detail"]["message"]


# ------------------------------------------------------------------ 9.1 invoke statuses
def test_invoke_ok_and_each_error_status(client, session_factory):
    out = _register(client, specs.chatbot())
    aid = out["id"]
    r = client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "hi"})
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["output"] == "answer from support-bot__default"
    assert client.post("/api/harness/agents/999/invoke", json={"input": "x"}).status_code == 404
    ext = client.post("/api/agents", json={"name": "ext", "kind": "chatbot", "declared_models": {"default": "m:1"}}).json()
    r = client.post(f"/api/harness/agents/{ext['id']}/invoke", json={"input": "x"})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "not_hosted")
    r = client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "x", "mode": "test"})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "no_staged_revision")
    client.post(f"/api/agents/{aid}/pause")
    r = client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "x"})
    assert (r.status_code, r.json()["detail"]["code"]) == (403, "agent_paused")
    client.post(f"/api/agents/{aid}/resume")
    assert client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "x"}).status_code == 200
    actions = [e["action"] for e in client.get("/api/harness/audit", params={"target_id": str(aid)}).json()]
    assert actions[:2] == ["agent.resume", "agent.pause"]


def test_invoke_without_a_gateway_is_503(session_factory, admin):
    app = create_app(settings(gateway_url=None), ollama=FakeOllama(), session_factory=session_factory)
    with TestClient(app) as c:
        out = c.post("/api/harness/agents", json={"spec": specs.chatbot()}).json()
        r = c.post(f"/api/harness/agents/{out['id']}/invoke", json={"input": "x"})
        assert (r.status_code, r.json()["detail"]["code"]) == (503, "gateway_not_configured")


# ------------------------------------------------------------------ 8.1 revisions
def test_revisions_are_numbered_immutable_and_an_unchanged_save_is_a_no_op(client):
    out = _register(client, specs.chatbot())
    aid = out["id"]
    same = _new_revision(client, aid, specs.chatbot())
    assert (same["created"], same["number"]) == (False, 1)
    changed = _new_revision(client, aid, specs.chatbot(description="v2"), note="tweak")
    assert (changed["created"], changed["number"], changed["status"]) == (True, 2, "draft")
    assert client.get(f"/api/harness/agents/{aid}/revisions/1").json()["spec"]["description"] == ""
    assert [r["number"] for r in client.get(f"/api/harness/agents/{aid}/revisions").json()] == [1, 2]


def test_a_profile_or_name_cannot_change_across_revisions(client):
    out = _register(client, specs.chatbot())
    r = client.post(f"/api/harness/agents/{out['id']}/revisions", json={"spec": specs.chatbot(profile="generation")})
    assert r.status_code == 422 and r.json()["detail"]["errors"][0]["rule"] == "profile_fixed"
    r = client.post(f"/api/harness/agents/{out['id']}/revisions", json={"spec": specs.chatbot(name="renamed")})
    assert r.status_code == 422 and r.json()["detail"]["errors"][0]["rule"] == "name_fixed"


# ------------------------------------------------------------------ 7.3 / 7.4 / 8.2 staging
def test_staging_a_model_change_creates_exactly_the_changed_slots_candidate_groups(client, admin, chat):
    spec = specs.reference("reasoning")
    out = _register(client, spec)
    aid = out["id"]
    draft = dict(spec, models={**spec["models"], "generation": {"model": "qwen3:8b", "fallback": "gemma4:e4b"}})
    _new_revision(client, aid, draft)
    staged = client.post(f"/api/harness/agents/{aid}/revisions/2/stage", headers=ACTOR).json()
    assert staged["status"] == "staged"
    candidates = {g for g in _groups(admin) if "__candidate__" in g}
    assert candidates == {"reasoning-agent-hosted__candidate__generation",
                          "reasoning-agent-hosted__candidate__generation__fallback"}
    assert set(_minted(admin)[-1]) >= candidates  # key re-minted to include them

    # test mode answers through the candidate group; live keeps the active model
    test = client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "2+2", "mode": "test"}).json()
    models = [r["model"] for r in chat.requests]
    assert "reasoning-agent-hosted__candidate__generation" in models
    assert test["traffic"] == "test" and test["turn_id"] is None
    chat.requests.clear()
    client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "2+2"})
    assert "reasoning-agent-hosted__generation" in [r["model"] for r in chat.requests]

    unstaged = client.post(f"/api/harness/agents/{aid}/revisions/2/unstage").json()
    assert unstaged["status"] == "draft"
    assert not {g for g in _groups(admin) if "__candidate__" in g}
    assert not any("__candidate__" in m for m in _minted(admin)[-1])


def test_staging_another_draft_replaces_the_staged_revision(client):
    out = _register(client, specs.chatbot())
    aid = out["id"]
    _new_revision(client, aid, specs.chatbot(description="a"))
    _new_revision(client, aid, specs.chatbot(description="b"))
    client.post(f"/api/harness/agents/{aid}/revisions/2/stage")
    client.post(f"/api/harness/agents/{aid}/revisions/3/stage")
    statuses = {r["number"]: r["status"] for r in client.get(f"/api/harness/agents/{aid}/revisions").json()}
    assert statuses == {1: "active", 2: "draft", 3: "staged"}


def test_test_runs_do_not_pollute_live_metrics(client, session_factory):
    out = _register(client, specs.chatbot())
    aid = out["id"]
    _new_revision(client, aid, specs.chatbot(description="v2"))
    client.post(f"/api/harness/agents/{aid}/revisions/2/stage")
    for i in range(10):
        assert client.post(f"/api/harness/agents/{aid}/invoke", json={"input": f"q{i}", "mode": "test"}).json()["status"] == "ok"
    assert client.get(f"/api/agents/{aid}/turns").json() == []
    with session_factory() as s:
        assert s.scalar(select(TurnEvaluation)) is None
        assert len(list(s.scalars(select(HarnessRun).where(HarnessRun.traffic == "test")))) == 10
    assert len(client.get(f"/api/harness/agents/{aid}/runs", params={"traffic": "test"}).json()) == 10


# ------------------------------------------------------------------ 8.4 promotion and rollback
def test_promotion_and_rolling_back_after_a_bad_release(client, admin, chat):
    spec = specs.chatbot()
    out = _register(client, spec)
    aid = out["id"]
    _new_revision(client, aid, specs.chatbot(models={"default": "gemma4:e4b"}))
    client.post(f"/api/harness/agents/{aid}/revisions/2/stage")
    promoted = client.post(f"/api/harness/agents/{aid}/revisions/2/promote", headers=ACTOR).json()
    assert promoted["status"] == "promoted"
    agent = client.get(f"/api/agents/{aid}").json()
    assert agent["declared_models"] == {"default": "gemma4:e4b"} and agent["active_revision_id"] is not None
    assert not {g for g in _groups(admin) if "__candidate__" in g}
    litellm = [m["litellm_params"]["model"] for m in admin.db_models.values() if m["model_name"] == "support-bot__default"]
    assert litellm == ["ollama_chat/gemma4:e4b"]
    revs = {r["number"]: r["status"] for r in client.get(f"/api/harness/agents/{aid}/revisions").json()}
    assert revs == {1: "retired", 2: "active"}

    back = client.post(f"/api/harness/agents/{aid}/revisions/1/rollback", headers=ACTOR).json()
    assert back["status"] == "rolled_back"
    revs = {r["number"]: r["status"] for r in client.get(f"/api/harness/agents/{aid}/revisions").json()}
    assert revs == {1: "active", 2: "retired"}
    assert client.get(f"/api/agents/{aid}").json()["declared_models"] == {"default": "qwen3:8b"}
    run = client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "hi"}).json()
    assert run["revision"] == 1
    actions = [e["action"] for e in client.get("/api/harness/audit", params={"target_id": str(aid)}).json()]
    assert "revision.rollback" in actions and "revision.promote" in actions


def test_only_a_retired_previously_active_revision_can_be_rolled_back_to(client):
    out = _register(client, specs.chatbot())
    _new_revision(client, out["id"], specs.chatbot(description="x"))
    r = client.post(f"/api/harness/agents/{out['id']}/revisions/2/rollback")
    assert r.status_code == 409


# ------------------------------------------------------------------ 8.3 evaluation gates
def _suite(session_factory, *answers_expected):
    with session_factory() as s:
        cases = [CaseIn(category="reasoning", prompt=f"case {i}", expected=e) for i, e in enumerate(answers_expected)]
        cases.append(CaseIn(category="generation", prompt="write"))  # unscored
        repo.create_suite(s, SuiteIn(name="gate-suite", cases=cases))
        s.commit()


def _gated_chatbot(min_pass_rate):
    return specs.chatbot(governance={"eval_gate": {"suite": "gate-suite", "min_pass_rate": min_pass_rate}},
                         description="gated")


def test_a_failing_gate_blocks_promotion(client, session_factory, chat):
    _suite(session_factory, *(["4"] * 10))
    out = _register(client, specs.chatbot())
    aid = out["id"]
    answers = iter(["Final answer: 4"] * 6 + ["Final answer: 5"] * 4)
    chat.script = lambda body: Reply(next(answers, "n/a"))
    _new_revision(client, aid, _gated_chatbot(0.8))
    r = client.post(f"/api/harness/agents/{aid}/revisions/2/promote", headers=ACTOR)
    assert r.status_code == 202 and r.json()["status"] == "gating"
    gate = _wait_gate(client, aid, 2)
    assert (gate["status"], gate["scored"], gate["passed"], gate["unscored"]) == ("failed", 10, 6, 1)
    assert gate["pass_rate"] == pytest.approx(0.6)
    assert len(gate["cases"]) == 11 and gate["cases"][-1]["verdict"] == "unscored"
    revs = {r["number"]: r["status"] for r in client.get(f"/api/harness/agents/{aid}/revisions").json()}
    assert revs == {1: "active", 2: "staged"}
    assert client.get(f"/api/agents/{aid}/turns").json() == []  # gate traffic never becomes live turns


def test_a_passing_gate_promotes(client, session_factory, chat):
    _suite(session_factory, "4", "4")
    out = _register(client, specs.chatbot())
    aid = out["id"]
    chat.script = lambda body: Reply("Final answer: 4")
    _new_revision(client, aid, _gated_chatbot(0.5))
    client.post(f"/api/harness/agents/{aid}/revisions/2/promote")
    gate = _wait_gate(client, aid, 2)
    assert gate["status"] == "passed"
    time.sleep(0.1)
    revs = {r["number"]: r["status"] for r in client.get(f"/api/harness/agents/{aid}/revisions").json()}
    assert revs == {1: "retired", 2: "active"}
    events = client.get("/api/harness/audit", params={"target_id": str(aid)}).json()
    assert events[0]["action"] == "revision.promote" and events[0]["details"]["gate"] == "passed"


def test_a_gate_with_no_scored_case_fails(client, session_factory):
    _suite(session_factory)  # only the unscored generation case
    out = _register(client, specs.chatbot())
    _new_revision(client, out["id"], _gated_chatbot(0.0))
    client.post(f"/api/harness/agents/{out['id']}/revisions/2/promote")
    gate = _wait_gate(client, out["id"], 2)
    assert gate["status"] == "failed" and "no case" in gate["reason"]


def test_a_gate_waits_for_a_measuring_benchmark(client, session_factory, chat):
    _suite(session_factory, "4")
    out = _register(client, specs.chatbot())
    aid = out["id"]
    measuring = {"on": True}
    client.app.state.harness.is_measuring = lambda: measuring["on"]
    import app.harness.gate as gate_mod

    gate_mod.POLL_S = 0.02
    chat.script = lambda body: Reply("Final answer: 4")
    _new_revision(client, aid, _gated_chatbot(0.5))
    client.post(f"/api/harness/agents/{aid}/revisions/2/promote")
    time.sleep(0.2)
    gate = client.get(f"/api/harness/agents/{aid}/revisions/2/gate").json()["gate"]
    assert gate["status"] == "waiting" and gate["cases"] == []
    assert chat.requests == []  # no model call while measuring
    measuring["on"] = False
    assert _wait_gate(client, aid, 2)["status"] == "passed"
    gate_mod.POLL_S = 1.0


# ------------------------------------------------------------------ 8.5 run ledger, 9.2 SSE
def test_a_turn_can_be_traced_to_the_spec_that_produced_it(client):
    out = _register(client, specs.chatbot())
    aid = out["id"]
    res = client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "hi"}).json()
    run = client.get(f"/api/harness/agents/{aid}/turns/{res['turn_id']}/run").json()
    assert (run["id"], run["revision"], run["spec_hash"]) == (res["run_id"], 1, out["active_revision"]["spec_hash"])
    listed = client.get(f"/api/harness/agents/{aid}/runs").json()
    assert listed[0]["id"] == res["run_id"] and listed[0]["usage"]["llm_calls"] == 1


def _register_router_world(client, session_factory):
    with session_factory() as s:
        repo.create_provider(s, kind="custom", name="classifier_model", key_env=None,
                             base_url="http://classifier.local", ack_at=None)
        s.commit()
    reasoning = _register(client, specs.reference("reasoning"))
    chatbot = _register(client, specs.reference("chatbot"))
    router_spec = specs.catalog_router("classifier-router-agent-hosted",
                                       targets=["reasoning-agent-hosted", "chatbot-agent-hosted"])
    router = _register(client, router_spec)
    return router, reasoning, chatbot


def test_a_handoff_chain_is_navigable_both_ways(client, session_factory, chat):
    router, reasoning, _ = _register_router_world(client, session_factory)
    replies = iter([Reply("", tool_calls=[tool_call(ROUTE_TOOL, {"intent": "reasoning", "difficulty": 0.8,
                                                                 "confidence": {"intent": 0.9, "difficulty": 0.9}})]),
                    Reply("a"), Reply("b"), Reply("c"), Reply("Final answer: 4")])
    chat.script = lambda body: next(replies)
    res = client.post(f"/api/harness/agents/{router['id']}/invoke", json={"input": "2+2?"}).json()
    assert res["status"] == "ok" and res["output"] == "Final answer: 4"
    parent = client.get(f"/api/harness/agents/{router['id']}/runs/{res['run_id']}").json()
    assert parent["children"][0]["agent_name"] == "reasoning-agent-hosted"
    child_id = parent["children"][0]["id"]
    child = client.get(f"/api/harness/agents/{reasoning['id']}/runs/{child_id}").json()
    assert child["parent"]["id"] == res["run_id"] and child["parent"]["agent_name"] == "classifier-router-agent-hosted"
    assert child["turn_id"] is not None


def test_hosted_runs_publish_sse_events(client):
    """The per-agent channel the SSE endpoint (`GET /api/agents/{id}/events`) replays and streams."""
    from app.core.events import agent_channel

    out = _register(client, specs.chatbot())
    aid = out["id"]
    res = client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "hi"}).json()
    hub = client.app.state.hub
    events = [(e.type, e.data) for e in hub._streams[hub._key(agent_channel(aid))].events]
    assert [t for t, _ in events] == ["turn_started", "turn_finished", "harness_run_finished"]
    assert events[2][1] == {"run_id": res["run_id"], "status": "ok", "turn_id": res["turn_id"], "traffic": "live"}


# ------------------------------------------------------------------ 7.5 pause / delete
def test_deleting_a_hosted_agent_removes_its_harness_state(client, admin, session_factory):
    out = _register(client, specs.chatbot())
    aid = out["id"]
    _new_revision(client, aid, specs.chatbot(models={"default": "gemma4:e4b"}))
    client.post(f"/api/harness/agents/{aid}/revisions/2/stage")
    client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "hi"})
    assert {"support-bot__default", "support-bot__candidate__default"} <= _groups(admin)
    assert client.delete(f"/api/agents/{aid}", headers=ACTOR).status_code == 204
    assert not {g for g in _groups(admin) if g.startswith("support-bot__")}
    with session_factory() as s:
        assert s.scalar(select(AgentSpecRevision)) is None and s.scalar(select(HarnessRun)) is None
        assert s.scalar(select(AgentTurn)) is None
    assert client.get("/api/harness/audit").json()[0]["action"] == "agent.delete"


def test_a_handoff_target_in_use_cannot_be_deleted(client, session_factory):
    router, reasoning, chatbot = _register_router_world(client, session_factory)
    r = client.delete(f"/api/agents/{chatbot['id']}")
    assert r.status_code == 409 and "classifier-router-agent-hosted" in r.json()["detail"]["message"]
    assert client.delete(f"/api/agents/{router['id']}").status_code == 204
    assert client.delete(f"/api/agents/{chatbot['id']}").status_code == 204


def test_rotation_re_mints_the_key(client, admin):
    out = _register(client, specs.chatbot())
    before = len(_minted(admin))
    r = client.post(f"/api/harness/agents/{out['id']}/rotate-key", headers=ACTOR).json()
    assert r["gateway_key_mint"]["status"] == "ok" and len(_minted(admin)) == before + 1


def test_rotation_repairs_an_agent_registered_before_the_gateway_was_wired(client, admin, monkeypatch):
    monkeypatch.delenv("EVAL_GATEWAY_ADMIN_KEY")
    out = _register(client, specs.chatbot())
    assert out["gateway_key_mint"]["status"] != "ok" and not _groups(admin)
    r = client.post(f"/api/harness/agents/{out['id']}/invoke", json={"input": "hi"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "no_scoped_key"

    monkeypatch.setenv("EVAL_GATEWAY_ADMIN_KEY", "admin-key")
    r = client.post(f"/api/harness/agents/{out['id']}/rotate-key", headers=ACTOR).json()
    assert r["gateway_key_mint"]["status"] == "ok"
    assert all(v["status"] == "ok" for v in r["gateway_sync"].values()), r["gateway_sync"]
    assert _groups(admin) and set(_minted(admin)[-1]) == _groups(admin)
    r = client.post(f"/api/harness/agents/{out['id']}/invoke", json={"input": "hi"})
    assert r.status_code == 200 and r.json()["status"] == "ok", r.text


# ------------------------------------------------------------------ 6.1 connector registry
FLAKY = {"name": "flaky", "transport": "mcp_stdio",
         "stdio": {"interpreter": "backend", "args": ["-m", "tests.harness.mcp_servers.flaky_server"], "cwd": "backend"},
         "tools": ["echo"]}


def test_connector_crud_and_auditing(client):
    r = client.post("/api/harness/connectors", json=FLAKY, headers=ACTOR)
    assert r.status_code == 201 and r.json()["stdio"]["cwd"] == "backend"
    assert client.post("/api/harness/connectors", json=FLAKY).status_code == 409
    assert [c["name"] for c in client.get("/api/harness/connectors").json()] == ["flaky"]
    assert client.post("/api/harness/connectors/flaky/disable").json()["enabled"] is False
    assert client.post("/api/harness/connectors/flaky/enable").json()["enabled"] is True
    upd = client.put("/api/harness/connectors/flaky", json={**FLAKY, "tools": ["echo", "slow"], "timeout_s": 5}).json()
    assert upd["tools"] == ["echo", "slow"] and upd["timeout_s"] == 5
    assert client.delete("/api/harness/connectors/flaky").status_code == 204
    actions = [e["action"] for e in client.get("/api/harness/audit", params={"target_type": "connector"}).json()]
    assert actions == ["connector.delete", "connector.update", "connector.enable", "connector.disable", "connector.create"]


def test_a_literal_secret_is_rejected(client):
    r = client.post("/api/harness/connectors", json={**FLAKY, "credential_env": {"API_TOKEN": "sk-live-123"}})
    assert r.status_code == 422 and "environment reference" in r.text
    ok = client.post("/api/harness/connectors", json={**FLAKY, "credential_env": {"API_TOKEN": "${KB_TOKEN}"}})
    assert ok.status_code == 201 and ok.json()["credential_env"] == {"API_TOKEN": "${KB_TOKEN}"}


def test_a_connector_in_use_cannot_be_deleted(client):
    client.post("/api/harness/connectors", json=FLAKY)
    spec = specs.pipeline(name="qa-bot", profile="qa", steps=[
        {"id": "fetch", "type": "tool", "connector": "flaky", "tool": "echo", "arguments": {"text": "{input}"}},
        {"id": "answer", "type": "llm", "model": "generation", "prompt": "{steps.fetch.output}"},
    ], connectors=[{"name": "flaky", "tools": ["echo"]}])
    _register(client, spec)
    r = client.delete("/api/harness/connectors/flaky")
    assert r.status_code == 409 and "qa-bot" in r.json()["detail"]["message"]
    assert client.get("/api/harness/connectors/flaky").json()["used_by"] == ["qa-bot"]


def test_connector_tool_listing(client):
    client.post("/api/harness/connectors", json={
        "name": "kb-search", "transport": "mcp_stdio",
        "stdio": {"interpreter": "backend", "args": ["-m", "harness.connectors.kb_search.server"], "cwd": "."},
        "tools": ["search"]})
    tools = client.get("/api/harness/connectors/kb-search/tools").json()["tools"]
    assert [(t["name"], t["allowed"]) for t in tools] == [("search", True)]


# ------------------------------------------------------------------ org policy routes
def test_org_policy_routes(client):
    current = client.get("/api/harness/org-policy").json()
    assert current["version"] == 1
    _register(client, specs.chatbot(budgets={"max_llm_calls": 5}))
    policy = dict(current["policy"])
    policy["budget_caps"] = {**policy["budget_caps"], "max_llm_calls": 2}
    r = client.put("/api/harness/org-policy", json={"policy": policy}, headers=ACTOR).json()
    assert r["version"] == 2 and r["compliance"]["out_of_compliance"][0]["agent"] == "support-bot"
    assert client.get("/api/harness/org-policy/compliance").json()["version"] == 2
    bad = client.put("/api/harness/org-policy", json={"policy": "budget_caps: {max_llm_calls: 0}"})
    assert bad.status_code == 422


def test_the_audit_log_has_no_write_routes(client):
    paths = client.app.openapi()["paths"]
    audit_methods = {m.upper() for p, ops in paths.items() if p.startswith("/api/harness/audit") for m in ops}
    assert audit_methods == {"GET"}


# ------------------------------------------------------------------ Test console: system prompt and skills
def test_the_test_console_can_try_another_system_prompt_and_skills_as_test_traffic(client, chat, session_factory):
    aid = _register(client, specs.chatbot())["id"]
    assert client.post("/api/skills", json={"name": "terse", "instructions": "Answer in one line."}).status_code == 201
    r = client.post(f"/api/harness/agents/{aid}/invoke",
                    json={"input": "hi", "system_prompt": "You are a pirate.", "skills": ["terse"]})
    assert r.status_code == 200, r.text
    res = r.json()
    # the active revision, but as test traffic: in the run ledger only, never a live (evaluated) turn
    assert res["traffic"] == "test" and res["revision"] == 1 and res["turn_id"] is None
    system = chat.requests[-1]["messages"][0]
    assert system["role"] == "system" and system["content"] == "Answer in one line.\n\nYou are a pirate."
    with session_factory() as s:
        assert s.scalar(select(AgentTurn).where(AgentTurn.agent_id == aid)) is None
        run = s.get(HarnessRun, res["run_id"])
        assert run.traffic == "test"
    r = client.post(f"/api/harness/agents/{aid}/invoke", json={"input": "hi", "skills": ["nope"]})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "unknown_skill")
