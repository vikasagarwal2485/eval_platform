"""`add-external-test-run-ledger`: a ledger of external agents' Test console runs, linked to their turns through
their grants (tasks 1.2, 1.3, 2.x, 3.x and 4.x)."""

from __future__ import annotations

import uuid

from tests.control.test_test_traffic_and_output_audit import _register, _report
from tests.fakes import FakeOllama
from tests.helpers import new_client


def _run(s, agent_id, **over):
    from app.models import ExternalTestRun

    run = ExternalTestRun(id=uuid.uuid4().hex, agent_id=agent_id, actor="ops", requested_revision="live",
                          skills=[], **over)
    s.add(run)
    s.flush()
    return run


# ------------------------------------------------------------------ 1.2 grants carry their run
def test_a_grant_carries_its_run_and_revoking_the_run_revokes_all_its_grants(settings, file_session_factory):
    from app.control import test_grants
    from app.models import Agent, ControlTestGrant

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        router, child = _register(c, "router"), _register(c, "child")
    with file_session_factory() as s:
        run = _run(s, router["id"])
        t1, g1 = test_grants.issue(s, s.get(Agent, router["id"]), revision_id=None, ttl_s=60, actor="ops",
                                   test_run_id=run.id)
        t2, g2 = test_grants.issue(s, s.get(Agent, child["id"]), revision_id=None, ttl_s=60, actor="ops",
                                   test_run_id=run.id)
        _, other = test_grants.issue(s, s.get(Agent, child["id"]), revision_id=None, ttl_s=60, actor="ops")
        assert s.get(ControlTestGrant, g1).test_run_id == run.id
        assert test_grants.check(s, s.get(Agent, router["id"]), t1).grant_id == g1
        assert test_grants.revoke_run(s, run.id) == 2
        assert test_grants.check(s, s.get(Agent, child["id"]), t2).reason == "revoked"
        assert s.get(ControlTestGrant, other).revoked_at is None  # another run's (or no run's) grant is untouched


# ------------------------------------------------------------------ 1.3 a turn records its grant
def test_a_turn_records_the_valid_grant_it_was_reported_under(settings, file_session_factory):
    from app.control import test_grants
    from app.models import Agent, AgentTurn

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        with file_session_factory() as s:
            run = _run(s, a["id"])
            token, gid = test_grants.issue(s, s.get(Agent, a["id"]), revision_id=None, ttl_s=60, actor="ops",
                                           test_run_id=run.id)
            s.commit()
        _report(c, a["token"], "with-grant", grant=token)
        _report(c, a["token"], "forged", grant="not-a-grant")
        _report(c, a["token"], "live")
    with file_session_factory() as s:
        links = {t.external_id: t.test_grant_id for t in s.query(AgentTurn).filter_by(agent_id=a["id"])}
    assert links == {"with-grant": gid, "forged": None, "live": None}


# ------------------------------------------------------------------ 2.1 recording a run
def _eligible(c, file_session_factory, name="support-agent", **over):
    from app.models import Agent

    a = _register(c, name)
    with file_session_factory() as s:
        row = s.get(Agent, a["id"])
        row.playground_eligible = True
        for k, v in over.items():
            setattr(row, k, v)
        s.commit()
    return a


def _events(ext, *, output="ok", input="hi"):
    return [{"v": 1, "event_id": f"{ext}s", "session_id": "s", "turn_id": ext, "type": "turn.start", "input": input},
            {"v": 1, "event_id": f"{ext}e", "session_id": "s", "turn_id": ext, "type": "turn.end", "status": "ok",
             "output": output, "models": ["qwen3:8b"]}]


def _ingest(file_session_factory, agent_id, ext, grant=None):
    from app.core.events import EventHub
    from app.core.ingest_apply import apply_ingest_events
    from app.models import Agent

    with file_session_factory() as s:
        apply_ingest_events(s, EventHub(), s.get(Agent, agent_id), _events(ext), test_grant=grant)
        s.commit()


def _fake_spawn(monkeypatch, file_session_factory, behaviour):
    """Stands in for the agent's script: `behaviour(agent, env, task)` reports turns and returns a SpawnResult."""
    from app.api import agents as agents_api

    seen: dict = {}

    async def fake(session, agent, settings, *, system_prompt, skills, task, extra_env=None, **_):
        seen.update(env=dict(extra_env or {}), system_prompt=system_prompt, skills=skills, task=task)
        return behaviour(agent, extra_env or {}, task)

    monkeypatch.setattr(agents_api, "spawn_agent", fake)
    return seen


