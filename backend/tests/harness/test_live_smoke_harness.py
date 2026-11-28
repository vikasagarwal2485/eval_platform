"""`add-config-first-agent-harness` task 12.2: opt-in live smoke test of the hosted reference agents against a real
gateway, Ollama and context classifier - the hosted counterpart of `tests/test_live_smoke_gateway.py`.

Skipped unless all of these are set (the default test run never needs live services):

    EVAL_LIVE_GATEWAY_URL=http://localhost:4000      # a running gateway (gateway/README.md)
    EVAL_GATEWAY_ADMIN_KEY=sk-...                    # its admin key, so groups can be synced and keys minted
    EVAL_LIVE_CLASSIFIER_URL=http://127.0.0.1:8765   # the context classifier
    backend/.venv/bin/pytest backend/tests/harness/test_live_smoke_harness.py -s

It registers the reference chatbot, reasoning and router specs (plus the routing-rules connector and the classifier
provider) through the API, invokes the router with a spam, a simple and a reasoning input, and asserts that each
turn is recorded - and evaluated - under the right agent.
"""

from __future__ import annotations

import os
import time

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.harness import specs


def _live() -> dict:
    env = {k: os.environ.get(k, "").strip() for k in ("EVAL_LIVE_GATEWAY_URL", "EVAL_GATEWAY_ADMIN_KEY",
                                                       "EVAL_LIVE_CLASSIFIER_URL")}
    missing = [k for k, v in env.items() if not v]
    if missing:
        pytest.skip(f"live harness smoke test: set {', '.join(missing)} to run it")
    return env


def _wait(predicate, timeout=180.0, every=1.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(every)
    raise AssertionError("timed out waiting for the live services")


def test_reference_router_routes_live_traffic_to_the_right_hosted_agents(session_factory):
    env = _live()
    settings = Settings(gateway_url=env["EVAL_LIVE_GATEWAY_URL"], playground_secret_key="live-smoke-secret",
                        ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
                        gateway_sync_timeout_s=30.0)
    with TestClient(create_app(settings, session_factory=session_factory)) as c:
        assert c.post("/api/providers", json={"kind": "custom", "name": "classifier_model",
                                              "base_url": env["EVAL_LIVE_CLASSIFIER_URL"]}).status_code in (200, 201)
        c.post("/api/harness/connectors", json={
            "name": "routing-rules", "transport": "mcp_stdio",
            "stdio": {"interpreter": "backend", "args": ["-m", "harness.connectors.routing_mcp.server"], "cwd": "."},
            "tools": ["resolve_route"]})
        ids = {}
        for name in ("chatbot", "reasoning", "router"):
            r = c.post("/api/harness/agents", json={"spec": specs.reference(name)})
            assert r.status_code == 201, r.text
            assert r.json()["gateway_key_mint"]["status"] == "ok", r.json()["gateway_key_mint"]
            ids[name] = r.json()["id"]
        # an evaluator other than the agents' own models, so turns get evaluated
        for name in ("chatbot", "reasoning"):
            c.patch(f"/api/agents/{ids[name]}", json={"eval_config": {"evaluators": ["gemma4:e4b"], "quiet_period_s": 0}})

        cases = [
            ("WIN A FREE CRUISE!!! Click now to claim your prize $$$", "router"),
            ("What is the capital of Finland?", "chatbot"),
            ("What is 17 * 23? Show your working.", "reasoning"),
        ]
        for text, expected_owner in cases:
            res = c.post(f"/api/harness/agents/{ids['router']}/invoke", json={"input": text}).json()
            assert res["status"] == "ok", res
            run = c.get(f"/api/harness/agents/{ids['router']}/runs/{res['run_id']}").json()
            if expected_owner == "router":
                assert run["spans"][-1]["name"] == "short_circuit"
                assert not run["children"]
            else:
                assert run["children"][0]["agent_id"] == ids[expected_owner]
                turns = c.get(f"/api/agents/{ids[expected_owner]}/turns").json()
                assert turns and turns[0]["status"] == "ok"

        for name in ("chatbot", "reasoning"):
            def evaluated(agent_id=ids[name]):
                turns = c.get(f"/api/agents/{agent_id}/turns").json()
                latest = turns[0].get("latest_evaluation") if turns else None
                return latest and latest["status"] in ("done", "skipped", "error")

            _wait(evaluated)
