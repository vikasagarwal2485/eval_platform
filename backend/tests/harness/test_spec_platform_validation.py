"""`add-config-first-agent-harness` task 2.5: validation against platform state reports every violation, each with
its path (spec `agent-harness-spec`, "Specs are validated against platform state before they can be stored")."""

from __future__ import annotations

from app import repo
from app.harness import connectors
from app.harness.org_policy import OrgBaseline
from app.harness.validate import validate_document
from app.models import Agent
from app.schemas import SkillIn
from tests.harness import specs


def _errors(session, spec, org: OrgBaseline | None = None, **kw) -> list[dict]:
    return validate_document(session, spec, org=org or OrgBaseline(), **kw).as_dict()["errors"]


def _agent(session, name, kind, runtime="hosted") -> Agent:
    a = Agent(name=name, kind=kind, declared_models={"default": "m:1"}, token_hash="h", token_prefix=name[:8],
              eval_config={}, provider_acks={}, runtime=runtime)
    session.add(a)
    session.flush()
    return a


def _connector(session, name="kb", tools=("search",), enabled=True):
    return connectors.create(
        session,
        connectors.ConnectorIn(name=name, transport="mcp_http", http={"url": "http://kb.local/mcp"},
                               tools=list(tools), enabled=enabled),
        actor="t",
    )


def test_all_violations_are_reported_together(session):
    spec = specs.chatbot(instructions={"skills": ["nope"]}, budgets={"max_llm_calls": 20})
    org = OrgBaseline(budget_caps={"max_llm_calls": 10})
    errors = _errors(session, spec, org)
    assert {"path": "instructions.skills[0]", "message": "no skill named 'nope' exists", "rule": "unknown_skill"} in errors
    assert {"path": "budgets.max_llm_calls", "message": "20 exceeds the org cap of 10", "rule": "org_budget_cap"} in errors


def test_an_existing_skill_passes(session):
    repo.create_skill(session, SkillIn(name="tone", instructions="Be warm."))
    assert _errors(session, specs.chatbot(instructions={"skills": ["tone"]})) == []


def _qa_spec(**over):
    return specs.pipeline(
        steps=[
            {"id": "fetch", "type": "tool", "connector": "kb", "tool": "search", "arguments": {"query": "{input}"}},
            {"id": "answer", "type": "llm", "model": "generation", "prompt": "{steps.fetch.output}\n\n{input}"},
        ],
        profile="qa",
        connectors=[{"name": "kb", "tools": ["search"]}],
        **over,
    )


def test_connector_rules(session):
    assert {e["rule"] for e in _errors(session, _qa_spec())} == {"unknown_connector"}
    _connector(session, enabled=False)
    assert {e["rule"] for e in _errors(session, _qa_spec())} == {"connector_disabled"}
    connectors.set_enabled(session, "kb", True, actor="t")
    assert _errors(session, _qa_spec()) == []
    org = OrgBaseline(allowed_connectors=["other"])
    assert {e["rule"] for e in _errors(session, _qa_spec(), org)} == {"org_connector"}


def test_a_tool_missing_from_the_connector_allowlist_is_rejected(session):
    _connector(session, tools=("other",))
    errors = _errors(session, _qa_spec())
    assert [e["path"] for e in errors if e["rule"] == "tool_not_allowed"] == ["connectors[0].tools[0]"]


def test_a_restricted_agent_cannot_use_a_disallowed_provider(session):
    repo.create_provider(session, kind="openai", name="openai-main", key_env="K", base_url=None, ack_at=None)
    spec = specs.chatbot(models={"default": "@openai-main/gpt-4o"}, governance={"data_classification": "restricted"})
    org = OrgBaseline(allowed_providers={"restricted": ["local"], "internal": ["*"]})
    errors = _errors(session, spec, org)
    assert errors == [
        {
            "path": "models.default",
            "message": "provider 'openai-main' is not allowed for 'restricted' data by the org baseline",
            "rule": "org_provider",
        }
    ]
    assert _errors(session, specs.chatbot(governance={"data_classification": "restricted"}), org) == []


def test_unregistered_provider_is_rejected(session):
    errors = _errors(session, specs.chatbot(models={"default": "@ghost/model"}))
    assert [e["rule"] for e in errors] == ["unknown_provider"]


def test_required_policy_must_be_present_and_enabled(session):
    org = OrgBaseline(required_policies=["pii-out"])
    assert [e["rule"] for e in _errors(session, specs.chatbot(), org)] == ["required_policy"]
    disabled = specs.chatbot(policies=[{"id": "pii-out", "type": "pii", "hooks": ["output"], "enabled": False}])
    assert [e["rule"] for e in _errors(session, disabled, org)] == ["required_policy"]
    enabled = specs.chatbot(policies=[{"id": "pii-out", "type": "pii", "hooks": ["output"]}])
    assert _errors(session, enabled, org) == []


def test_eval_gate_suite_must_exist_and_org_can_require_a_gate(session):
    gated = specs.chatbot(governance={"eval_gate": {"suite": "nope", "min_pass_rate": 0.5}})
    assert [e["rule"] for e in _errors(session, gated)] == ["unknown_suite"]
    org = OrgBaseline(require_gate_on_promote=True)
    assert [e["rule"] for e in _errors(session, specs.chatbot(), org)] == ["org_gate"]


def _router_spec(targets, kinds):
    spec = specs.reference("router")
    spec["driver"]["handoff_targets"] = targets
    spec["driver"]["handoff_kinds"] = kinds
    spec["driver"]["rules"] = {"inline": [{"task": "t", "label": "*", "action": "handoff", "target_kind": kinds[0]}]}
    spec["connectors"] = []
    return spec


def _classifier_provider(session):
    repo.create_provider(session, kind="custom", name="classifier_model", key_env=None,
                         base_url="http://classifier.local", ack_at=None)


def test_an_ambiguous_handoff_kind_is_rejected(session):
    _classifier_provider(session)
    _agent(session, "bot-a", "chatbot")
    _agent(session, "bot-b", "chatbot")
    errors = _errors(session, _router_spec(["bot-a", "bot-b"], ["chatbot"]))
    assert [e["rule"] for e in errors] == ["handoff_ambiguous"]


def test_an_external_handoff_target_is_rejected(session):
    _classifier_provider(session)
    _agent(session, "ext-bot", "chatbot", runtime="external")
    rules = {e["rule"] for e in _errors(session, _router_spec(["ext-bot"], ["chatbot"]))}
    assert "handoff_external" in rules


def test_a_resolvable_router_passes(session):
    _classifier_provider(session)
    _agent(session, "bot", "chatbot")
    _agent(session, "thinker", "reasoning")
    assert _errors(session, _router_spec(["bot", "thinker"], ["chatbot", "reasoning"])) == []


def test_router_classifier_slot_must_be_a_custom_kind_model(session):
    _agent(session, "bot", "chatbot")
    spec = _router_spec(["bot"], ["chatbot"])
    spec["models"]["classification"] = "qwen3:8b"
    assert [e["rule"] for e in _errors(session, spec)] == ["classifier_slot"]
