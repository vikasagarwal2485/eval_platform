"""`add-external-agent-policy-specs`: an external agent's versioned governance spec - its model and validation
(tasks 1.x), revisions and lifecycle (2.x), enforcement by the control plane (3.x) and test grants (4.1, 4.2)."""

from __future__ import annotations

import pytest

from app.control import governance_spec as gs
from app.control import test_grants
from app.control.service import CallContext, decide_external
from app.harness import org_policy
from app.harness.validate import SpecInvalid
from app.models import ControlDecision
from tests.control.helpers import external_agent

PII_REDACT = {"id": "request-pii", "type": "pii", "hooks": ["pre_model", "pre_tool"], "action": "redact",
              "config": {"types": ["email"]}}
ORG_CLASSIFY = {"id": "pii-confidential", "type": "pii", "hooks": ["input"], "action": "classify",
                "classify_as": "confidential"}


def _doc(**over) -> dict:
    return {"apiVersion": "harness/v1", "kind": "ExternalAgentSpec", **over}


@pytest.fixture
def agent(session):
    org_policy.ensure_seeded(session)
    a = external_agent(session, "support-agent")
    gs.create_active(session, a, gs.from_agent(a), actor="t", note="test")
    session.commit()
    return a


def _promote(session, agent, **over):
    rev, _ = gs.create_revision(session, agent, {**gs.from_agent(agent), **over}, actor="ops")
    gs.stage(session, agent, rev.number, actor="ops")
    gs.promote(session, agent, rev.number, actor="ops")
    session.commit()
    return rev


def _call(session, agent, content, *, turn="t1", grant=None):
    return decide_external(session, CallContext(agent_id=agent.id, runtime="external",
                                                group=f"{agent.name}__default", turn=turn, test_grant=grant,
                                                messages=[{"role": "user", "content": content}]))


# ------------------------------------------------------------------ 1.1 / 1.2 / 1.3 the spec
def test_a_governance_spec_with_a_request_policy_is_accepted(session, agent):
    spec, issues = gs.validate(session, _doc(policies=[PII_REDACT], budgets={"max_llm_calls": 6}),
                               declared_models=agent.declared_models)
    assert issues == [] and spec.policies[0].id == "request-pii" and spec.budgets.max_llm_calls == 6


def test_a_document_with_the_old_kind_is_read_and_saved_under_the_new_one(session, agent):
    spec, issues = gs.validate(session, {**_doc(), "kind": "ExternalGovernanceSpec"},
                               declared_models=agent.declared_models)
    assert issues == [] and gs.normalized(spec)["kind"] == "ExternalAgentSpec"


def test_declared_models_are_not_part_of_the_spec(session, agent):
    _, issues = gs.validate(session, _doc(declared_models={"default": "x"}), declared_models=agent.declared_models)
    assert [i.rule for i in issues] == ["unknown_field"] and "declared_models" in issues[0].message


@pytest.mark.parametrize("over, rule", [
    ({"enforcement_mode": "monitor"}, "below_org_minimum"),
    ({"connectors": ["missing"]}, "unknown_connector"),
    ({"policy_fallbacks": {"nope": "qwen3:8b"}}, "unknown_declared_key"),
    ({"budgets": {"max_llm_calls": 80}}, "budget_above_cap"),
    ({"policies": [{**PII_REDACT, "hooks": ["post_model"]}]}, "hook_not_enforced"),
    ({"policies": [{"id": "len", "type": "input_length", "hooks": ["pre_tool"], "config": {"max_chars": 5}}]},
     "unsupported_hook"),
])
def test_each_problem_is_named(session, agent, over, rule):
    _, issues = gs.validate(session, _doc(**over), declared_models=agent.declared_models)
    assert rule in [i.rule for i in issues], issues


def test_a_post_model_policy_is_refused_with_the_reason(session, agent):
    _, issues = gs.validate(session, _doc(policies=[{**PII_REDACT, "hooks": ["post_model"]}]),
                            declared_models=agent.declared_models)
    assert "not enforced for external agents" in issues[0].message


def test_a_connector_the_org_does_not_allow(session, agent):
    from app.harness import connectors as connector_mod

    connector_mod.create(session, connector_mod.ConnectorIn.model_validate(
        {"name": "kb-search", "transport": "mcp_stdio", "tools": ["search"],
         "stdio": {"interpreter": "backend", "args": ["-m", "x"], "cwd": "."}}), actor="t")
    org_policy.update(session, {"allowed_connectors": []}, actor="ops")
    _, issues = gs.validate(session, _doc(connectors=["kb-search"]), declared_models=agent.declared_models)
    assert [i.rule for i in issues] == ["connector_not_allowed"]


