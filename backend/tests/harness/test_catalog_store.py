"""`add-harness-task-catalog` tasks 2.2, 2.3, 3.1 and 3.2: the versioned catalog store and its impact report, and
catalog rules in the router spec and its validation (specs `agent-harness-task-catalog`,
`agent-harness-catalog-routing`)."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app import repo
from app.harness.catalog import store
from app.harness.catalog.model import TaskCatalog
from app.harness.hashing import content_hash
from app.harness.org_policy import OrgBaseline
from app.harness.spec import AgentSpec
from app.harness.validate import SpecInvalid, validate_document
from app.models import HarnessAuditEvent, HarnessTaskCatalog
from tests.harness import specs
from tests.harness.catalog_fixtures import catalog, shipped
from tests.harness.fakes import make_hosted


@pytest.fixture
def classifier(session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)
    session.flush()


@pytest.fixture
def targets(session):
    make_hosted(session, specs.chatbot("chat-target"))
    make_hosted(session, specs.pipeline("reasoning-target"))


def _errors(session, spec, **kw):
    return validate_document(session, spec, org=OrgBaseline(), **kw).as_dict()["errors"]


# ------------------------------------------------------------------ 2.2 the store
def test_seeding_is_idempotent_and_audited(session):
    row = store.ensure_catalog_seeded(session)
    assert (row.name, row.version, row.updated_by) == ("tasks", 1, "seed")
    assert row.hash == TaskCatalog.model_validate(shipped()).hash()
    assert store.ensure_catalog_seeded(session).id == row.id
    assert session.scalar(select(func.count()).select_from(HarnessTaskCatalog)) == 1
    actions = [e.action for e in session.scalars(select(HarnessAuditEvent))]
    assert actions == ["catalog.seed"]


def test_editing_the_catalog_creates_an_audited_version(session):
    store.ensure_catalog_seeded(session)
    doc = catalog()
    doc["intents"]["reasoning"]["domains"].append("statistics")
    row, created, impact = store.save(session, "tasks", doc, actor="alice")
    assert created and row.version == 2 and impact == []
    cat, current = store.current(session)
    assert current.version == 2 and "statistics" in cat.intents["reasoning"].domains
    event = session.scalars(select(HarnessAuditEvent).order_by(HarnessAuditEvent.id.desc())).first()
    assert (event.action, event.actor, event.details["version"], event.details["previous_version"]) == (
        "catalog.update", "alice", 2, 1)


def test_saving_an_unchanged_catalog_creates_nothing(session):
    store.ensure_catalog_seeded(session)
    row, created, _ = store.save(session, "tasks", shipped(), actor="alice")
    assert not created and row.version == 1


def test_an_invalid_or_misnamed_catalog_is_rejected(session):
    with pytest.raises(SpecInvalid):
        store.save(session, "tasks", catalog(intents={}), actor="a")
    with pytest.raises(SpecInvalid) as exc:
        store.save(session, "tasks", catalog(name="other"), actor="a")
    assert exc.value.issues[0].rule == "name_fixed"


def test_an_unknown_catalog_is_not_found(session):
    with pytest.raises(store.CatalogNotFound):
        store.current(session, "nope")


# ------------------------------------------------------------------ 2.3 the impact report
def test_a_router_that_cannot_hand_off_a_kind_is_in_the_impact_report(session, classifier, targets):
    store.ensure_catalog_seeded(session)
    router = make_hosted(session, specs.catalog_router(kind_map={"qa": "chatbot", "classification": "chatbot"}))
    [entry] = store.impact_report(session, TaskCatalog.model_validate(shipped()))
    assert (entry["agent"], entry["revision"]) == (router.name, 1)
    assert "kind 'generation'" in entry["problems"][0]


def test_saving_a_stranding_change_needs_the_impact_accepted(session, classifier, targets):
    store.ensure_catalog_seeded(session)
    make_hosted(session, specs.catalog_router())
    assert store.impact_report(session, TaskCatalog.model_validate(shipped())) == []  # fully covered today
    doc = catalog()
    doc["intents"]["generation"]["target_kind"] = "writer"  # a kind no catalog router can hand off
    with pytest.raises(store.CatalogImpact) as exc:
        store.save(session, "tasks", doc, actor="alice")
    [entry] = exc.value.impact
    assert entry["agent"] == "catalog-router" and "'writer'" in entry["problems"][0]
    assert store.current(session)[1].version == 1
    row, created, impact = store.save(session, "tasks", doc, actor="alice", accept_impact=True)
    assert created and row.version == 2 and impact == exc.value.impact
    from app.harness import audit

    [event] = [e for e in audit.list_events(session, target_type="catalog") if e.action == "catalog.update"]
    assert event.details["impact_accepted"] is True
    assert event.details["impacted_agents"] == [{"agent": "catalog-router", "revision": 1}]


# ------------------------------------------------------------------ 3.1 spec
def test_existing_reference_specs_still_hash_as_before():
    from tests.harness.test_model_tiers_spec import PRE_CHANGE_HASHES

    for name, expected in PRE_CHANGE_HASHES.items():
        normalized = AgentSpec.model_validate(specs.reference(name)).normalized()
        assert content_hash(normalized) == expected, name
        if name == "router":
            assert {"kind_map", "shadow_classifier"}.isdisjoint(normalized["driver"])


def test_a_catalog_router_parses_without_routing_instructions():
    spec = AgentSpec.model_validate(specs.catalog_router(shadow="qwen2.5:0.5b"))
    assert spec.driver.uses_catalog() and spec.driver.routing is None
    assert spec.driver.kind_map["qa"] == "chatbot" and spec.driver.shadow_classifier == "shadow"
    out = spec.normalized()["driver"]
    assert out["rules"] == {"catalog": "tasks"} and "routing" not in out


# ------------------------------------------------------------------ 3.2 validation
def test_a_valid_catalog_router(session, classifier, targets):
    assert _errors(session, specs.catalog_router()) == []


def test_a_missing_hand_off_kind_is_caught(session, classifier, targets):
    errors = _errors(session, specs.catalog_router(kind_map={"generation": "chatbot", "classification": "chatbot"}))
    [err] = [e for e in errors if e["rule"] == "catalog_coverage"]
    assert err["path"] == "driver.handoff_targets" and "kind 'qa'" in err["message"]
    assert _errors(session, specs.catalog_router(kind_map={"qa": "error", "generation": "chatbot",
                                                           "classification": "chatbot"})) == []


def test_two_targets_of_one_kind_are_ambiguous(session, classifier, targets):
    make_hosted(session, specs.chatbot("chat-target-2"))
    spec = specs.catalog_router(targets=["chat-target", "chat-target-2", "reasoning-target"])
    assert any("exactly one" in e["message"] for e in _errors(session, spec))


def test_an_unknown_catalog_is_rejected(session, classifier, targets):
    spec = specs.catalog_router()
    spec["driver"]["rules"] = {"catalog": "nope"}
    assert ("driver.rules.catalog", "unknown_catalog") in {(e["path"], e["rule"]) for e in _errors(session, spec)}


def test_the_classifier_may_be_a_chat_model_in_catalog_mode(session, classifier, targets):
    assert _errors(session, specs.catalog_router(classifier="qwen3:8b", shadow="@classifier_model/classifier_model")) == []


def test_the_routing_model_must_be_a_chat_model(session, classifier, targets):
    spec = specs.catalog_router()
    spec["models"]["routing"] = "@classifier_model/classifier_model"
    assert ("models.routing", "routing_slot") in {(e["path"], e["rule"]) for e in _errors(session, spec)}


def test_catalog_only_fields_and_routing_are_checked_for_other_rules(session, classifier):
    spec = specs.reference("router")
    spec["driver"]["kind_map"] = {"qa": "chatbot"}
    spec["driver"]["shadow_classifier"] = "routing"
    del spec["driver"]["routing"]
    rules = {(e["path"], e["rule"]) for e in _errors(session, spec)}
    assert {("driver.kind_map", "catalog_only"), ("driver.shadow_classifier", "catalog_only"),
            ("driver.routing", "routing_required")} <= rules


def test_a_shadow_that_names_no_slot_is_a_model_reference(session, classifier, targets):
    """add-classification-aware-model-routing: `shadow_classifier` takes a model reference (or a slot name)."""
    spec = specs.catalog_router()
    spec["driver"]["shadow_classifier"] = "@nowhere/x"
    assert ("driver.shadow_classifier", "unknown_provider") in {(e["path"], e["rule"]) for e in _errors(session, spec)}
    spec["driver"]["shadow_classifier"] = "qwen2.5:0.5b"
    assert _errors(session, spec) == []