def test_a_run_is_recorded_with_its_instructions_and_only_its_own_turns(settings, file_session_factory,
                                                                         monkeypatch):
    from app.core.playground_spawn import SpawnResult
    from app.models import ExternalTestRun

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _eligible(c, file_session_factory)
        assert c.post("/api/skills", json={"name": "terse", "instructions": "One line."}).status_code == 201

        def behaviour(agent, env, task):
            with file_session_factory() as s:  # recorded as `running` before the script started
                assert s.query(ExternalTestRun).one().status == "running"
            _ingest(file_session_factory, agent.id, "own", grant=env["EVAL_TEST_GRANT"])
            _ingest(file_session_factory, agent.id, "terminal")  # a live turn reported meanwhile
            return SpawnResult("ok", returncode=0)

        _fake_spawn(monkeypatch, file_session_factory, behaviour)
        r = c.post(f"/api/agents/{a['id']}/test-runs", headers={"X-Actor": "ops"},
                   json={"input": "I am Maria", "system_prompt": "Be brief.", "skills": ["terse"]})
        assert r.status_code == 200, r.text
        body = r.json()
        with file_session_factory() as s:
            run = s.get(ExternalTestRun, body["run_id"])
            assert (run.actor, run.requested_revision, run.governance_revision, run.input, run.system_prompt,
                    run.skills, run.status, run.returncode) == (
                "ops", "live", 1, "I am Maria", "Be brief.", ["terse"], "ok", 0)
            assert run.ended_at is not None
            from app.models import AgentTurn
            own = s.query(AgentTurn).filter_by(external_id="own").one()
        assert body["turn_ids"] == [own.id]  # the concurrent live turn is not part of the run


def test_a_failed_spawn_keeps_its_stderr_and_revokes_its_grant(settings, file_session_factory, monkeypatch):
    from app.control import test_grants
    from app.core.playground_spawn import SpawnResult
    from app.models import Agent, ExternalTestRun

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _eligible(c, file_session_factory)
        seen = _fake_spawn(monkeypatch, file_session_factory,
                           lambda agent, env, task: SpawnResult("error", returncode=1, stderr="x" * 9000 + "boom"))
        body = c.post(f"/api/agents/{a['id']}/test-runs", json={"input": "hi"}).json()
        with file_session_factory() as s:
            run = s.get(ExternalTestRun, body["run_id"])
            assert (run.status, run.returncode) == ("error", 1)
            assert run.stderr.endswith("boom") and len(run.stderr) <= 8 * 1024 + 1
            assert test_grants.check(s, s.get(Agent, a["id"]), seen["env"]["EVAL_TEST_GRANT"]).reason == "revoked"