def test_an_output_policy_is_accepted_as_audit_only(session, agent):
    out = {"id": "output-pii", "type": "pii", "hooks": ["output"], "action": "redact"}
    spec, issues = gs.validate(session, _doc(policies=[out]), declared_models=agent.declared_models)
    assert issues == [] and gs.report(spec) == {"audit_only_policies": ["output-pii"]}


def test_the_spec_built_from_the_columns_round_trips(session):
    a = external_agent(session, "cols", classification="confidential", fallbacks={"default": "gemma4:e4b"},
                       connectors=["kb-search"])
    doc = gs.from_agent(a)
    spec = gs.ExternalAgentSpec.model_validate(doc)
    assert gs.normalized(spec) == doc
    gs.write_columns(a, spec)
    from app.control.governance import current
    assert current(a) == {"data_classification": "confidential", "enforcement_mode": "enforce",
                          "policy_fallbacks": {"default": "gemma4:e4b"}, "connector_allowlist": ["kb-search"]}


# ------------------------------------------------------------------ 2.x revisions
def test_promoting_and_rolling_back(session, agent):
    from app.models import HarnessAuditEvent

    rev = _promote(session, agent, data_classification="confidential")
    assert (rev.number, rev.status) == (2, "active")
    assert gs.get_revision(session, agent.id, 1).status == "retired"
    assert agent.data_classification == "confidential"
    gs.rollback(session, agent, 1, actor="ops")
    session.commit()
    assert gs.get_revision(session, agent.id, 1).status == "active" and agent.data_classification == "internal"
    actions = [e.action for e in session.query(HarnessAuditEvent).filter_by(target_id=str(agent.id))]
    assert {"revision.create", "revision.stage", "revision.promote", "revision.rollback"} <= set(actions)


def test_an_unchanged_spec_creates_no_revision(session, agent):
    rev, created = gs.create_revision(session, agent, gs.from_agent(agent), actor="ops")
    assert (created, rev.number) == (False, 1)


def test_only_a_staged_revision_is_promoted(session, agent):
    rev, _ = gs.create_revision(session, agent, {**gs.from_agent(agent), "data_classification": "public"}, actor="o")
    with pytest.raises(gs.ExternalGovernanceError):
        gs.promote(session, agent, rev.number, actor="ops")


def test_the_columns_change_only_on_promotion(session, agent):
    rev, _ = gs.create_revision(session, agent, {**gs.from_agent(agent), "data_classification": "public"}, actor="o")
    gs.stage(session, agent, rev.number, actor="ops")
    assert agent.data_classification == "internal"
    gs.promote(session, agent, rev.number, actor="ops")
    assert agent.data_classification == "public"


def test_a_staged_fallback_gets_a_candidate_group_until_promotion(session, agent):
    from app.core.gateway_sync import effective_declared_models

    rev, _ = gs.create_revision(session, agent, {**gs.from_agent(agent), "policy_fallbacks": {"default": "gemma4:e4b"}},
                                actor="o")
    gs.stage(session, agent, rev.number, actor="ops")
    assert agent.staged_policy_fallbacks == {"revision": 2, "fallbacks": {"default": "gemma4:e4b"}}
    assert effective_declared_models(agent)["default__policy__r2"] == "gemma4:e4b"
    gs.promote(session, agent, rev.number, actor="ops")
    models = effective_declared_models(agent)
    assert models["default__policy"] == "gemma4:e4b" and "default__policy__r2" not in models


def test_an_unstaged_revision_drops_its_candidates(session, agent):
    rev, _ = gs.create_revision(session, agent, {**gs.from_agent(agent), "policy_fallbacks": {"default": "gemma4:e4b"}},
                                actor="o")
    gs.stage(session, agent, rev.number, actor="ops")
    gs.unstage(session, agent, rev.number, actor="ops")
    assert agent.staged_policy_fallbacks is None and gs.get_revision(session, agent.id, 2).status == "draft"


def test_the_resolver_sees_a_promotion_at_once(session, agent):
    assert gs.resolve(session, agent).revision == 1
    _promote(session, agent, data_classification="restricted")
    resolved = gs.resolve(session, agent)
    assert (resolved.revision, resolved.spec.data_classification) == (2, "restricted")


