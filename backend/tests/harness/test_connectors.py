"""`add-config-first-agent-harness` tasks 6.2, 6.4 and 6.5 (plus the kb_search unit tests of 10.2): the MCP connector
client against real stdio servers - the reference knowledge base and a
deliberately flaky test server - and the runtime's mediation of tool calls (spec `agent-harness-connectors`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.harness import connectors
from app.harness.connectors import ConnectorError, ConnectorTarget, call_tool
from app.main import create_app
from app.models import AgentTurn, HarnessRun
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, make_hosted, runtime

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from harness.connectors.kb_search import server as kb  # noqa: E402

FLAKY_CFG = {"interpreter": "backend", "args": ["-m", "tests.harness.mcp_servers.flaky_server"], "cwd": "backend"}
FLAKY_TOOLS = ("echo", "slow", "crash", "credential_fingerprint", "env_names")


def flaky(**over) -> ConnectorTarget:
    base = dict(name="flaky", transport="mcp_stdio", config=FLAKY_CFG, tools=FLAKY_TOOLS, credential_env={},
                timeout_s=20.0, enabled=True)
    base.update(over)
    return ConnectorTarget(**base)


# ------------------------------------------------------------------ 6.2 client
async def test_a_slow_tool_times_out():
    with pytest.raises(ConnectorError, match="timed out after 1s"):
        await call_tool(flaky(timeout_s=1.0), "slow", {"seconds": 10})


async def test_a_crashing_connector_fails_one_call_only_and_restarts_next_time():
    target = flaky()
    with pytest.raises(ConnectorError, match="failed during 'crash'"):
        await call_tool(target, "crash", {})
    assert await call_tool(target, "echo", {"text": "again"}) == "echo: again"


async def test_the_connector_environment_is_scrubbed_and_credentials_are_resolved(monkeypatch):
    monkeypatch.setenv("KB_SECRET_TOKEN", "s3cr3t-value")
    monkeypatch.setenv("UNRELATED_PLATFORM_SECRET", "nope")
    target = flaky(credential_env={"API_TOKEN": "${KB_SECRET_TOKEN}"})
    names = set((await call_tool(target, "env_names", {})).split(","))
    assert "API_TOKEN" in names and "UNRELATED_PLATFORM_SECRET" not in names and "KB_SECRET_TOKEN" not in names
    assert (await call_tool(target, "credential_fingerprint", {"name": "API_TOKEN"})).startswith("sha256:")


async def test_a_missing_credential_variable_fails_clearly(monkeypatch):
    monkeypatch.delenv("NOT_SET_ANYWHERE", raising=False)
    with pytest.raises(ConnectorError, match="NOT_SET_ANYWHERE is not set"):
        await call_tool(flaky(credential_env={"X": "${NOT_SET_ANYWHERE}"}), "echo", {"text": "x"})


async def test_disabled_or_unlisted_tools_never_reach_the_process():
    with pytest.raises(ConnectorError, match="disabled"):
        await call_tool(flaky(enabled=False), "echo", {"text": "x"})
    with pytest.raises(ConnectorError, match="allowlist"):
        await call_tool(flaky(tools=("echo",)), "env_names", {})


# ------------------------------------------------------------------ 6.4 runtime mediation
def _qa(name="qa-bot", **over):
    return specs.pipeline(
        name=name,
        profile="qa",
        steps=[
            {"id": "fetch", "type": "tool", "connector": "flaky", "tool": "echo", "arguments": {"text": "{input}"}},
            {"id": "answer", "type": "llm", "model": "generation", "prompt": "{steps.fetch.output}"},
        ],
        connectors=[{"name": "flaky", "tools": ["echo"]}],
        **over,
    )


def _register(session, **over):
    data = dict(name="flaky", transport="mcp_stdio", stdio=FLAKY_CFG, tools=list(FLAKY_TOOLS))
    data.update(over)
    connectors.create(session, connectors.ConnectorIn(**data), actor="t")
    session.commit()


async def test_a_tool_step_is_recorded_as_a_tool_span(session, session_factory):
    _register(session)
    agent = make_hosted(session, _qa())
    gw = FakeGateway([Reply("answered")])
    result = await runtime(session_factory, gw).invoke(agent.id, "hello")
    assert result.status == "ok"
    assert gw.requests[0]["messages"][-1]["content"] == "echo: hello"
    with session_factory() as s:
        spans = s.get(HarnessRun, result.run_id).spans
    assert spans[0]["name"] == "flaky.echo" and spans[0]["args"] == {"text": "hello"} and spans[0]["result"] == "echo: hello"
    assert result.usage["tool_calls"] == 1


async def test_a_disabled_connector_fails_the_turn_without_calling_a_tool(session, session_factory):
    _register(session, enabled=False)
    agent = make_hosted(session, _qa())
    gw = FakeGateway([])
    result = await runtime(session_factory, gw).invoke(agent.id, "hello")
    assert result.status == "error" and "connector 'flaky' is disabled" in result.error
    assert gw.requests == []


async def test_a_tool_not_on_the_allowlist_is_refused_and_recorded_as_a_deny(session, session_factory):
    _register(session, tools=["slow"])
    agent = make_hosted(session, _qa())
    result = await runtime(session_factory, FakeGateway([])).invoke(agent.id, "hello")
    assert result.status == "error" and "allowlist" in result.error
    assert result.decisions == [
        {**result.decisions[0], "hook": "pre_tool", "policy_id": "connector_allowlist", "decision": "deny"}
    ]


async def test_a_slow_tool_times_out_and_fails_the_turn(session, session_factory):
    _register(session, timeout_s=1.0)
    spec = _qa()
    spec["driver"]["steps"][0] = {"id": "fetch", "type": "tool", "connector": "flaky", "tool": "slow",
                                  "arguments": {"seconds": 10}}
    spec["connectors"] = [{"name": "flaky", "tools": ["slow"]}]
    agent = make_hosted(session, spec)
    result = await runtime(session_factory, FakeGateway([])).invoke(agent.id, "hello")
    assert result.status == "error" and "timed out" in result.error


async def test_tool_budget_and_tool_policies_apply(session, session_factory):
    _register(session)
    spec = _qa(policies=[{"id": "pii", "type": "pii", "hooks": ["pre_tool", "post_tool"]}])
    agent = make_hosted(session, spec)
    gw = FakeGateway([Reply("ok")])
    await runtime(session_factory, gw).invoke(agent.id, "mail a@b.co")
    assert gw.requests[0]["messages"][-1]["content"] == "echo: mail [REDACTED_EMAIL]"

    capped = make_hosted(session, _qa(name="qa-capped", budgets={"max_tool_calls": 0}))
    result = await runtime(session_factory, FakeGateway([])).invoke(capped.id, "x")
    assert result.status == "budget_exceeded" and "max_tool_calls" in result.error


# ------------------------------------------------------------------ 6.5 credentials never leak
async def test_a_resolved_credential_never_appears_in_spans_runs_or_api_responses(session, session_factory, monkeypatch):
    secret = "s3cr3t-credential-value-xyz"
    monkeypatch.setenv("FLAKY_TOKEN", secret)
    _register(session, credential_env={"API_TOKEN": "${FLAKY_TOKEN}"})
    spec = _qa()
    spec["driver"]["steps"][0] = {"id": "fetch", "type": "tool", "connector": "flaky", "tool": "credential_fingerprint",
                                  "arguments": {"name": "API_TOKEN"}}
    spec["connectors"] = [{"name": "flaky", "tools": ["credential_fingerprint"]}]
    agent = make_hosted(session, spec)
    result = await runtime(session_factory, FakeGateway([Reply("ok")])).invoke(agent.id, "go")
    assert result.status == "ok"
    with session_factory() as s:
        run = s.get(HarnessRun, result.run_id)
        assert run.spans[0]["result"].startswith("sha256:")  # the credential reached the process...
        turn = s.get(AgentTurn, result.turn_id)
        blobs = [json.dumps(result.as_dict()), json.dumps(run.spans), json.dumps(run.decisions), json.dumps(run.usage),
                 turn.input, turn.output or ""]
    client = TestClient(create_app(__import__("tests.harness.fakes", fromlist=["settings"]).settings(),
                                   ollama=FakeOllama(), session_factory=session_factory))
    blobs += [client.get("/api/harness/connectors").text, client.get("/api/harness/connectors/flaky").text,
              client.get(f"/api/harness/agents/{agent.id}/runs").text,
              client.get(f"/api/harness/agents/{agent.id}/runs/{result.run_id}").text,
              client.get("/api/harness/audit").text]
    for blob in blobs:
        assert secret not in blob  # ...but never into anything recorded or returned


# ------------------------------------------------------------------ 10.2 kb_search unit tests
def test_kb_search_finds_the_answering_passage():
    results = kb.search_passages("How do I reset my password?")
    assert results[0][0] == "accounts.md" and "Forgot password" in results[0][1]


def test_kb_search_ranks_by_distinct_terms_and_limits_results():
    results = kb.search_passages("duplicate charge refund billing", top_k=2)
    assert len(results) == 2 and results[0][0] == "billing.md" and "duplicate" in results[0][1]


def test_kb_search_handles_no_match_and_stopword_only_queries():
    assert kb.format_results(kb.search_passages("zebra quantum xylophone")) == "No matching passages found."
    assert kb.search_passages("what is the") == []


def test_kb_search_respects_a_custom_corpus(tmp_path):
    (tmp_path / "a.md").write_text("# T\n\nThe launch code is in the blue folder.")
    assert kb.search_passages("launch code", folder=tmp_path)[0][0] == "a.md"


# ------------------------------------------------------------------ add-human-handoff-ledger 5.3 reference helpdesk
async def test_the_helpdesk_connector_opens_numbered_tickets(tmp_path, monkeypatch):
    from harness.connectors.helpdesk import server as helpdesk

    db = tmp_path / "helpdesk.db"
    monkeypatch.setenv("HELPDESK_DB", str(db))
    target = ConnectorTarget(
        name="helpdesk", transport="mcp_stdio",
        config={"interpreter": "backend", "args": ["-m", "harness.connectors.helpdesk.server"], "cwd": "."},
        tools=("create_ticket",), credential_env={"HELPDESK_DB": "${HELPDESK_DB}"}, timeout_s=30.0, enabled=True)
    args = {"handoff_id": "h-1", "destination": "billing-support", "reason": "duplicate charge",
            "conversation": "user: charged twice", "session_id": "s-1", "trace_id": "ab" * 16}
    first = json.loads(await call_tool(target, "create_ticket", args))
    second = json.loads(await call_tool(target, "create_ticket", {**args, "handoff_id": "h-2"}))
    assert (first["id"], second["id"]) == ("HD-1", "HD-2")
    ticket = helpdesk.find("HD-1", db)
    assert (ticket["handoff_id"], ticket["session_id"], ticket["trace_id"]) == ("h-1", "s-1", "ab" * 16)


def test_the_events_script_reports_picked_up_then_resolved_for_a_ticket(tmp_path, monkeypatch):
    import importlib.util

    import httpx
    from harness.connectors.helpdesk import server as helpdesk

    monkeypatch.setenv("HELPDESK_DB", str(tmp_path / "helpdesk.db"))
    helpdesk.create("h-9", "billing-support", "r", "c", run_id="run-9")
    spec = importlib.util.spec_from_file_location("helpdesk_events", ROOT / "scripts" / "helpdesk_events.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    posted = []
    monkeypatch.setattr(httpx, "post", lambda url, json, headers, timeout: posted.append((url, json, headers))
                        or httpx.Response(201, json={}))
    assert script.main(["--token", "dt", "--ticket", "HD-1"]) == 0
    assert [(u.rsplit("/api", 1)[1], b["type"], b["external_ref"]) for u, b, _ in posted] == [
        ("/control/v1/handoffs/h-9/events", "picked_up", "HD-1"), ("/control/v1/handoffs/h-9/events", "resolved", "HD-1")]
    assert posted[0][2] == {"Authorization": "Bearer dt"}
    posted.clear()
    assert script.main(["--token", "dt", "--ticket", "HD-1", "--reply", "Refunded."]) == 0
    assert [(b["type"], b.get("message")) for _, b, _ in posted] == [("picked_up", None), ("replied", "Refunded.")]
    # every event sends back the run id the ticket was opened with, so the platform can check the reply's target
    assert {b["run_id"] for _, b, _ in posted} == {"run-9"}
