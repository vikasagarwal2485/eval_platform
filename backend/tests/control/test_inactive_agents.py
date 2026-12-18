"""An inactive (paused) agent - external or hosted - runs nothing: no model, tool or route call through the control
plane, no Test console run, no spawn and no hosted invocation, until it is activated again."""

from __future__ import annotations

from app import repo
from tests.control.test_decide_api import TOKEN, _agent, _decide, _row, setup  # noqa: F401, F811  (fixture)
from tests.control.test_external_test_runs import _eligible, _fake_spawn
from tests.control.test_tools import KB
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.test_harness_api import ACTOR, admin, chat, client  # noqa: F401, F811  (fixtures)
from tests.helpers import new_client


def _set(session_factory, agent_id, status):
    with session_factory() as s:
        repo.set_agent_status(s, agent_id, status)
        s.commit()


def test_an_inactive_agents_model_call_is_refused_even_in_monitor_mode(setup, session_factory):  # noqa: F811
    aid, name = _agent(session_factory, mode="monitor")
    _set(session_factory, aid, "paused")
    out = _decide(setup, aid, f"{name}__default", "hi")
    assert (out["decision"], out["code"], out["mode"]) == ("deny", "agent_paused", "enforce")
    assert "inactive" in out["reason"] and out["messages"] is None
    assert _row(session_factory, out["decision_id"]).decision == "deny"  # recorded in the ledger
    _set(session_factory, aid, "active")
    assert _decide(setup, aid, f"{name}__default", "hi")["decision"] == "allow"


def test_an_inactive_agent_can_neither_call_nor_list_tools(settings, file_session_factory):
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        assert c.post("/api/harness/connectors", json=KB).status_code == 201
        r = c.post("/api/agents", json={"name": "with-kb", "kind": "chatbot",
                                        "declared_models": {"default": "qwen3:8b"}, "connector_allowlist": ["kb-search"]})
        a = r.json()
        auth = {"Authorization": f"Bearer {a['token']}"}
        assert c.post(f"/api/agents/{a['id']}/pause").status_code == 200
        r = c.post("/api/control/v1/connectors/kb-search/tools/search", json={"arguments": {"query": "x"}},
                   headers=auth)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_paused"
        [refused] = c.get(f"/api/agents/{a['id']}/control/decisions?kind=tool").json()
        assert (refused["decision"], refused["code"]) == ("deny", "agent_paused")
        r = c.get("/api/control/v1/connectors", headers=auth)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_paused"
        assert c.post(f"/api/agents/{a['id']}/resume").status_code == 200
        assert c.get("/api/control/v1/connectors", headers=auth).status_code == 200


async def test_an_inactive_router_cannot_route(session):
    import pytest

    from app.control.routing import RouteRejected, route_external
    from tests.control.helpers import external_agent
    from tests.harness.fakes import settings

    router = external_agent(session, "paused-router", kind="router")
    router.control_key_enc = b"x"
    router.status = "paused"
    session.flush()
    with pytest.raises(RouteRejected) as exc:
        await route_external(session, router, "hi", settings=settings())
    assert (exc.value.status, exc.value.code) == (403, "agent_paused")


def test_an_inactive_external_agent_has_no_test_console_run_or_spawn(settings, file_session_factory, monkeypatch):
    from app.models import ExternalTestRun

    spawned = []
    with new_client(settings, file_session_factory, FakeOllama()) as c:
        a = _eligible(c, file_session_factory)
        _fake_spawn(monkeypatch, file_session_factory, lambda *args: spawned.append(args))
        assert c.post(f"/api/agents/{a['id']}/pause").status_code == 200
        r = c.post(f"/api/agents/{a['id']}/test-runs", json={"input": "hi"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agent_paused"
        r = c.post(f"/api/agents/{a['id']}/playground/spawn", json={"task": "hi"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "agent_paused"
    assert spawned == []
    with file_session_factory() as s:
        assert s.query(ExternalTestRun).count() == 0  # refused before any record


def test_an_inactive_hosted_agent_is_not_invoked_live_or_in_test(client):  # noqa: F811 - the fixture
    r = client.post("/api/harness/agents", json={"spec": specs.chatbot()}, headers=ACTOR)
    agent_id = r.json()["id"]
    assert client.post(f"/api/agents/{agent_id}/pause", headers=ACTOR).status_code == 200
    for mode in ("live", "test"):
        r = client.post(f"/api/harness/agents/{agent_id}/invoke", json={"input": "hi", "mode": mode})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "agent_paused", (mode, r.text)
        assert "inactive" in r.json()["detail"]["message"]
    assert client.post(f"/api/agents/{agent_id}/resume", headers=ACTOR).status_code == 200
    assert client.post(f"/api/harness/agents/{agent_id}/invoke", json={"input": "hi"}).status_code == 200
