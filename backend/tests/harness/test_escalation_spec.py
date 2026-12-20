"""add-human-handoff-ledger task 1.4: the optional `escalation` block on AgentSpec and ExternalAgentSpec (specs
`agent-harness-spec` and `external-agent-governance-specs`, "may declare how the agent escalates to a person")."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.control import governance_spec
from app.harness import org_policy
from app.harness.hashing import content_hash
from app.harness.org_policy import OrgBaseline
from app.harness.schema_gen import agent_spec_schema
from app.harness.spec import AgentSpec, ExternalAgentSpec
from app.harness.validate import validate_document
from tests.harness import specs

ORG = OrgBaseline(human_handoff={"destinations": [
    {"id": "billing-support", "channel": "ticket", "max_classification": "confidential",
     "unredacted": ["person", "email"], "delivery": "agent"},
]})


def _errors(session, spec, org=ORG) -> list[dict]:
    return validate_document(session, spec, org=org).as_dict()["errors"]


def test_a_help_center_agent_may_escalate_to_billing(session):
    spec = specs.chatbot(escalation={"destinations": ["billing-support"], "release": ["person", "email"]})
    assert _errors(session, spec) == []
    parsed = AgentSpec.model_validate(spec).escalation
    assert parsed.destinations == ["billing-support"] and parsed.tool is True and parsed.fallback_reply


def test_a_router_may_not_escalate(session):
    """design.md D5: a router coordinates; the agent it hands off to decides whether a person is needed."""
    spec = {**specs.catalog_router(), "escalation": {"destinations": ["billing-support"]}}
    assert [e for e in _errors(session, spec) if e["path"].startswith("escalation")] == [{
        "path": "escalation", "rule": "escalation_on_router",
        "message": "a router coordinates and may not escalate to a person: give the `escalation` block to the agent "
                   "it hands off to"}]


def test_an_undeclared_destination_is_rejected(session):
    spec = specs.chatbot(escalation={"destinations": ["legal-desk"]})
    errors = _errors(session, spec)
    assert {"path": "escalation.destinations[0]",
            "message": "no human hand-off destination 'legal-desk' is declared by the org baseline",
            "rule": "unknown_destination"} in errors


def test_an_escalation_block_needs_a_destination():
    with pytest.raises(ValidationError):
        AgentSpec.model_validate(specs.chatbot(escalation={"destinations": []}))


def test_an_unknown_pii_type_is_rejected():
    with pytest.raises(ValidationError):
        AgentSpec.model_validate(specs.chatbot(escalation={"destinations": ["billing-support"], "release": ["dob"]}))


def test_a_spec_without_escalation_hashes_as_before():
    spec = specs.chatbot()
    normalised = AgentSpec.model_validate(spec).model_dump(mode="json")
    assert "escalation" not in normalised
    assert content_hash(normalised) == content_hash(AgentSpec.model_validate({**spec, "escalation": None})
                                                    .model_dump(mode="json"))


def test_the_published_schema_includes_the_block():
    assert "escalation" in agent_spec_schema()["properties"]


def _external(**over) -> dict:
    return {"apiVersion": "harness/v1", "kind": "ExternalAgentSpec", **over}


def test_an_external_spec_validates_its_destinations(session):
    org_policy.ensure_seeded(session)  # the shipped baseline declares billing-support
    ok, issues = governance_spec.validate(session, _external(escalation={"destinations": ["billing-support"]}),
                                          declared_models={})
    assert issues == [] and ok.escalation.destinations == ["billing-support"]
    bad, issues = governance_spec.validate(session, _external(escalation={"destinations": ["fraud-desk"]}),
                                           declared_models={})
    assert bad is None and [i.rule for i in issues] == ["unknown_destination"]


def test_an_external_spec_without_escalation_keeps_its_hash():
    doc = _external()
    assert "escalation" not in ExternalAgentSpec.model_validate(doc).model_dump(mode="json")


def test_an_external_router_may_not_escalate(session):
    org_policy.ensure_seeded(session)
    doc = _external(escalation={"destinations": ["billing-support"]})
    bad, issues = governance_spec.validate(session, doc, declared_models={}, agent_kind="router")
    assert bad is None and [(i.path, i.rule) for i in issues] == [("escalation", "escalation_on_router")]
    ok, issues = governance_spec.validate(session, doc, declared_models={}, agent_kind="chatbot")
    assert issues == []
