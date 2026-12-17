"""add-shared-control-plane tasks 5.1 and 5.2 (with 4.2's `catalog_bypass`): each turn records whether its model calls
were governed, and each external agent has a governance status (specs `trace-ingestion`, `agent-control-plane`)."""

from __future__ import annotations

import json

from app.models import ControlDecision
from tests.fakes import FakeOllama
from tests.helpers import new_client


def _register(c, name="ext", kind="chatbot", **over):
    body = {"name": name, "kind": kind, "declared_models": {"default": "qwen3:8b"}, **over}
    if kind == "router":
        c.post("/api/agents", json={"name": f"{name}-target", "kind": "chatbot",
                                    "declared_models": {"default": "qwen3:8b"}})
        body["handoff_agent_names"] = [f"{name}-target"]
    r = c.post("/api/agents", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _turn(c, token, ext, **end):
    events = [{"v": 1, "event_id": f"{ext}s", "session_id": "s1", "turn_id": ext, "type": "turn.start", "input": "hi"},
              {"v": 1, "event_id": f"{ext}e", "session_id": "s1", "turn_id": ext, "type": "turn.end", "status": "ok",
               "output": "hello", "models": ["qwen3:8b"], **end}]
    r = c.post("/api/ingest/v1/events", json=events, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text


def _decided(session_factory, agent_id, turn, n, *, kind="model"):
    with session_factory() as s:
        for _ in range(n):
            s.add(ControlDecision(agent_id=agent_id, runtime="external", kind=kind, turn_external_id=turn,
                                  decision="allow", mode="enforce", reason="", reasons={}, policies=[]))
        s.commit()


def _governance(c, agent_id, ext):
    [t] = [t for t in c.get(f"/api/agents/{agent_id}/turns").json() if t["external_id"] == ext]
    return t["governance"], t["governance_detail"]


def test_a_direct_call_is_ungoverned_and_a_fully_decided_turn_is_governed(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        assert c.get(f"/api/agents/{a['id']}").json()["governance_status"]["status"] == "unknown"
        _turn(c, a["token"], "direct", llm_calls=1)
        state, detail = _governance(c, a["id"], "direct")
        assert state == "ungoverned" and detail["decided"] == 0 and "direct provider call" in detail["reason"]
        _decided(file_session_factory, a["id"], "ok-turn", 3)
        _turn(c, a["token"], "ok-turn", llm_calls=3)
        assert _governance(c, a["id"], "ok-turn")[0] == "governed"
        _decided(file_session_factory, a["id"], "half", 1)
        _turn(c, a["token"], "half", llm_calls=2)
        assert _governance(c, a["id"], "half")[0] == "partial"
        _turn(c, a["token"], "quiet", llm_calls=0, models=[])
        assert _governance(c, a["id"], "quiet")[0] == "none"
        status = c.get(f"/api/agents/{a['id']}").json()["governance_status"]
        assert status["status"] == "ungoverned" and status["last_ungoverned_turn"]["turn_id"] in ("direct", "half")


def test_an_older_sdk_without_a_call_count(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        _turn(c, a["token"], "old")  # no llm_calls, but names a model
        assert _governance(c, a["id"], "old")[0] == "ungoverned"
        _decided(file_session_factory, a["id"], "old2", 1)
        _turn(c, a["token"], "old2")
        assert _governance(c, a["id"], "old2")[0] == "governed"


def test_governed_and_monitored_statuses(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _register(c)
        _decided(file_session_factory, a["id"], "t", 1)
        _turn(c, a["token"], "t", llm_calls=1)
        assert c.get(f"/api/agents/{a['id']}").json()["governance_status"]["status"] == "governed"
        policy = c.get("/api/harness/org-policy").json()["policy"]
        policy["min_external_enforcement"] = "monitor"
        c.put("/api/harness/org-policy", json={"policy": json.dumps(policy)})
        from tests.control.helpers import promote_governance

        assert promote_governance(c, a["id"], enforcement_mode="monitor").status_code == 200
        assert c.get(f"/api/agents/{a['id']}").json()["governance_status"]["status"] == "monitored"


def test_a_router_without_a_catalog_route_is_a_catalog_bypass_when_required(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        r = _register(c, "rt", kind="router")
        _decided(file_session_factory, r["id"], "before", 1)
        _turn(c, r["token"], "before", llm_calls=1)
        assert _governance(c, r["id"], "before")[0] == "governed"  # not required yet
        policy = c.get("/api/harness/org-policy").json()["policy"]
        policy["require_catalog_routing"] = True
        assert c.put("/api/harness/org-policy", json={"policy": json.dumps(policy)}).status_code == 200
        _decided(file_session_factory, r["id"], "bypass", 1)
        _turn(c, r["token"], "bypass", llm_calls=1)
        state, detail = _governance(c, r["id"], "bypass")
        assert state == "ungoverned" and detail["reason"] == "catalog_bypass"
        _decided(file_session_factory, r["id"], "routed", 1)
        _decided(file_session_factory, r["id"], "routed", 1, kind="route")
        _turn(c, r["token"], "routed", llm_calls=1)
        assert _governance(c, r["id"], "routed")[0] == "governed"
