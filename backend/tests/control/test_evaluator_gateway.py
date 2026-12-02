"""route-live-evaluation-through-gateway tasks 1.1-1.2: the evaluator's gateway groups and its platform-held key."""

from __future__ import annotations

import dataclasses

import pytest

from app import repo
from app.control import evaluator
from app.core import gateway_sync as gs
from app.core.secrets import decrypt
from app.models import PlatformCredential
from tests.test_gateway_sync import _MockGateway, _patch_gateway, _settings

SECRET = "x" * 44  # replaced below by a real Fernet key


@pytest.fixture
def gw(monkeypatch):
    from cryptography.fernet import Fernet

    global SECRET
    SECRET = Fernet.generate_key().decode()
    g = _MockGateway()
    _patch_gateway(monkeypatch, g)
    evaluator.forget()
    yield g
    evaluator.forget()


def settings(**over):
    return dataclasses.replace(_settings(), playground_secret_key=SECRET, **over)


# ------------------------------------------------------------------ 1.1 groups
def test_group_names_are_readable_and_collision_safe():
    a, b = gs.evaluator_group_name("qwen2.5:0.5b"), gs.evaluator_group_name("qwen2-5-0-5b")
    assert a.startswith("eval__qwen2-5-0-5b-") and b.startswith("eval__qwen2-5-0-5b-") and a != b
    assert gs.evaluator_group_name("@ollama-main/gemma4:e4b").startswith("eval__ollama-main-gemma4-e4b-")
    assert gs.evaluator_group_name("qwen3:8b") == gs.evaluator_group_name("qwen3:8b")  # stable


def test_a_group_is_routed_like_an_agents_and_cached(session, gw):
    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ",
                         base_url="https://x.openai.azure.com", ack_at=None)
    for ref, model in (("qwen3:8b", "ollama_chat/qwen3:8b"), ("@azure-main/o3-mini", "azure/o3-mini")):
        group, result = gs.ensure_evaluator_group(session, ref, settings())
        assert result.status == "ok"
        [m] = [m for m in gw.db_models.values() if m["model_name"] == group]
        assert m["litellm_params"]["model"] == model
        assert m["litellm_params"] == gs.to_litellm_params(session, ref, None, settings())
    before = len(gw.calls)
    gs.ensure_evaluator_group(session, "qwen3:8b", settings())
    assert len(gw.calls) == before  # within the cache window: no request


def test_an_unknown_provider_is_an_error_not_a_group(session, gw):
    _, result = gs.ensure_evaluator_group(session, "@nowhere/x", settings())
    assert result.status == "error" and "nowhere" in result.detail


# ------------------------------------------------------------------ 1.2 the key
def test_the_key_is_minted_once_scoped_and_stored_encrypted(session, gw):
    group, key = evaluator.prepare(session, settings(), "qwen3:8b")
    [k] = [k for k in gw.keys.values() if k["key_alias"] == "platform-evaluator"]
    assert k["models"] == [group] and k["metadata"] == {"runtime": "evaluation", "owner": "platform"}
    row = session.query(PlatformCredential).one()
    assert decrypt(row.key_enc, secret_key=SECRET) == key and key.encode() not in row.key_enc

    again_group, again_key = evaluator.prepare(session, settings(), "qwen3:8b")
    assert (again_group, again_key) == (group, key)
    assert sum(1 for c in gw.calls if c[1] == "/key/generate") == 1


def test_a_new_evaluator_widens_the_keys_scope(session, gw):
    g1, _ = evaluator.prepare(session, settings(), "qwen3:8b")
    g2, _ = evaluator.prepare(session, settings(), "gemma4:e4b")
    [k] = [k for k in gw.keys.values() if k["key_alias"] == "platform-evaluator"]
    assert sorted(k["models"]) == sorted([g1, g2])


def test_rotation_replaces_the_key_and_is_audited(session, gw):
    _, old = evaluator.prepare(session, settings(), "qwen3:8b")
    out = evaluator.rotate(session, settings(), actor="ops")
    assert out["status"] == "ok" and "key" not in out
    [k] = [t for t, k in gw.keys.items() if k["key_alias"] == "platform-evaluator"]
    assert k != f"hash-{old}"  # the old key is gone from the gateway
    row = session.query(PlatformCredential).one()
    assert decrypt(row.key_enc, secret_key=SECRET) != old and row.rotated_at is not None
    from app.harness.audit import list_events

    assert any(e.action == "platform.evaluator_key.rotate" for e in list_events(session))


@pytest.mark.parametrize("missing", ["gateway", "admin", "secret"])
def test_without_the_gateway_settings_the_evaluator_is_unavailable(session, gw, monkeypatch, missing):
    s = settings()
    if missing == "gateway":
        s = dataclasses.replace(s, gateway_url=None)
    elif missing == "admin":
        monkeypatch.delenv("EVAL_GATEWAY_ADMIN_KEY")
    else:
        s = dataclasses.replace(s, playground_secret_key=None)
    with pytest.raises(evaluator.EvaluatorUnavailable, match="only through the gateway"):
        evaluator.prepare(session, s, "qwen3:8b")
    assert gw.calls == []
