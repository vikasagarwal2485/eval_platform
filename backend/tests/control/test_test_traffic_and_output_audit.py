"""`add-external-agent-policy-specs` tasks 4.2-4.4 and 6.1: turns reported under a test grant are test traffic, and
an external turn's output is audited (never blocked) against `output` policies."""

from __future__ import annotations

from tests.control.helpers import promote_governance
from tests.fakes import FakeOllama
from tests.helpers import new_client


def _register(c, name="support-agent"):
    r = c.post("/api/agents", json={"name": name, "kind": "qa", "declared_models": {"default": "qwen3:8b"},
                                    "eval_config": {"evaluators": ["gemma4:e4b"], "sample_rate": 1.0}})
    assert r.status_code == 201, r.text
    return r.json()


def _report(c, token, ext, *, output="hello", grant=None):
    events = [{"v": 1, "event_id": f"{ext}s", "session_id": "s1", "turn_id": ext, "type": "turn.start", "input": "hi"},
              {"v": 1, "event_id": f"{ext}e", "session_id": "s1", "turn_id": ext, "type": "turn.end", "status": "ok",
               "output": output, "models": ["qwen3:8b"]}]
    headers = {"Authorization": f"Bearer {token}", **({"x-eval-test-grant": grant} if grant else {})}
    r = c.post("/api/ingest/v1/events", json=events, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _grant(file_session_factory, agent_id, *, revision_number=None, ttl_s=60):
    from app.control import test_grants
    from app.models import Agent, AgentSpecRevision

    with file_session_factory() as s:
        agent = s.get(Agent, agent_id)
        rev_id = None
        if revision_number is not None:
            rev_id = s.query(AgentSpecRevision).filter_by(agent_id=agent_id, number=revision_number).one().id
        token, _ = test_grants.issue(s, agent, revision_id=rev_id, ttl_s=ttl_s, actor="t")
        s.commit()
    return token


def _turns(file_session_factory, agent_id):
    from app.models import AgentTurn, TurnEvaluation

    with file_session_factory() as s:
        rows = {t.external_id: (t.traffic, t.governance_revision, t.output, t.governance_detail)
                for t in s.query(AgentTurn).filter_by(agent_id=agent_id)}
        evals = {e.turn_id for e in s.query(TurnEvaluation)}
        ids = {t.external_id: t.id for t in s.query(AgentTurn).filter_by(agent_id=agent_id)}
    return rows, {ext for ext, i in ids.items() if i in evals}


def test_a_test_turn_is_stored_apart_and_never_evaluated(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        aid = a["id"]
        base = c.get(f"/api/harness/agents/{aid}/revisions/1").json()["spec"]
        c.post(f"/api/harness/agents/{aid}/revisions", json={"spec": {**base, "data_classification": "public"}})
        c.post(f"/api/harness/agents/{aid}/revisions/2/stage")
        _report(c, a["token"], "live-1")
        _report(c, a["token"], "test-1", grant=_grant(file_session_factory, aid, revision_number=2))
        _report(c, a["token"], "forged", grant="not-a-grant")
        rows, evaluated = _turns(file_session_factory, aid)
        assert rows["live-1"][:2] == ("live", 1)
        assert rows["test-1"][:2] == ("test", 2)  # under the staged revision
        assert rows["forged"][:2] == ("live", 1)  # an invalid grant is simply live traffic
        assert evaluated == {"live-1", "forged"}
        # listed only when asked for, and not counted in live statistics or governance status
        assert {t["external_id"] for t in c.get(f"/api/agents/{aid}/turns").json()} == {"live-1", "forged"}
        test_list = c.get(f"/api/agents/{aid}/turns", params={"traffic": "test"}).json()
        assert [(t["external_id"], t["traffic"], t["governance_revision"]) for t in test_list] == [("test-1", "test", 2)]
        assert c.get(f"/api/agents/{aid}").json()["governance_status"]["turns"] == 2


def test_a_live_mode_marker_marks_test_traffic_under_the_active_revision(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        _report(c, a["token"], "t1", grant=_grant(file_session_factory, a["id"]))
        rows, evaluated = _turns(file_session_factory, a["id"])
        assert rows["t1"][:2] == ("test", 1) and evaluated == set()


def test_an_expired_grant_is_live_traffic(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        _report(c, a["token"], "t1", grant=_grant(file_session_factory, a["id"], ttl_s=-1))
        assert _turns(file_session_factory, a["id"])[0]["t1"][0] == "live"


def test_an_email_in_an_answer_is_redacted_in_the_store_as_audit_only(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        out = {"id": "output-pii", "type": "pii", "hooks": ["output"], "action": "redact",
               "config": {"types": ["email"]}}
        assert promote_governance(c, a["id"], policies=[out]).status_code == 200
        res = _report(c, a["token"], "t1", output="We will write to maria@xyz.com today.")
        assert res["accepted"] == 2 and res["rejected"] == []
        _, _, output, detail = _turns(file_session_factory, a["id"])[0]["t1"]
        assert "maria@xyz.com" not in output and "[REDACTED_EMAIL]" in output
        assert detail["output_redacted"] is True
        [finding] = detail["output_findings"]
        assert (finding["policy_id"], finding["action"], finding["audit_only"], finding["counts"]) == (
            "output-pii", "redact", True, {"email": 1})
        assert "maria" not in str(finding)


def test_a_denied_output_is_flagged_not_blocked(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        guard = {"id": "no-promises", "type": "pattern_guard", "hooks": ["output"], "action": "deny",
                 "config": {"patterns": ["within 24 hours"]}}
        assert promote_governance(c, a["id"], policies=[guard]).status_code == 200
        res = _report(c, a["token"], "t1", output="Expect a reply within 24 hours.")
        assert res["accepted"] == 2
        _, _, output, detail = _turns(file_session_factory, a["id"])[0]["t1"]
        assert output == "Expect a reply within 24 hours."  # stored unchanged
        assert detail["output_policy_violation"] == ["no-promises"] and "output_redacted" not in detail
