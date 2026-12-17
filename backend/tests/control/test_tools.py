"""add-shared-control-plane task 4.3: external agents call registered connectors through the control plane, using
the real `kb-search` connector."""

from __future__ import annotations

from tests.fakes import FakeOllama
from tests.helpers import new_client

KB = {"name": "kb-search", "transport": "mcp_stdio", "tools": ["search"],
      "stdio": {"interpreter": "backend", "args": ["-m", "harness.connectors.kb_search.server"], "cwd": "."}}


def _register(c, name, connectors):
    r = c.post("/api/agents", json={"name": name, "kind": "chatbot", "declared_models": {"default": "qwen3:8b"},
                                    "connector_allowlist": connectors})
    assert r.status_code == 201, r.text
    return r.json()


def test_a_permitted_tool_call_and_one_outside_the_allowlist(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        assert c.post("/api/harness/connectors", json=KB).status_code == 201
        allowed = _register(c, "with-kb", ["kb-search"])
        auth = {"Authorization": f"Bearer {allowed['token']}"}
        r = c.post("/api/control/v1/connectors/kb-search/tools/search",
                   json={"arguments": {"query": "How long are invoices retained?"}, "turn_id": "t1"}, headers=auth)
        assert r.status_code == 200, r.text
        assert "retain" in r.json()["result"].lower()
        decisions = c.get(f"/api/agents/{allowed['id']}/control/decisions?kind=tool").json()
        assert [(d["group"], d["decision"], d["turn_id"]) for d in decisions] == [("kb-search.search", "allow", "t1")]

        other = _register(c, "without-kb", [])
        r = c.post("/api/control/v1/connectors/kb-search/tools/search", json={"arguments": {"query": "x"}},
                   headers={"Authorization": f"Bearer {other['token']}"})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "connector_not_allowed"
        assert "allowlist" in r.json()["detail"]["message"]
        [refused] = c.get(f"/api/agents/{other['id']}/control/decisions").json()
        assert refused["decision"] == "deny"

        r = c.post("/api/control/v1/connectors/kb-search/tools/drop_tables", json={}, headers=auth)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "connector_allowlist"
        assert c.post("/api/control/v1/connectors/kb-search/tools/search", json={}).status_code == 401


def test_tool_arguments_are_redacted_by_the_agents_revision_before_the_connector_sees_them(
        settings, file_session_factory):
    """add-external-agent-policy-specs: the revision's `pre_tool` policy redacts the query; the connector list comes
    from the revision, so a connector it drops is refused."""
    from tests.control.helpers import promote_governance

    with new_client(settings, file_session_factory, FakeOllama()) as c:
        assert c.post("/api/harness/connectors", json=KB).status_code == 201
        agent = _register(c, "with-kb", ["kb-search"])
        auth = {"Authorization": f"Bearer {agent['token']}"}
        pii = {"id": "request-pii", "type": "pii", "hooks": ["pre_tool"], "action": "redact",
               "config": {"types": ["email"]}}
        assert promote_governance(c, agent["id"], policies=[pii]).status_code == 200
        r = c.post("/api/control/v1/connectors/kb-search/tools/search",
                   json={"arguments": {"query": "refund to jane@example.com"}, "turn_id": "t1"}, headers=auth)
        assert r.status_code == 200, r.text
        assert r.json()["decision"] == "redact"
        assert r.json()["redactions"] == [{"hook": "pre_tool", "policy_id": "request-pii", "source": "agent",
                                           "type": "email", "count": 1}]
        [row] = c.get(f"/api/agents/{agent['id']}/control/decisions?kind=tool").json()
        assert row["decision"] == "redact"

        assert promote_governance(c, agent["id"], connectors=[], policies=[]).status_code == 200
        r = c.post("/api/control/v1/connectors/kb-search/tools/search", json={"arguments": {"query": "x"}},
                   headers=auth)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "connector_not_allowed"