def test_a_spawn_error_is_recorded_as_spawn_failed(settings, file_session_factory, monkeypatch):
    from app.core.playground_spawn import SpawnError
    from app.models import ExternalTestRun

    def boom(agent, env, task):
        raise SpawnError("no interpreter")

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _eligible(c, file_session_factory)
        _fake_spawn(monkeypatch, file_session_factory, boom)
        r = c.post(f"/api/agents/{a['id']}/test-runs", json={"input": "hi"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "spawn_failed"
        with file_session_factory() as s:
            run = s.get(ExternalTestRun, r.json()["detail"]["run_id"])
            assert (run.status, run.stderr) == ("spawn_failed", "no interpreter")


def test_a_rejected_request_records_no_run(settings, file_session_factory, monkeypatch):
    from app.core import playground_spawn
    from app.models import ExternalTestRun

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _eligible(c, file_session_factory)
        _fake_spawn(monkeypatch, file_session_factory, lambda *a_: None)
        assert c.post(f"/api/agents/{a['id']}/test-runs", json={"input": "x", "skills": ["nope"]}).status_code == 422
        assert c.post(f"/api/agents/{a['id']}/test-runs",
                      json={"input": "x", "revision": "staged"}).status_code == 409
        playground_spawn._in_flight.add(a["id"])
        try:
            r = c.post(f"/api/agents/{a['id']}/test-runs", json={"input": "x"})
            assert r.status_code == 409 and r.json()["detail"]["code"] == "agent_busy"
        finally:
            playground_spawn._in_flight.discard(a["id"])
        with file_session_factory() as s:
            assert s.query(ExternalTestRun).count() == 0


# ------------------------------------------------------------------ 2.2 the startup sweep
def test_the_sweep_closes_only_stale_running_runs(settings, file_session_factory):
    from datetime import timedelta

    from app.control import test_grants
    from app.core.test_runs import sweep_abandoned
    from app.models import Agent, ExternalTestRun, utcnow

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
    with file_session_factory() as s:
        agent = s.get(Agent, a["id"])
        stale = _run(s, a["id"], status="running", started_at=utcnow() - timedelta(seconds=200))
        fresh = _run(s, a["id"], status="running", started_at=utcnow() - timedelta(seconds=10))
        done = _run(s, a["id"], status="ok", started_at=utcnow() - timedelta(seconds=999))
        token, _ = test_grants.issue(s, agent, revision_id=None, ttl_s=600, actor="t", test_run_id=stale.id)
        assert sweep_abandoned(s, timeout_for=lambda _agent: 60) == 1
        s.commit()
        assert [s.get(ExternalTestRun, r.id).status for r in (stale, fresh, done)] == ["abandoned", "running", "ok"]
        assert s.get(ExternalTestRun, stale.id).ended_at is not None
        assert test_grants.check(s, agent, token).reason == "revoked"


def test_the_backend_sweeps_at_startup(settings, file_session_factory):
    from datetime import timedelta

    from app.models import ExternalTestRun, utcnow

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
    with file_session_factory() as s:
        rid = _run(s, a["id"], status="running", started_at=utcnow() - timedelta(days=1)).id
        s.commit()
    with new_client(settings, file_session_factory, FakeOllama()):
        pass
    with file_session_factory() as s:
        assert s.get(ExternalTestRun, rid).status == "abandoned"


# ------------------------------------------------------------------ 3.1 hand-off grants
def _router_with_child(c, file_session_factory):
    from app.models import Agent

    child = c.post("/api/agents", json={"name": "discovery-agent", "kind": "reasoning",
                                        "declared_models": {"default": "qwen3:8b"}}).json()
    router = c.post("/api/agents", json={"name": "classifier-router-agent", "kind": "router",
                                         "declared_models": {"routing": "qwen3:8b"},
                                         "handoff_agent_names": ["discovery-agent"]})
    assert router.status_code == 201, router.text
    router = router.json()
    with file_session_factory() as s:
        for aid, flavor in ((child["id"], "reasoning"), (router["id"], "router")):
            row = s.get(Agent, aid)
            row.playground_eligible, row.flavor = True, flavor
        s.commit()
    return router, child


def test_a_router_run_issues_each_hand_off_target_its_own_grant(settings, file_session_factory, monkeypatch):
    from app.control import test_grants
    from app.core.playground_spawn import SpawnResult
    from app.models import Agent, ControlTestGrant

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        router, child = _router_with_child(c, file_session_factory)
        checks = {}

        def behaviour(agent, env, task):
            with file_session_factory() as s:
                checks["child"] = test_grants.check(s, s.get(Agent, child["id"]),
                                                    env["EVAL_REASONING_AGENT_TEST_GRANT"])
                checks["router_as_child"] = test_grants.check(s, s.get(Agent, child["id"]), env["EVAL_TEST_GRANT"])
            return SpawnResult("ok", returncode=0)

        seen = _fake_spawn(monkeypatch, file_session_factory, behaviour)
        body = c.post(f"/api/agents/{router['id']}/test-runs", json={"input": "2+2?"}).json()
        assert set(seen["env"]) == {"EVAL_TEST_GRANT", "EVAL_REASONING_AGENT_TEST_GRANT"}
        assert checks["child"].valid and checks["child"].revision_id is None  # the child's active revision
        assert checks["router_as_child"].reason == "other_agent"
        with file_session_factory() as s:
            grants = s.query(ControlTestGrant).filter_by(test_run_id=body["run_id"]).all()
            assert {g.agent_id for g in grants} == {router["id"], child["id"]}
            assert all(g.revoked_at is not None for g in grants)  # revoked with the run


def _decide(file_session_factory, agent_id, group, turn, content, grant):
    from app.control import service

    with file_session_factory() as s:
        ans = service.decide_external(s, service.CallContext(
            agent_id=agent_id, runtime="external", group=group, turn=turn, session="s", test_grant=grant,
            messages=[{"role": "user", "content": content}]))
        service.record_usage(s, ans.decision_id, tokens=100, cost=None, model="qwen3:8b")
        s.commit()
        return ans


# ------------------------------------------------------------------ 3.3 a router's hand-off stays in the test
def test_a_routed_hand_off_is_test_traffic_listed_in_the_routers_run(settings, file_session_factory, monkeypatch):
    from app.core.playground_spawn import SpawnResult
    from app.models import AgentTurn, ControlDecision, TurnEvaluation

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        router, child = _router_with_child(c, file_session_factory)

        def behaviour(agent, env, task):  # the router's script and, through `_child_env`, its child's
            _decide(file_session_factory, child["id"], "discovery-agent__default", "child-1", "2+2?",
                    env["EVAL_REASONING_AGENT_TEST_GRANT"])
            _ingest(file_session_factory, child["id"], "child-1", grant=env["EVAL_REASONING_AGENT_TEST_GRANT"])
            _ingest(file_session_factory, agent.id, "router-1", grant=env["EVAL_TEST_GRANT"])
            return SpawnResult("ok", returncode=0)

        _fake_spawn(monkeypatch, file_session_factory, behaviour)
        body = c.post(f"/api/agents/{router['id']}/test-runs",
                      json={"input": "2+2?", "system_prompt": "Show your working."}).json()
        assert body["traffic"] == "test"  # its own system prompt makes the run test traffic (D9)
        run = c.get(f"/api/agents/{router['id']}/test-runs/{body['run_id']}").json()

    turns = {t["external_id"]: t for t in run["turns"]}
    assert (turns["router-1"]["role"], turns["router-1"]["agent_name"]) == ("own", "classifier-router-agent")
    assert (turns["child-1"]["role"], turns["child-1"]["agent_name"]) == ("handoff", "discovery-agent")
    assert turns["child-1"]["traffic"] == "test" and turns["child-1"]["usage"]["llm_calls"] == 1
    assert [d["test_grant"] for d in turns["child-1"]["decisions"]] == ["valid"]
    assert body["turn_ids"] == [turns["router-1"]["turn_id"]]  # `turn_ids` stays the agent's own turns
    with file_session_factory() as s:
        child_turn = s.query(AgentTurn).filter_by(external_id="child-1").one()
        assert s.query(TurnEvaluation).filter_by(turn_id=child_turn.id).count() == 0  # never evaluated
        assert s.query(ControlDecision).filter_by(turn_external_id="child-1").one().test_grant == "valid"


# ------------------------------------------------------------------ 4.1 / 4.2 list and detail
def test_the_list_summarises_each_run_and_paginates(settings, file_session_factory, monkeypatch):
    from app.core.playground_spawn import SpawnResult

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _eligible(c, file_session_factory)
        n = {"i": 0}

        def behaviour(agent, env, task):
            n["i"] += 1
            ext = f"t{n['i']}"
            for _ in range(3):
                _decide(file_session_factory, agent.id, "support-agent__default", ext, "hi", env["EVAL_TEST_GRANT"])
            _ingest(file_session_factory, agent.id, ext, grant=env["EVAL_TEST_GRANT"])
            return SpawnResult("ok" if task != "fail" else "error", returncode=0 if task != "fail" else 1)

        _fake_spawn(monkeypatch, file_session_factory, behaviour)
        for task in ("first", "fail", "third"):
            c.post(f"/api/agents/{a['id']}/test-runs", json={"input": task})
        r = c.get(f"/api/agents/{a['id']}/test-runs", params={"limit": 2})
        assert r.headers["X-Total-Count"] == "3"
        page = r.json()
        assert [p["input"] for p in page] == ["third", "fail"]  # newest first
        assert page[0]["turns"] == 1 and page[0]["usage"] == {"llm_calls": 3, "tool_calls": 0, "tokens": 300}
        assert page[0]["decisions"] == {"allow": 3}
        assert (page[0]["requested_revision"], page[0]["governance_revision"]) == ("live", 1)
        failed = c.get(f"/api/agents/{a['id']}/test-runs", params={"status": "error"}).json()
        assert [p["input"] for p in failed] == ["fail"] and failed[0]["returncode"] == 1
        assert c.get(f"/api/agents/{a['id']}/test-runs", params={"offset": 2}).json()[0]["input"] == "first"


def test_another_agents_run_is_not_found(settings, file_session_factory, monkeypatch):
    from app.core.playground_spawn import SpawnResult

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _eligible(c, file_session_factory)
        b = _register(c, "other-agent")
        _fake_spawn(monkeypatch, file_session_factory, lambda *_: SpawnResult("ok", returncode=0))
        rid = c.post(f"/api/agents/{a['id']}/test-runs", json={"input": "hi"}).json()["run_id"]
        assert c.get(f"/api/agents/{a['id']}/test-runs/{rid}").status_code == 200
        r = c.get(f"/api/agents/{b['id']}/test-runs/{rid}")
        assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found"



# ------------------------------------------------------------------ D9: a live-revision run is live traffic
def test_a_live_run_without_overrides_is_live_traffic_and_evaluated(settings, file_session_factory, monkeypatch):
    from app.core.playground_spawn import SpawnResult
    from app.models import AgentTurn, ExternalTestRun, TurnEvaluation

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        router, child = _router_with_child(c, file_session_factory)
        from app.models import Agent

        with file_session_factory() as s:  # evaluators, so a live turn is queued for evaluation
            for aid in (router["id"], child["id"]):
                s.get(Agent, aid).eval_config = {"evaluators": ["gemma4:e4b"], "sample_rate": 1.0}
            s.commit()

        def behaviour(agent, env, task):
            _ingest(file_session_factory, child["id"], "child-live", grant=env["EVAL_REASONING_AGENT_TEST_GRANT"])
            _ingest(file_session_factory, agent.id, "router-live", grant=env["EVAL_TEST_GRANT"])
            return SpawnResult("ok", returncode=0)

        _fake_spawn(monkeypatch, file_session_factory, behaviour)
        body = c.post(f"/api/agents/{router['id']}/test-runs", json={"input": "2+2?"}).json()
        assert body["traffic"] == "live" and len(body["turn_ids"]) == 1
        run = c.get(f"/api/agents/{router['id']}/test-runs/{body['run_id']}").json()
        assert run["traffic"] == "live"
        assert {(t["external_id"], t["role"], t["traffic"]) for t in run["turns"]} == {
            ("router-live", "own", "live"), ("child-live", "handoff", "live")}
        # shown with the agent's live turns, and evaluated like them
        assert "router-live" in {t["external_id"] for t in c.get(f"/api/agents/{router['id']}/turns").json()}
        with file_session_factory() as s:
            assert s.get(ExternalTestRun, body["run_id"]).traffic == "live"
            ids = {t.external_id: t.id for t in s.query(AgentTurn).filter(
                AgentTurn.external_id.in_(["router-live", "child-live"]))}
            assert {e.turn_id for e in s.query(TurnEvaluation)} >= set(ids.values())


def test_a_live_grant_never_opens_the_staged_revision(settings, file_session_factory):
    import pytest

    from app.control import test_grants
    from app.models import Agent

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
    with file_session_factory() as s:
        with pytest.raises(ValueError):
            test_grants.issue(s, s.get(Agent, a["id"]), revision_id=1, ttl_s=60, actor="t", traffic="live")


# ------------------------------------------------------------------ a turn's governance on its turn page
def test_a_turns_control_lists_its_decisions_usage_and_run(settings, file_session_factory, monkeypatch):
    """The external counterpart of a hosted turn's run: a live turn shows its decisions and usage, and a Test console
    turn also names its run."""
    from app.core.playground_spawn import SpawnResult
    from app.models import AgentTurn

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _eligible(c, file_session_factory)
        for _ in range(2):
            _decide(file_session_factory, a["id"], "support-agent__default", "live-1", "hi", None)
        _ingest(file_session_factory, a["id"], "live-1")

        def behaviour(agent, env, task):
            _decide(file_session_factory, agent.id, "support-agent__default", "test-1", "hi", env["EVAL_TEST_GRANT"])
            _ingest(file_session_factory, agent.id, "test-1", grant=env["EVAL_TEST_GRANT"])
            return SpawnResult("ok", returncode=0)

        _fake_spawn(monkeypatch, file_session_factory, behaviour)
        run_id = c.post(f"/api/agents/{a['id']}/test-runs", json={"input": "x", "system_prompt": "Be brief."}).json()
        with file_session_factory() as s:
            ids = {t.external_id: t.id for t in s.query(AgentTurn).filter_by(agent_id=a["id"])}
        live = c.get(f"/api/agents/{a['id']}/turns/{ids['live-1']}/control").json()
        test = c.get(f"/api/agents/{a['id']}/turns/{ids['test-1']}/control").json()
        other = _eligible(c, file_session_factory, name="other-agent")
        missing = c.get(f"/api/agents/{other['id']}/turns/{ids['live-1']}/control")

    assert live["traffic"] == "live" and live["test_run_id"] is None and live["governance_revision"] == 1
    assert live["usage"]["llm_calls"] == 2 and live["usage"]["tokens"] == 200
    assert live["decision_counts"] == {"allow": 2} and [d["decision"] for d in live["decisions"]] == ["allow"] * 2
    assert test["traffic"] == "test" and test["test_run_id"] == run_id.get("run_id")
    assert test["decision_counts"] == {"allow": 1} and test["decisions"][0]["test_grant"] == "valid"
    assert missing.status_code == 404


def test_an_external_router_run_reads_like_a_hosted_one(settings, file_session_factory, monkeypatch):
    """The Runs tab shows hosted and external runs the same way: the list row names the agent's own turns and where it
    routed; the detail carries the router's routing record (from its `route` decision)."""
    from app.core.playground_spawn import SpawnResult
    from app.models import ControlDecision, utcnow

    record = {"decision": {"action": "handoff", "intent": "reasoning", "routed_kind": "reasoning",
                           "target_agent": "discovery-agent"},
              "signal": {"intent": {"value": "reasoning", "confidence": 0.99}},
              "catalog": {"name": "tasks", "version": 5, "hash": "h"}}
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        router, child = _router_with_child(c, file_session_factory)

        def behaviour(agent, env, task):
            _decide(file_session_factory, child["id"], "discovery-agent__default", "child-2", "2+2?",
                    env["EVAL_REASONING_AGENT_TEST_GRANT"])
            _ingest(file_session_factory, child["id"], "child-2", grant=env["EVAL_REASONING_AGENT_TEST_GRANT"])
            _ingest(file_session_factory, agent.id, "router-2", grant=env["EVAL_TEST_GRANT"])
            with file_session_factory() as s:
                s.add(ControlDecision(agent_id=agent.id, runtime="external", kind="route", decision="allow",
                                      turn_external_id="router-2", group="catalog:tasks@v5", mode="enforce",
                                      reason="handoff -> reasoning", reasons={}, policies=[record], ts=utcnow()))
                s.commit()
            return SpawnResult("ok", returncode=0)

        _fake_spawn(monkeypatch, file_session_factory, behaviour)
        body = c.post(f"/api/agents/{router['id']}/test-runs", json={"input": "2+2?"}).json()
        run = c.get(f"/api/agents/{router['id']}/test-runs/{body['run_id']}").json()
        (row,) = c.get(f"/api/agents/{router['id']}/test-runs").json()
        # the agent it routed to lists the run too, as its part: its own turn, and where it came from
        (child_row,) = c.get(f"/api/agents/{child['id']}/test-runs").json()
        child_detail = c.get(f"/api/agents/{child['id']}/test-runs/{body['run_id']}").json()

    routed = next(t for t in run["turns"] if t["role"] == "handoff")
    assert child_row["id"] == body["run_id"] and child_row["turn_ids"] == [routed["turn_id"]]
    assert child_row["routed_from"]["agent_name"] == "classifier-router-agent" and child_row["routed_to"] == []
    assert child_row["usage"]["llm_calls"] == 1 and child_row["turns"] == 1
    # its detail is its part: its own turn only, never the router's, and no router routing record
    assert child_detail["routed_from"]["id"] == body["run_id"]
    assert [(t["turn_id"], t["role"]) for t in child_detail["turns"]] == [(routed["turn_id"], "own")]
    assert child_detail["routing_signal"] is None and child_detail["input"] == routed["input"]
    assert row["routed_from"] is None and run["routed_from"] is None

    own = next(t for t in run["turns"] if t["role"] == "own")
    assert row["turn_ids"] == [own["turn_id"]] and row["routed_to"] == ["discovery-agent"]
    assert row["handoffs_to_person"] == [] and run["handoffs_to_person"] == []
    assert run["routing_signal"]["decision"]["intent"] == "reasoning"
    assert run["routing_signal"]["catalog"]["name"] == "tasks"
