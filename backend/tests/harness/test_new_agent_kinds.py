"""`add-config-first-agent-harness` task 1.4: the `classification`, `qa` and `generation` kinds register as external
agents and are evaluated against their own built-in rubric."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.eval_context import BUILTIN_RUBRICS, resolve_rubric
from app.main import create_app
from app.models import Agent
from tests.fakes import FakeOllama


@pytest.fixture
def client(settings, session_factory):
    return TestClient(create_app(settings, ollama=FakeOllama(), session_factory=session_factory))


@pytest.mark.parametrize("kind", ["classification", "qa", "generation"])
def test_registering_an_external_agent_of_each_new_kind(client, kind):
    r = client.post("/api/agents", json={"name": f"a-{kind}", "kind": kind, "declared_models": {"default": "m:1"}})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == kind
    assert body["runtime"] == "external"


@pytest.mark.parametrize("kind", ["classification", "qa", "generation"])
def test_evaluation_uses_the_kinds_own_rubric(kind):
    agent = Agent(name="x", kind=kind, rubric=None)
    assert resolve_rubric(agent) == BUILTIN_RUBRICS[kind]
    assert resolve_rubric(agent) != BUILTIN_RUBRICS["chatbot"]


def test_unknown_kind_is_still_rejected(client):
    r = client.post("/api/agents", json={"name": "z", "kind": "planner", "declared_models": {"default": "m:1"}})
    assert r.status_code == 422
