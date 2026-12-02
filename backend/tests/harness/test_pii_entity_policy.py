"""add-pii-entity-detection tasks 2.1-2.5: `person` / `address` in `pii` policies - opt-in types, redact / deny /
classify, failing safe, rejected when unavailable, warmed at startup."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from app.control.classification import classify_level
from app.harness.policies import entities
from app.harness.policies.builtin import SchemaTarget, evaluate, find_pii
from app.harness.spec import PiiConfig, Policy
from app.harness.validate import parse_spec, structural_issues
from app.main import create_app
from tests.fakes import FakeOllama
from tests.harness.fakes import settings
from tests.harness.specs import chatbot

ALBERTO = "I am Alberto and i got charged twice in last invoice ABC-202611 and not refunded"
POLICY = TypeAdapter(Policy)


def pii(action="redact", types=("person",), hooks=("input",), **kw) -> Policy:
    return POLICY.validate_python({"id": "pii-test", "type": "pii", "action": action, "hooks": list(hooks),
                                   "config": {"types": list(types)}, **kw})


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv("EVAL_PII_NER_MODEL", raising=False)
    entities.reset()
    yield
    entities.reset()


def _broken(monkeypatch):
    def fail(*_a, **_k):
        raise entities.DetectionFailed("model crashed")

    monkeypatch.setattr(entities, "find", fail)


# ------------------------------------------------------------------ 2.1 opt-in
def test_the_default_types_are_unchanged_and_ignore_names():
    assert PiiConfig().types == ["email", "phone", "card", "ip", "national_id"]
    default = POLICY.validate_python({"id": "output-pii", "type": "pii", "hooks": ["output"]})
    assert POLICY.dump_python(default, mode="json")["config"] == {"types": ["email", "phone", "card", "ip",
                                                                            "national_id"]}
    out = evaluate(default, "output", "Alberto Rossi will call you back.", SchemaTarget())
    assert (out.kind, out.text) == ("allow", "Alberto Rossi will call you back.")


# ------------------------------------------------------------------ 2.2 redact / deny / classify
def test_redact_replaces_a_name_with_its_placeholder():
    out = evaluate(pii("redact"), "input", ALBERTO, SchemaTarget())
    assert out.kind == "redact" and out.meta == {"types": ["person"], "counts": {"person": 1}}
    assert out.text == ("I am [REDACTED_PERSON] and i got charged twice in last invoice ABC-202611 and not refunded")
    assert "Alberto" not in out.reason


def test_redact_replaces_an_address():
    out = evaluate(pii("redact", ("address",)), "input", "please ship it to 221B Baker Street, London NW1 6XE",
                   SchemaTarget())
    assert out.text == "please ship it to [REDACTED_ADDRESS]"


def test_deny_refuses_a_name():
    out = evaluate(pii("deny"), "input", ALBERTO, SchemaTarget())
    assert out.kind == "deny" and "person" in out.reason


def test_classify_raises_the_level_and_names_the_type():
    c = classify_level("internal", [pii("classify", classify_as="confidential", id="pii-confidential")], ALBERTO)
    assert c.level == "confidential"
    assert c.reasons[-1] == {"source": "policy", "policy": "pii-confidential", "level": "confidential",
                             "types": ["person"]}
    assert c.pii_types() == ["person"] and "Alberto" not in repr(c.as_dict())


def test_a_value_found_by_another_type_is_reported_once():
    text, counts = find_pii("mail alberto@example.com today", ["email", "person"])
    assert counts == {"email": 1} and text == "mail [REDACTED_EMAIL] today"


# ------------------------------------------------------------------ 2.3 fail safe
def test_a_failed_detection_classifies_as_personal_data(monkeypatch):
    _broken(monkeypatch)
    c = classify_level("internal", [pii("classify", ("person", "email"), classify_as="confidential")], "hello")
    assert c.level == "confidential"
    assert c.reasons[-1]["types"] == ["person"] and c.reasons[-1]["detection"] == "failed"


@pytest.mark.parametrize("action", ["deny", "redact"])
def test_a_failed_detection_denies_rather_than_passing_text_on(monkeypatch, action):
    _broken(monkeypatch)
    out = evaluate(pii(action), "input", ALBERTO, SchemaTarget())
    assert out.kind == "deny" and out.reason.startswith("pii_detection_failed")
    assert out.meta["detection"] == "failed" and out.meta["code"] == "pii_detection_failed"


def test_a_text_over_the_cap_fails_safe(monkeypatch):
    monkeypatch.setenv("EVAL_PII_NER_MAX_CHARS", "20")
    out = evaluate(pii("redact"), "input", ALBERTO, SchemaTarget())
    assert out.kind == "deny" and out.meta["detection"] == "failed"


def test_without_entity_types_a_broken_detector_changes_nothing(monkeypatch):
    _broken(monkeypatch)
    out = evaluate(pii("redact", ("email",)), "input", "mail a@b.co", SchemaTarget())
    assert out.kind == "redact"


# ------------------------------------------------------------------ 2.4 rejected when unavailable
def _names_spec():
    spec, issues = parse_spec(chatbot(policies=[{"id": "names", "type": "pii", "hooks": ["input"],
                                                 "config": {"types": ["person"]}}]))
    assert spec is not None, issues
    return spec


def test_a_spec_needing_the_detector_is_invalid_without_it(monkeypatch):
    monkeypatch.setenv("EVAL_PII_NER_MODEL", "xx_missing_model")
    spec = _names_spec()
    [issue] = [i for i in structural_issues(spec) if i.rule == "pii_detector_unavailable"]
    assert issue.path == "policies[0].config.types" and "xx_missing_model" in issue.message


def test_the_same_spec_is_valid_with_the_detector():
    spec = _names_spec()
    assert not [i for i in structural_issues(spec) if i.rule == "pii_detector_unavailable"]


def _client(session_factory):
    return TestClient(create_app(settings(), ollama=FakeOllama(), session_factory=session_factory))


def test_the_org_baseline_refuses_names_without_the_detector(session_factory, monkeypatch):
    with _client(session_factory) as c:
        current = c.get("/api/harness/org-policy").json()
        policy = dict(current["policy"])
        policy["policies"] = [{"id": "pii-confidential", "type": "pii", "hooks": ["input"], "action": "classify",
                               "classify_as": "confidential", "config": {"types": ["email", "person", "address"]}}]
        monkeypatch.setenv("EVAL_PII_NER_MODEL", "xx_missing_model")
        entities.reset()
        r = c.put("/api/harness/org-policy", json={"policy": policy}, headers={"X-Actor": "ops"})
        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "pii_detector_unavailable" and "xx_missing_model" in detail["message"]
        assert "en_core_web_sm" in detail["message"]
        assert c.get("/api/harness/org-policy").json()["version"] == current["version"]

        monkeypatch.delenv("EVAL_PII_NER_MODEL")
        entities.reset()
        ok = c.put("/api/harness/org-policy", json={"policy": policy}, headers={"X-Actor": "ops"})
        assert ok.status_code == 200 and ok.json()["version"] == current["version"] + 1


# ------------------------------------------------------------------ 2.5 warmed at startup
def test_the_model_is_loaded_before_the_app_serves(session_factory):
    assert entities._nlp is None
    with _client(session_factory):
        assert entities._nlp is not None  # loaded by startup, not by the first classification
