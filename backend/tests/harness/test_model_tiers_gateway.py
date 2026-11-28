"""`add-tiered-model-routing` tasks 2.1-2.2: each tier of a tiered slot has its own gateway group, the scoped key
covers them all, staged tiers get candidate groups, and a tier dropped by a promotion is cleaned up (spec
`gateway-model-sync`, "Each tier of a tiered slot is synced to its own gateway group"; design.md D2)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.fakes import FakeOllama
from tests.harness import specs
from tests.harness.fakes import FakeGateway, Reply, classifier_transport, settings
from tests.test_gateway_sync import _MockGateway, _patch_gateway

ACTOR = {"X-Actor": "alice"}


@pytest.fixture
def admin(monkeypatch):
    gw = _MockGateway()
    _patch_gateway(monkeypatch, gw)
    return gw


@pytest.fixture
def chat():
    return FakeGateway(lambda body: Reply(f"answer from {body['model']}", model="ollama_chat/qwen3:8b"))


@pytest.fixture
def client(session_factory, admin, chat):
    app = create_app(settings(), ollama=FakeOllama(), session_factory=session_factory,
                     harness_gateway_transport=chat.transport, harness_classifier_transport=classifier_transport({}))
    with TestClient(app) as c:
        yield c


def _groups(admin) -> set[str]:
    return {m["model_name"] for m in admin.db_models.values()}


def _minted(admin) -> list[list[str]]:
    return [body["models"] for method, path, body in admin.calls if path == "/key/generate"]


def _register(client, spec):
    r = client.post("/api/harness/agents", json={"spec": spec}, headers=ACTOR)
    assert r.status_code == 201, r.text
    return r.json()


def _revise_and_stage(client, aid, spec, number):
    assert client.post(f"/api/harness/agents/{aid}/revisions", json={"spec": spec}, headers=ACTOR).status_code == 201
    assert client.post(f"/api/harness/agents/{aid}/revisions/{number}/stage", headers=ACTOR).status_code == 200


def test_three_tiers_three_groups_one_key(client, admin):
    slot = specs.tiered_slot(tiers={"low": "qwen2.5:7b", "medium": "qwen3:8b",
                                    "high": {"model": "gemma4:e4b", "fallback": "qwen3:8b"}})
    out = _register(client, specs.chatbot("support-bot", models={"default": slot}))
    tier_groups = {"support-bot__default__low", "support-bot__default__medium", "support-bot__default__high",
                   "support-bot__default__high__fallback"}
    assert _groups(admin) == tier_groups
    assert set(_minted(admin)[-1]) == tier_groups
    assert out["gateway_key_mint"]["status"] == "ok"
    litellm = {m["model_name"]: m["litellm_params"]["model"] for m in admin.db_models.values()}
    assert litellm["support-bot__default__low"] == "ollama_chat/qwen2.5:7b"
    assert litellm["support-bot__default__high"] == "ollama_chat/gemma4:e4b"


def test_staged_tier_changes_get_candidate_groups(client, admin):
    out = _register(client, specs.tiered_chatbot("support-bot"))
    slot = specs.tiered_slot(tiers={**specs.TIERS_3, "high": "qwen3:14b"})
    _revise_and_stage(client, out["id"], specs.chatbot("support-bot", models={"default": slot}), 2)
    candidates = {g for g in _groups(admin) if "__candidate__" in g}
    assert candidates == {"support-bot__candidate__default__high"}  # only the changed tier
    assert set(_minted(admin)[-1]) >= candidates


def test_a_tier_removed_on_promotion_is_cleaned_up(client, admin):
    out = _register(client, specs.tiered_chatbot("support-bot"))
    assert "support-bot__default__high" in _groups(admin)
    two = specs.tiered_slot(tiers={"low": "qwen2.5:7b", "medium": "qwen3:8b"}, thresholds=[0.4])
    _revise_and_stage(client, out["id"], specs.chatbot("support-bot", models={"default": two}), 2)
    r = client.post(f"/api/harness/agents/{out['id']}/revisions/2/promote", headers=ACTOR)
    assert r.status_code == 200 and r.json()["status"] == "promoted", r.text
    assert _groups(admin) == {"support-bot__default__low", "support-bot__default__medium"}
    assert "support-bot__default__high" not in _minted(admin)[-1]
    agent = client.get(f"/api/agents/{out['id']}").json()
    assert set(agent["declared_models"]) == {"default__low", "default__medium"}


def test_an_untiered_slot_keeps_its_group_name_and_switching_to_tiers_replaces_it(client, admin):
    out = _register(client, specs.chatbot("support-bot"))
    assert _groups(admin) == {"support-bot__default"}
    _revise_and_stage(client, out["id"], specs.tiered_chatbot("support-bot"), 2)
    client.post(f"/api/harness/agents/{out['id']}/revisions/2/promote", headers=ACTOR)
    assert _groups(admin) == {"support-bot__default__low", "support-bot__default__medium", "support-bot__default__high"}
