"""`add-config-first-agent-harness` tasks 10.1, 10.2, 10.3 and 10.8: every reference spec registers and validates
against platform state, the knowledge-base connector is listed through the registry, the Q&A and classification
examples behave as specified, and `make harness-seed` is idempotent."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.harness import seed as seed_mod
from app.harness.validate import validate_document
from app.main import create_app
from app.models import HarnessRun
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, make_hosted, runtime, settings
from tests.test_gateway_sync import _MockGateway, _patch_gateway


@pytest.fixture
def seeded(session, monkeypatch):
    _patch_gateway(monkeypatch, _MockGateway())
    created = seed_mod.seed(session, settings(), log=lambda *_: None)
    session.commit()
    return created


def test_seed_registers_everything_and_is_idempotent(session, seeded):
    assert seeded["providers"] == ["classifier_model"]
    assert seeded["connectors"] == ["kb-search", "helpdesk"]
    assert seeded["agents"] == [
        "chatbot-agent-hosted", "reasoning-agent-hosted", "classifier-router-agent-hosted",
        "ticket-classifier-hosted", "release-notes-writer-hosted", "help-center-qa-hosted",
        # add-tiered-model-routing: the tiered reference pattern, after the six existing reference agents
        "chatbot-tiered", "reasoning-tiered", "default-router-agent",
    ]
    again = seed_mod.seed(session, settings(), log=lambda *_: None)
    assert again == {"providers": [], "connectors": [], "agents": []}


@pytest.mark.parametrize("name", seed_mod.ORDER)
def test_every_reference_spec_validates_against_platform_state(session, seeded, name):
    report = validate_document(session, specs.reference(name), agent_name=specs.reference(name)["name"])
    assert report.ok, report.as_dict()


def test_the_kb_connector_is_listed_through_the_registry(session_factory, seeded):
    client = TestClient(create_app(settings(), ollama=FakeOllama(), session_factory=session_factory))
    tools = client.get("/api/harness/connectors/kb-search/tools").json()["tools"]
    assert [(t["name"], t["allowed"]) for t in tools] == [("search", True)]


async def test_the_qa_example_answers_from_retrieved_context(session, session_factory, seeded):
    from sqlalchemy import select

    from app.models import Agent

    agent = session.scalar(select(Agent).where(Agent.name == "help-center-qa-hosted"))
    gw = FakeGateway([Reply("Use 'Forgot password' on the sign-in page.")])
    result = await runtime(session_factory, gw).invoke(agent.id, "How do I reset my password?")
    assert result.status == "ok"
    with session_factory() as s:
        spans = s.get(HarnessRun, result.run_id).spans
    assert [sp["name"] for sp in spans] == ["kb-search.search", "gen_ai.chat"]  # the connector and its tool
    passage = spans[0]["result"]
    assert "[accounts.md]" in passage and "Forgot password" in passage
    prompt = gw.requests[0]["messages"][-1]["content"]
    assert passage in prompt and "How do I reset my password?" in prompt


async def test_the_classification_example_rejects_an_out_of_set_label(session, session_factory):
    agent = make_hosted(session, specs.reference("classification"))
    gw = FakeGateway([Reply("probably a refund thing"), Reply("refunds")])
    result = await runtime(session_factory, gw).invoke(agent.id, "I was charged twice")
    assert result.status == "denied" and "'ticket-labels'" in result.error
    assert len(gw.requests) == 2


async def test_the_generation_example_redacts_personal_data(session, session_factory):
    agent = make_hosted(session, specs.reference("generation"))
    gw = FakeGateway([Reply("- Fixed login for bob@example.org on api.internal.example.com")])
    result = await runtime(session_factory, gw).invoke(agent.id, "notes please")
    assert result.output == "- Fixed login for [REDACTED_EMAIL] on [internal host]"


def test_seed_reuses_an_existing_classifier_model_registration(session, monkeypatch):
    from app import repo

    _patch_gateway(monkeypatch, _MockGateway())
    existing = repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                                    base_url="http://10.0.0.5:8765", ack_at=None)
    session.commit()
    created = seed_mod.seed(session, settings(), log=lambda *_: None)
    session.commit()
    assert created["providers"] == []  # reused, not duplicated
    session.expire_all()
    provider = repo.get_provider_by_name(session, "classifier_model")
    assert provider.id == existing.id and provider.base_url == "http://10.0.0.5:8765"
    assert [(m.model_id, m.classification) for m in provider.models] == [("classifier_model", True)]
    assert repo.get_provider_by_name(session, "context-classifier") is None
    seed_mod.seed(session, settings(), log=lambda *_: None)
    session.expire_all()
    assert len(repo.get_provider_by_name(session, "classifier_model").models) == 1
