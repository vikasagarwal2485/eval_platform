"""`add-external-agent-policy-specs` tasks 7.1 and 7.2: an external agent's governance revisions through the API,
registration's revision 1, and governance no longer changed through settings."""

from __future__ import annotations

from tests.fakes import FakeOllama
from tests.helpers import new_client


def _register(c, **over):
    r = c.post("/api/agents", json={"name": "support-agent", "kind": "qa", "declared_models": {"default": "qwen3:8b"},
                                    "data_classification": "confidential", **over}, headers={"X-Actor": "ops"})
    assert r.status_code == 201, r.text
    return r.json()


def test_registration_creates_revision_1(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        agent = _register(c)
        assert agent["governance_revisions"] == {"active": 1, "staged": None}
        [rev] = c.get(f"/api/harness/agents/{agent['id']}/revisions").json()
        spec = c.get(f"/api/harness/agents/{agent['id']}/revisions/1").json()["spec"]
        assert (rev["status"], spec["data_classification"], spec["policies"]) == ("active", "confidential", [])


def test_settings_no_longer_edit_governance(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        agent = _register(c)
        r = c.patch(f"/api/agents/{agent['id']}", json={"connector_allowlist": ["kb-search"]})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "governance_in_spec"
        assert "governance spec" in r.json()["detail"]["message"]
        assert c.get(f"/api/agents/{agent['id']}").json()["governance"]["connector_allowlist"] == []
        # evaluation settings still save
        assert c.patch(f"/api/agents/{agent['id']}", json={"eval_config": {"sample_rate": 0.5}}).status_code == 200


def test_the_lifecycle_through_the_api(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        agent = _register(c)
        aid = agent["id"]
        base = c.get(f"/api/harness/agents/{aid}/revisions/1").json()["spec"]
        out = {"id": "output-pii", "type": "pii", "hooks": ["output"], "action": "redact"}
        v = c.post(f"/api/harness/agents/{aid}/governance-spec/validate", json={"spec": {**base, "policies": [out]}})
        assert v.json() == {"ok": True, "errors": [], "audit_only_policies": ["output-pii"]}
        bad = c.post(f"/api/harness/agents/{aid}/revisions",
                     json={"spec": {**base, "policies": [{**out, "hooks": ["post_model"]}]}})
        assert bad.status_code == 422 and bad.json()["detail"]["errors"][0]["rule"] == "hook_not_enforced"
        r = c.post(f"/api/harness/agents/{aid}/revisions", json={"spec": {**base, "policies": [out]}, "note": "pii"})
        assert r.status_code == 201 and r.json()["number"] == 2 and r.json()["status"] == "draft"
        assert c.post(f"/api/harness/agents/{aid}/revisions/2/stage").json()["status"] == "staged"
        assert c.get(f"/api/agents/{aid}").json()["governance_revisions"] == {"active": 1, "staged": 2}
        gated = c.post(f"/api/harness/agents/{aid}/revisions/2/promote", json={"gate": True})
        assert gated.status_code == 422 and gated.json()["detail"]["code"] == "gate_not_supported"
        p = c.post(f"/api/harness/agents/{aid}/revisions/2/promote")
        assert p.status_code == 200 and p.json()["status"] == "promoted"
        assert c.get(f"/api/agents/{aid}").json()["governance_revisions"] == {"active": 2, "staged": None}
        rb = c.post(f"/api/harness/agents/{aid}/revisions/1/rollback")
        assert rb.status_code == 200 and rb.json()["revision"]["number"] == 1
        # saving the same spec as the latest revision (2) creates nothing
        again = c.post(f"/api/harness/agents/{aid}/revisions", json={"spec": {**base, "policies": [out]}})
        assert again.status_code == 200 and again.json()["created"] is False


def test_the_test_console_runs_the_agent_under_a_grant_for_the_staged_revision(
        settings, file_session_factory, monkeypatch):
    """add-external-agent-policy-specs task 7.3 (with a fake spawn standing in for the agent's script)."""
    from app.api import agents as agents_api
    from app.control import test_grants
    from app.core.events import EventHub
    from app.core.ingest_apply import apply_ingest_events
    from app.core.playground_spawn import SpawnResult
    from app.models import Agent

    spawned = {}

    async def fake_spawn(session, agent, settings, *, system_prompt, skills, task, extra_env=None, **_):
        spawned.update(task=task, grant=(extra_env or {}).get("EVAL_TEST_GRANT"), system_prompt=system_prompt,
                       skills=skills)
        with file_session_factory() as s:  # what the script does: report its turn with the grant
            a = s.get(Agent, agent.id)
            events = [{"v": 1, "event_id": "e1", "session_id": "s", "turn_id": "tc-1", "type": "turn.start",
                       "input": task},
                      {"v": 1, "event_id": "e2", "session_id": "s", "turn_id": "tc-1", "type": "turn.end",
                       "status": "ok", "output": "ok", "models": ["qwen3:8b"]}]
            apply_ingest_events(s, EventHub(), a, events, test_grant=spawned["grant"])
            s.commit()
        return SpawnResult("ok", returncode=0)

    monkeypatch.setattr(agents_api, "spawn_agent", fake_spawn)
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        agent = _register(c)
        aid = agent["id"]
        r = c.post(f"/api/agents/{aid}/test-runs", json={"input": "hi"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "not_playground_eligible"
        with file_session_factory() as s:
            s.get(Agent, aid).playground_eligible = True
            s.commit()
        r = c.post(f"/api/agents/{aid}/test-runs", json={"input": "hi", "revision": "staged"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "no_staged_revision"
        base = c.get(f"/api/harness/agents/{aid}/revisions/1").json()["spec"]
        c.post(f"/api/harness/agents/{aid}/revisions", json={"spec": {**base, "data_classification": "public"}})
        c.post(f"/api/harness/agents/{aid}/revisions/2/stage")
        r = c.post(f"/api/agents/{aid}/test-runs", json={"input": "x", "skills": ["nope"]})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_skill"
        assert c.post("/api/skills", json={"name": "terse", "instructions": "One line."}).status_code == 201
        r = c.post(f"/api/agents/{aid}/test-runs", json={"input": "I am Maria", "revision": "staged",
                                                         "system_prompt": " Be brief. ", "skills": ["terse"]})
        assert r.status_code == 200, r.text
        assert (spawned["system_prompt"], spawned["skills"]) == ("Be brief.", ["terse"])
        body = r.json()
        assert (body["status"], body["governance_revision"]) == ("ok", 2) and len(body["turn_ids"]) == 1
        turn = c.get(f"/api/agents/{aid}/turns/{body['turn_ids'][0]}").json()
        assert (turn["traffic"], turn["governance_revision"]) == ("test", 2)
        assert spawned["task"] == "I am Maria" and spawned["grant"]
        with file_session_factory() as s:  # revoked once the spawn returned
            assert test_grants.check(s, s.get(Agent, aid), spawned["grant"]).reason == "revoked"