# ------------------------------------------------------------------ 3.1 model calls
def test_an_agent_policy_redacts_what_the_org_policy_only_classifies(session, agent):
    org_policy.update(session, {"policies": [ORG_CLASSIFY]}, actor="ops")
    _promote(session, agent, policies=[PII_REDACT])
    answer = _call(session, agent, "I am Maria, mail me at maria@xyz.com")
    assert answer.decision == "redact" and answer.classification == "confidential"
    assert "maria@xyz.com" not in answer.messages[0]["content"]
    assert answer.extra["redactions"] == [{"hook": "pre_model", "policy_id": "request-pii", "source": "agent",
                                           "type": "email", "count": 1}]
    row = session.get(ControlDecision, answer.decision_id)
    assert row.governance_revision == 2 and any(p["source"] == "agent" for p in row.policies)


def test_an_agent_budget_tighter_than_the_org_cap(session, agent):
    _promote(session, agent, budgets={"max_llm_calls": 2})
    assert _call(session, agent, "one").decision == "allow"
    assert _call(session, agent, "two").decision == "allow"
    third = _call(session, agent, "three")
    assert third.decision == "deny" and third.code == "budget_exceeded" and "agent's" in third.reason


# ------------------------------------------------------------------ 3.4 / 4.x test grants
def test_a_decision_names_the_revision_and_the_grant(session, agent):
    rev, _ = gs.create_revision(session, agent, {**gs.from_agent(agent), "policies": [PII_REDACT]}, actor="o")
    gs.stage(session, agent, rev.number, actor="ops")
    token, _ = test_grants.issue(session, agent, revision_id=rev.id, ttl_s=60, actor="ops")
    answer = _call(session, agent, "mail me at a@b.co", grant=token)
    row = session.get(ControlDecision, answer.decision_id)
    assert (answer.decision, row.governance_revision, row.test_grant) == ("redact", 2, "valid")


def test_an_agent_cannot_choose_its_staged_spec(session, agent):
    _promote(session, agent, policies=[PII_REDACT])  # live: redacts
    rev, _ = gs.create_revision(session, agent, {**gs.from_agent(agent), "policies": []}, actor="o")
    gs.stage(session, agent, rev.number, actor="ops")  # staged: looser
    answer = _call(session, agent, "mail me at a@b.co", grant="made-up")
    row = session.get(ControlDecision, answer.decision_id)
    assert (answer.decision, row.governance_revision, row.test_grant) == ("redact", 2, "rejected")


@pytest.mark.parametrize("case", ["expired", "revoked", "other_agent"])
def test_a_grant_that_is_no_longer_good_is_refused(session, agent, case):
    other = external_agent(session, "other-agent")
    token, grant_id = test_grants.issue(session, other if case == "other_agent" else agent, revision_id=None,
                                        ttl_s=-1 if case == "expired" else 60, actor="ops")
    if case == "revoked":
        test_grants.revoke(session, grant_id)
    check = test_grants.check(session, agent, token)
    assert (check.valid, check.reason) == (False, case)


def test_a_valid_grant_and_a_live_mode_marker(session, agent):
    token, _ = test_grants.issue(session, agent, revision_id=None, ttl_s=60, actor="ops")
    check = test_grants.check(session, agent, token)
    assert check.valid and check.revision_id is None
    resolved = gs.resolve(session, agent, token)
    assert (resolved.revision, resolved.test, resolved.grant) == (1, True, "valid")
    assert test_grants.check(session, agent, None) is None


def test_require_valid_raises_with_every_issue(session, agent):
    with pytest.raises(SpecInvalid) as exc:
        gs.require_valid(session, _doc(enforcement_mode="monitor", budgets={"max_llm_calls": 999}),
                         declared_models=agent.declared_models)
    assert {i.rule for i in exc.value.issues} == {"below_org_minimum", "budget_above_cap"}


def test_redactions_sum_per_policy_and_type_across_messages():
    from app.control.service import redactions, redactions_header

    recs = [
        {"hook": "pre_model", "policy_id": "request-pii", "source": "agent", "decision": "redact",
         "meta": {"counts": {"email": 1, "person": 1}}},
        {"hook": "pre_model", "policy_id": "request-pii", "source": "agent", "decision": "redact",
         "meta": {"counts": {"person": 1}}},
        {"hook": "pre_model", "policy_id": "other", "source": "org", "decision": "allow", "meta": {}},
    ]
    items = redactions(recs)
    assert items == [
        {"hook": "pre_model", "policy_id": "request-pii", "source": "agent", "type": "email", "count": 1},
        {"hook": "pre_model", "policy_id": "request-pii", "source": "agent", "type": "person", "count": 2},
    ]
    assert redactions_header(items) == "pre_model:request-pii:agent:email=1,person=2"
