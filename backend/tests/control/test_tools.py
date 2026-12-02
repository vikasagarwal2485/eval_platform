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
