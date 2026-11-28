"""`add-config-first-agent-harness` task 3.6: the org baseline store (seeded, versioned, audited) and its compliance
report (spec `agent-harness-policies`, "Tightening the baseline reports affected agents")."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.harness import audit, org_policy
from app.models import Agent, AgentSpecRevision
from tests.harness import specs
from tests.test_gateway_sync import _MockGateway, _patch_gateway


def _hosted_with_active(session, name: str, spec: dict) -> Agent:
    agent = Agent(name=name, kind=spec["profile"], declared_models=spec["models"], token_hash="h", token_prefix=name[:8],
                  eval_config={}, provider_acks={}, runtime="hosted")
    session.add(agent)
    session.flush()
    session.add(AgentSpecRevision(agent_id=agent.id, number=1, spec=spec, spec_hash="x", status="active"))
    session.flush()
    return agent


def test_first_start_seeds_version_1_from_the_shipped_file(session):
    baseline, row = org_policy.current(session)
    assert row.version == 1
    assert baseline == org_policy.load_baseline_file()
    assert baseline.allowed_connectors == ["*"] and baseline.required_policies == []
    assert [e.action for e in audit.list_events(session)] == ["org_policy.seed"]
    org_policy.ensure_seeded(session)
    assert org_policy.current(session)[1].version == 1  # idempotent


def test_an_update_is_versioned_and_audited_and_an_equal_update_is_a_no_op(session):
    org_policy.ensure_seeded(session)
    doc = org_policy.current_baseline(session).model_dump(mode="json")
    doc["budget_caps"]["max_llm_calls"] = 10
    row = org_policy.update(session, doc, actor="ops")
    assert row.version == 2 and row.updated_by == "ops"
    assert org_policy.update(session, doc, actor="ops").version == 2
    events = audit.list_events(session, target_type="org_policy")
    assert [e.action for e in events] == ["org_policy.update", "org_policy.seed"]
    assert events[0].details["previous_version"] == 1


def test_an_invalid_baseline_is_rejected(session):
    with pytest.raises(ValidationError):
        org_policy.update(session, {"budget_caps": {"max_llm_calls": 0}}, actor="ops")
    with pytest.raises(ValidationError):
        org_policy.update(session, {"alowed_connectors": []}, actor="ops")


def test_tightening_a_cap_reports_the_affected_agents(session):
    _hosted_with_active(session, "busy-reasoner", specs.pipeline(name="busy-reasoner", budgets={"max_llm_calls": 20}))
    _hosted_with_active(session, "quiet-bot", specs.chatbot(name="quiet-bot", budgets={"max_llm_calls": 1}))
    assert org_policy.compliance_report(session)["out_of_compliance"] == []

    doc = org_policy.current_baseline(session).model_dump(mode="json")
    doc["budget_caps"]["max_llm_calls"] = 10
    org_policy.update(session, doc, actor="ops")
    report = org_policy.compliance_report(session)
    assert report["version"] == 2
    assert [(r["agent"], r["revision"]) for r in report["out_of_compliance"]] == [("busy-reasoner", 1)]
    assert report["out_of_compliance"][0]["issues"][0]["rule"] == "org_budget_cap"


def test_orphaned_candidate_groups_are_reported(session, monkeypatch):
    gw = _MockGateway()
    _patch_gateway(monkeypatch, gw)
    gw.db_models["1"] = {"model_name": "ghost-agent__candidate__default", "litellm_params": {}}
    gw.db_models["2"] = {"model_name": "ghost-agent__default", "litellm_params": {}}
    report = org_policy.compliance_report(session, Settings(gateway_url="http://gateway.local"))
    assert report["orphaned_candidate_groups"] == ["ghost-agent__candidate__default"]
