"""`add-classification-aware-model-routing` tasks 1.1, 1.2, 2.1 and 2.2: `classify_as` and the `classify` action, policy
fallbacks and their validation, request classification, and migration 0024 (spec
`agent-harness-data-classification`)."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect, text

from alembic import command
from app import repo
from app.harness.classification import classify_request, strictest
from app.harness.hashing import content_hash
from app.harness.org_policy import OrgBaseline
from app.harness.policies import PolicyEngine
from app.harness.policies.builtin import SchemaTarget
from app.harness.spec import AgentSpec
from app.harness.validate import validate_document
from app.migrate import alembic_config, upgrade_to_head
from tests.harness import specs
from tests.harness.test_tiering_migration import _insert_run

LOCAL_ONLY = {"public": ["*"], "internal": ["*"], "confidential": ["local", "custom"], "restricted": ["local", "custom"]}
PII_CLASSIFY = {"id": "pii-confidential", "type": "pii", "hooks": ["input"], "action": "classify",
                "classify_as": "confidential"}


def _errors(spec, session=None, org=None):
    return validate_document(session, spec, org=org or OrgBaseline()).as_dict()["errors"]


def _rules(spec, session=None, org=None):
    return {(e["path"], e["rule"]) for e in _errors(spec, session, org)}


# ------------------------------------------------------------------ 1.1 spec
def test_new_fields_are_omitted_while_unset_so_hashes_hold():
    from tests.harness.test_model_tiers_spec import PRE_CHANGE_HASHES

    for name, expected in PRE_CHANGE_HASHES.items():
        if name == "router":
            continue  # its classifier slot was repointed earlier; covered by its own pinned value
        assert content_hash(AgentSpec.model_validate(specs.reference(name)).normalized()) == expected
    spec = AgentSpec.model_validate(specs.chatbot(policies=[PII_CLASSIFY],
                                                  governance={"policy_fallbacks": {"default": "local"}}))
    out = spec.normalized()
    assert out["policies"][0]["classify_as"] == "confidential" and out["governance"]["policy_fallbacks"]


def test_the_classify_action_never_denies_or_redacts():
    spec = AgentSpec.model_validate(specs.chatbot(policies=[PII_CLASSIFY]))
    engine = PolicyEngine([], spec.policies, target=SchemaTarget())
    result = engine.run("input", "mail me at a@b.com")
    assert result.text == "mail me at a@b.com" and result.denied is None and engine.decisions == []


# ------------------------------------------------------------------ 1.2 validation
@pytest.fixture
def azure(session):
    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ",
                         base_url="https://x.openai.azure.com", ack_at=None)
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    session.flush()


def _cloud_chatbot(fallback: str | None = "qwen3:8b", **governance):
    model = {"model": "@azure-main/o3-mini", **({"policy_fallback": fallback} if fallback else {})}
    return specs.chatbot(models={"default": model}, governance={"data_classification": "confidential", **governance})


def test_a_cloud_slot_with_a_local_fallback_is_valid_for_a_confidential_agent(session, azure):
    org = OrgBaseline(allowed_providers=LOCAL_ONLY)
    spec = _cloud_chatbot()
    assert _errors(spec, session, org) == []
    declared = AgentSpec.model_validate(spec).declared_models()
    assert declared == {"default": {"model": "@azure-main/o3-mini"}, "default__policy": "qwen3:8b"}


def test_without_the_fallback_it_is_still_rejected(session, azure):
    org = OrgBaseline(allowed_providers=LOCAL_ONLY)
    assert _errors(_cloud_chatbot(fallback=None), session, org) == [{
        "path": "models.default", "rule": "org_provider",
        "message": "provider 'azure-main' is not allowed for 'confidential' data by the org baseline"}]


def test_a_fallback_that_is_itself_disallowed_does_not_cover(session, azure):
    org = OrgBaseline(allowed_providers=LOCAL_ONLY)
    paths = {e["path"] for e in _errors(_cloud_chatbot(fallback="@azure-main/gpt-4o-mini"), session, org)}
    assert paths == {"models.default", "models.default.policy_fallback"}


def test_an_invalid_fallback_reference_is_reported_at_its_path():
    assert ("models.default.policy_fallback", "invalid_model_ref") in _rules(_cloud_chatbot(fallback="@"))


def test_the_deprecated_governance_form_is_rejected_for_new_specs():
    spec = specs.chatbot(models={"default": "qwen3:8b", "local": "qwen3:8b"},
                         governance={"policy_fallbacks": {"default": "local"}})
    [err] = [e for e in _errors(spec) if e["rule"] == "deprecated_field"]
    assert err["path"] == "governance.policy_fallbacks" and "policy_fallback" in err["message"]


def test_a_tiered_slot_may_declare_a_fallback(session, azure):
    org = OrgBaseline(allowed_providers=LOCAL_ONLY)
    slot = specs.tiered_slot(tiers={"low": "@azure-main/a", "high": "@azure-main/b"}, default="low", thresholds=[0.5])
    slot["policy_fallback"] = "qwen3:8b"
    spec = specs.chatbot(models={"default": slot}, governance={"data_classification": "confidential"})
    assert _errors(spec, session, org) == []


def test_only_a_router_classifier_may_fall_back_to_a_custom_kind_classifier(session, azure):
    spec = _cloud_chatbot(fallback="@classifier_model/classifier_model")
    assert ("models.default.policy_fallback", "policy_fallback") in _rules(spec, session)
    router = specs.catalog_router(classifier="@azure-main/o3-mini")
    router["models"]["classification"] = {"model": "@azure-main/o3-mini",
                                          "policy_fallback": "@classifier_model/classifier_model"}
    assert not any(e["rule"] == "policy_fallback" for e in _errors(router, session))
    router["models"]["routing"] = {"model": "qwen3:8b", "policy_fallback": "@classifier_model/classifier_model"}
    assert ("models.routing.policy_fallback", "policy_fallback") in _rules(router, session)


def test_a_shadow_may_be_a_model_reference_or_a_slot(session, azure):
    by_ref = specs.catalog_router()
    by_ref["driver"]["shadow_classifier"] = "@classifier_model/classifier_model"
    spec = AgentSpec.model_validate(by_ref)
    assert spec.shadow_key() == "driver__shadow" and spec.declared_models()["driver__shadow"] == (
        "@classifier_model/classifier_model")
    assert not [e for e in _errors(by_ref, session) if e["path"].startswith("driver.shadow")]
    by_slot = AgentSpec.model_validate(specs.catalog_router(shadow="qwen2.5:0.5b"))
    assert by_slot.shadow_key() == "shadow" and "driver__shadow" not in by_slot.declared_models()


# ------------------------------------------------------------------ 2.1 request classification
def _spec(level="internal", policies=None):
    return AgentSpec.model_validate(specs.chatbot(policies=policies or [],
                                                  governance={"data_classification": level}))


def test_a_pii_match_raises_the_request():
    c = classify_request(_spec(policies=[PII_CLASSIFY]), OrgBaseline(), "contact me at jane@example.com")
    assert c.level == "confidential" and c.reason_labels() == ["agent", "policy:pii-confidential"]


def test_a_redacting_policy_still_raises_it():
    redact = {**PII_CLASSIFY, "action": "redact"}
    assert classify_request(_spec(policies=[redact]), OrgBaseline(), "card 4111 1111 1111 1111").level == "confidential"


def test_org_baseline_policies_raise_it_too():
    org = OrgBaseline(policies=[{"id": "secret-words", "type": "pattern_guard", "hooks": ["input"], "action": "classify",
                                 "classify_as": "restricted", "config": {"patterns": ["project falcon"]}}])
    c = classify_request(_spec(), org, "Status of Project Falcon?")
    assert c.level == "restricted" and c.reason_labels() == ["agent", "policy:secret-words"]


def test_a_caller_can_only_make_a_request_stricter():
    up = classify_request(_spec(), OrgBaseline(), "hi", declared="restricted")
    assert up.level == "restricted" and up.reason_labels() == ["agent", "caller"]
    down = classify_request(_spec(), OrgBaseline(), "hi", declared="public")
    assert down.level == "internal" and down.ignored == [
        {"source": "caller", "level": "public", "reason": "looser_than_agent"}]


def test_no_signal_means_the_agents_own_classification():
    c = classify_request(_spec(policies=[PII_CLASSIFY]), OrgBaseline(), "what is the capital of Finland?")
    assert (c.level, c.reason_labels(), c.ignored) == ("internal", ["agent"], [])


def test_a_parent_level_is_inherited_and_policies_need_the_input_hook():
    c = classify_request(_spec(), OrgBaseline(), "hi", parent="confidential")
    assert c.level == "confidential" and "parent" in c.reason_labels()
    output_only = {**PII_CLASSIFY, "hooks": ["output"]}
    assert classify_request(_spec(policies=[output_only]), OrgBaseline(), "a@b.com").level == "internal"


def test_strictest():
    assert strictest("internal", "confidential", None, "public") == "confidential"


# ------------------------------------------------------------------ 2.2 migration 0024
def test_migration_0024_round_trips(tmp_path):
    url = f"sqlite:///{tmp_path / 'c.db'}"
    command.upgrade(alembic_config(url), "0023")
    eng = create_engine(url)
    with eng.begin() as conn:
        _insert_run(conn)
    command.upgrade(alembic_config(url), "head")
    with eng.connect() as conn:
        assert tuple(conn.execute(text("SELECT data_classification, classification_reasons FROM harness_run")).one()) == (
            None, None)
    command.downgrade(alembic_config(url), "0023")
    cols = {c["name"] for c in inspect(eng).get_columns("harness_run")}
    assert not ({"data_classification", "classification_reasons"} & cols)
    upgrade_to_head(url)


# ------------------------------------------------------------------ 6.1 the shipped baseline
def test_the_shipped_baseline_keeps_sensitive_data_local_and_classifies_personal_data():
    import yaml

    from tests.harness.catalog_fixtures import ROOT

    org = OrgBaseline.model_validate(yaml.safe_load((ROOT / "harness" / "org-baseline.yaml").read_text()))
    assert org.allowed_providers["confidential"] == ["local", "custom"]
    assert org.provider_allowed("internal", {"azure-openai"}) and not org.provider_allowed("confidential", {"azure-openai"})
    assert org.provider_allowed("restricted", {"local"})
    c = classify_request(_spec(), org, "my card is 4111 1111 1111 1111")
    assert c.level == "confidential" and c.reason_labels() == ["agent", "policy:pii-confidential"]
    assert classify_request(_spec(), org, "what is the capital of Finland?").level == "internal"


# ------------------------------------------------------------------ 7.1 the README example
def test_the_readmes_classification_example_validates_with_the_shipped_baseline(session, azure):
    import re

    import yaml

    from tests.harness.catalog_fixtures import ROOT

    text = (ROOT / "harness" / "README.md").read_text()
    section = text.split("## Data classification and allowed providers", 1)[1].split("\n## ", 1)[0]
    [block] = [yaml.safe_load(b) for b in re.findall(r"```yaml\n(.*?)```", section, re.DOTALL)]
    block["models"] = {k: {**v, "model": v["model"].replace("azure-openai", "azure-main")}
                       for k, v in block["models"].items()}
    spec = specs.catalog_router()
    spec["models"] = block["models"]
    spec["governance"] = {**block["governance"], "data_classification": "confidential"}  # Azure is disallowed here
    org = OrgBaseline.model_validate(yaml.safe_load((ROOT / "harness" / "org-baseline.yaml").read_text()))
    # only the provider and fallback rules matter here (the router's hand-off targets are not registered)
    errors = [e for e in _errors(spec, session, org) if e["rule"] in ("org_provider", "policy_fallback")]
    assert errors == [], errors
    for slot in spec["models"].values():
        slot.pop("policy_fallback")
    assert {e["path"] for e in _errors(spec, session, org) if e["rule"] == "org_provider"} == {
        "models.classification", "models.routing"}


def test_a_model_object_stores_only_what_was_declared():
    spec = specs.chatbot(models={"default": {"model": "@azure-main/o3-mini", "policy_fallback": "qwen3:8b"}})
    assert AgentSpec.model_validate(spec).normalized()["models"] == {
        "default": {"model": "@azure-main/o3-mini", "policy_fallback": "qwen3:8b"}}
    spec["models"]["default"].update(params={"temperature": 0.2}, fallback="qwen2.5:0.5b")
    assert AgentSpec.model_validate(spec).normalized()["models"]["default"] == {
        "model": "@azure-main/o3-mini", "params": {"temperature": 0.2}, "fallback": "qwen2.5:0.5b",
        "policy_fallback": "qwen3:8b"}
