"""add-shared-control-plane task 2.2: an external agent's governance settings (spec `agent-registry`)."""

from __future__ import annotations

import json

from tests.fakes import FakeOllama
from tests.helpers import new_client

CONNECTOR = {"name": "kb-search", "transport": "mcp_stdio", "tools": ["search"],
             "stdio": {"interpreter": "backend", "args": ["-m", "harness.connectors.kb_search.server"], "cwd": "."}}


def _audit(c):
    return [e for e in c.get("/api/harness/audit?target_type=agent").json() if e["action"] == "agent.governance.update"]


def test_registering_a_governed_external_agent(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        assert c.post("/api/harness/connectors", json=CONNECTOR).status_code == 201
        body = {"name": "ext-chat", "kind": "chatbot", "declared_models": {"default": "qwen3:8b"},
                "data_classification": "internal", "enforcement_mode": "enforce",
                "policy_fallbacks": {"default": "qwen2.5:0.5b"}, "connector_allowlist": ["kb-search"]}
        r = c.post("/api/agents", json=body, headers={"X-Actor": "team-a"})
        assert r.status_code == 201, r.text
        assert r.json()["governance"] == {"data_classification": "internal", "enforcement_mode": "enforce",
                                          "policy_fallbacks": {"default": "qwen2.5:0.5b"},
                                          "connector_allowlist": ["kb-search"]}
        [event] = _audit(c)
        assert event["actor"] == "team-a" and event["details"]["created"] is True
        assert event["details"]["after"]["policy_fallbacks"] == {"default": "qwen2.5:0.5b"}


def test_new_registrations_default_to_enforced_internal(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        r = c.post("/api/agents", json={"name": "a", "kind": "chatbot", "declared_models": {"default": "qwen3:8b"}})
        assert r.json()["governance"]["enforcement_mode"] == "enforce"
        assert r.json()["governance"]["data_classification"] == "internal"


def test_setting_an_agent_below_the_org_minimum_is_refused(settings, file_session_factory):
    from tests.control.helpers import promote_governance

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        agent = c.post("/api/agents", json={"name": "a", "kind": "chatbot",
                                            "declared_models": {"default": "qwen3:8b"}}).json()
        # add-external-agent-policy-specs: governance is no longer changed through settings
        r = c.patch(f"/api/agents/{agent['id']}", json={"enforcement_mode": "monitor"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "governance_in_spec"
        r = promote_governance(c, agent["id"], enforcement_mode="monitor")
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_spec"
        assert r.json()["detail"]["errors"][0]["rule"] == "below_org_minimum"
        assert "enforce" in r.json()["detail"]["errors"][0]["message"]
        # with the floor lowered, the revision is accepted and its promotion audited
        policy = c.get("/api/harness/org-policy").json()["policy"]
        policy["min_external_enforcement"] = "monitor"
        assert c.put("/api/harness/org-policy", json={"policy": json.dumps(policy)}).status_code == 200
        r = promote_governance(c, agent["id"], enforcement_mode="monitor")
        assert r.status_code == 200, r.text
        assert c.get(f"/api/agents/{agent['id']}").json()["governance"]["enforcement_mode"] == "monitor"
        events = c.get("/api/harness/audit", params={"target_type": "agent"}).json()
        actions = [e["action"] for e in (events if isinstance(events, list) else events.get("events", []))]
        assert "revision.promote" in actions


def test_invalid_governance_is_refused_before_anything_is_written(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        for over, code in [({"policy_fallbacks": {"nope": "qwen3:8b"}}, "invalid_settings"),
                           ({"connector_allowlist": ["missing"]}, "invalid_settings")]:
            r = c.post("/api/agents", json={"name": "a", "kind": "chatbot",
                                            "declared_models": {"default": "qwen3:8b"}, **over})
            assert r.status_code == 422 and r.json()["detail"]["code"] == code, r.text
        assert c.get("/api/agents").json() == []


def test_a_hosted_agents_governance_comes_from_its_spec(settings, file_session_factory):
    from tests.harness import specs

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        r = c.post("/api/harness/agents", json={"spec": specs.chatbot()})
        assert r.status_code == 201, r.text
        hosted = r.json()
        assert c.get(f"/api/agents/{hosted['id']}").json()["governance"] is None
        r = c.patch(f"/api/agents/{hosted['id']}", json={"data_classification": "restricted"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "managed_by_spec"


def test_raising_the_floor_shows_its_impact_first_and_enforces_agents_left_below_it(settings, file_session_factory):
    """Spec scenario "Raising the floor shows its impact first" (design.md D5)."""
    from app.models import ControlDecision

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        policy = c.get("/api/harness/org-policy").json()["policy"]
        policy["min_external_enforcement"] = "monitor"
        assert c.put("/api/harness/org-policy", json={"policy": json.dumps(policy)}).status_code == 200
        a = c.post("/api/agents", json={"name": "watched", "kind": "chatbot", "declared_models": {"default": "x:1"},
                                        "enforcement_mode": "monitor"}).json()
        with file_session_factory() as s:
            s.add(ControlDecision(agent_id=a["id"], runtime="external", kind="model", decision="allow",
                                  would_decision="deny", mode="monitor", reason="", reasons={}, policies=[]))
            s.commit()
        policy["min_external_enforcement"] = "enforce"
        r = c.put("/api/harness/org-policy", json={"policy": json.dumps(policy)})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "enforcement_impact"
        assert r.json()["detail"]["impact"] == [{"agent_id": a["id"], "agent": "watched", "would_deny": 1}]
        r = c.put("/api/harness/org-policy", json={"policy": json.dumps(policy), "accept_impact": True})
        assert r.status_code == 200
        # the agent stays `monitor` in its governance, but the control plane now enforces it
        from app.control.governance import effective_mode
        from app.harness.org_policy import current_baseline
        from app.models import Agent

        with file_session_factory() as s:
            agent = s.get(Agent, a["id"])
            assert agent.enforcement_mode == "monitor" and effective_mode(agent, current_baseline(s)) == "enforce"
