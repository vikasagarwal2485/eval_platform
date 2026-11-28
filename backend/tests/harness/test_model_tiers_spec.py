"""`add-tiered-model-routing` tasks 1.1-1.3: tiered slots in the `harness/v1` spec (spec `agent-harness-model-tiers`,
"A model slot can declare tiers"; design.md D1, D2)."""

from __future__ import annotations

import pytest

from app import repo
from app.harness.hashing import content_hash
from app.harness.org_policy import OrgBaseline
from app.harness.spec import AgentSpec, TieredSlot
from app.harness.validate import validate_document
from tests.harness import specs

# Content hashes of the six reference specs as seeded *before* this change (read back from a pre-change database):
# the spec "An untiered spec is unchanged" pins them.
PRE_CHANGE_HASHES = {
    "chatbot": "d5dde917707750c6003506da6b5d2a1dcc0fd873bc3d16cb24ad0c5644250462",
    "reasoning": "7b6e54550bc2b72812dbed060da259f7075df446df3f1823d112cdfd6894fad8",
    # router: its classifier slot was repointed from the duplicate `@context-classifier/multi-task` registration to
    # the existing `@classifier_model/classifier_model` (same service); nothing else in it changed.
    "router": "92f80dcf187590eae87f232463ba8f2a5dd246d1f58c08029a0a3c90503da610",
    "classification": "0ccc22c322fa1ab6ad3aa0997d805bf875d93308c86dde45727b914096992a22",
    "qa": "a8e534e46788f346373001c7b7d4f7938152b9a5fb706be477a2774d4345475a",
    "generation": "a65b7ba529654e535a768abd55e635875472317b76465c1047e885215342bca6",
}

D1_EXAMPLE = """
apiVersion: harness/v1
kind: AgentSpec
name: d1-example
profile: reasoning
models:
  classification: qwen2.5:0.5b
  reasoning:
    tiers:
      low:    qwen2.5:7b
      medium: qwen3:8b
      high:   { model: '@azure-main/gpt-5', fallback: qwen3:8b }
    default: medium
    thresholds: [0.35, 0.75]
driver:
  type: pipeline
  steps:
    - {id: plan, type: llm, model: reasoning, prompt: "Plan: {input}"}
tiering:
  objective: { quality_floor: 0.80, max_cost_per_turn_usd: 0.02 }
  estimator: { model: classification }
  expected_completion_tokens: 512
"""


def _errors(spec, session=None, org=None):
    return validate_document(session, spec, org=org or OrgBaseline()).as_dict()["errors"]


def _rules(spec, session=None, org=None):
    return {(e["path"], e["rule"]) for e in _errors(spec, session, org)}


# ------------------------------------------------------------------ 1.1 model + unchanged hashes
def test_the_design_example_parses_and_flattens_tiers():
    report = validate_document(None, D1_EXAMPLE)
    assert report.ok, report.as_dict()
    spec = report.spec
    slot = spec.models["reasoning"]
    assert isinstance(slot, TieredSlot) and slot.ordered_tiers() == ["low", "medium", "high"]
    assert spec.declared_models() == {
        "classification": "qwen2.5:0.5b",
        "reasoning__low": "qwen2.5:7b",
        "reasoning__medium": "qwen3:8b",
        "reasoning__high": {"model": "@azure-main/gpt-5", "fallback": "qwen3:8b"},
    }
    assert spec.tiering.objective.max_cost_per_turn_usd == 0.02


@pytest.mark.parametrize("name", sorted(PRE_CHANGE_HASHES))
def test_untiered_reference_specs_hash_exactly_as_before(name):
    spec = AgentSpec.model_validate(specs.reference(name))
    normalized = spec.normalized()
    assert "tiering" not in normalized and "emit_difficulty" not in normalized["driver"]
    assert content_hash(normalized) == PRE_CHANGE_HASHES[name]


def test_new_fields_are_kept_in_the_normalised_form_once_set():
    router = specs.reference("router")
    router["driver"]["emit_difficulty"] = True
    assert AgentSpec.model_validate(router).normalized()["driver"]["emit_difficulty"] is True
    assert "tiering" in AgentSpec.model_validate({**specs.tiered_chatbot(), "tiering": {}}).normalized()


@pytest.mark.parametrize(
    "difficulty,tier", [(None, "medium"), (0.0, "low"), (0.2, "low"), (0.35, "medium"), (0.5, "medium"),
                        (0.75, "high"), (0.9, "high"), (1.0, "high")],
)
def test_difficulty_maps_to_tiers_by_threshold(difficulty, tier):
    assert TieredSlot.model_validate(specs.tiered_slot()).select(difficulty) == tier


def test_a_threshold_of_1_keeps_a_tier_declared_but_unreachable():
    slot = TieredSlot.model_validate(specs.tiered_slot(thresholds=[0.4, 1.0]))
    assert [slot.select(d) for d in (0.1, 0.5, 0.95, 1.0)] == ["low", "medium", "medium", "medium"]
    equal = TieredSlot.model_validate(specs.tiered_slot(thresholds=[0.4, 0.4]))
    assert [equal.select(d) for d in (0.3, 0.4, 0.9)] == ["low", "high", "high"]  # medium unreachable


def test_two_tier_slot_selects_between_its_tiers():
    slot = TieredSlot.model_validate(
        specs.tiered_slot(tiers={"low": "a:1", "high": "b:1"}, default="low", thresholds=[0.6]))
    assert [slot.select(d) for d in (None, 0.59, 0.6)] == ["low", "low", "high"]


# ------------------------------------------------------------------ 1.2 structural rules
def test_a_tiered_slot_is_accepted():
    assert _errors(specs.tiered_chatbot()) == []
    assert _errors(specs.tiered_pipeline()) == []


def test_mismatched_thresholds_are_rejected():
    spec = specs.chatbot(models={"default": specs.tiered_slot(thresholds=[0.5])})
    [err] = _errors(spec)
    assert err["path"] == "models.default.thresholds" and err["rule"] == "tier_thresholds"
    assert "3 tiers need exactly 2 threshold(s)" in err["message"]


@pytest.mark.parametrize("thresholds", [[0.0, 0.5], [0.5, 1.2], [0.8, 0.3]])
def test_thresholds_must_be_non_decreasing_in_0_1(thresholds):
    spec = specs.chatbot(models={"default": specs.tiered_slot(thresholds=thresholds)})
    assert ("models.default.thresholds", "tier_thresholds") in _rules(spec)


def test_default_must_be_a_declared_tier():
    slot = specs.tiered_slot(tiers={"low": "a:1", "medium": "b:1"}, default="high", thresholds=[0.5])
    assert ("models.default.default", "tier_default") in _rules(specs.chatbot(models={"default": slot}))


def test_a_single_tier_is_rejected_with_its_path():
    slot = specs.tiered_slot(tiers={"low": "a:1"}, thresholds=[])
    errors = _errors(specs.chatbot(models={"default": slot}))
    assert any(e["path"] == "models.default.tiers" for e in errors), errors
    assert not any("unknown field 'tiers'" in e["message"] for e in errors)  # only the tier table's own errors


def test_an_unknown_tier_name_is_rejected():
    slot = specs.tiered_slot(tiers={"low": "a:1", "huge": "b:1"}, thresholds=[0.5])
    assert any(e["path"].startswith("models.default.tiers") for e in _errors(specs.chatbot(models={"default": slot})))


def test_double_underscore_is_reserved_in_slot_names():
    spec = specs.chatbot(models={"my__slot": "qwen3:8b"}, driver={"type": "single_shot", "model": "my__slot"})
    assert ("models.my__slot", "reserved_slot_name") in _rules(spec)


def test_tiering_without_a_tiered_slot_is_rejected():
    assert ("tiering", "tiering_unused") in _rules(specs.chatbot(tiering={}))


def test_the_estimator_must_name_an_untiered_declared_slot():
    tiered = specs.tiered_pipeline(tiering={"estimator": {"model": "reasoning"}})
    assert ("tiering.estimator.model", "tier_estimator") in _rules(tiered)
    missing = specs.tiered_pipeline(tiering={"estimator": {"model": "nope"}})
    assert ("tiering.estimator.model", "undeclared_slot") in _rules(missing)
    ok = specs.tiered_pipeline(tiering={"estimator": {"model": "classification"}})
    assert _errors(ok) == []


def test_an_estimator_slot_counts_as_used():
    spec = specs.tiered_chatbot(tiering={"estimator": {"model": "rater"}})
    spec["models"]["rater"] = "qwen2.5:0.5b"
    assert _errors(spec) == []


def test_a_tier_model_reference_is_checked_at_its_path():
    slot = specs.tiered_slot(tiers={"low": "qwen3:8b", "medium": "@", "high": {"model": "qwen3:8b", "fallback": "@"}})
    rules = _rules(specs.chatbot(models={"default": slot}))
    assert ("models.default.tiers.medium", "invalid_model_ref") in rules
    assert ("models.default.tiers.high.fallback", "invalid_model_ref") in rules


def test_the_router_classifier_cannot_be_tiered():
    router = specs.reference("router")
    router["models"]["classification"] = specs.tiered_slot()
    assert ("models.classification", "tier_classifier") in _rules(router)


# ------------------------------------------------------------------ 1.3 platform checks per tier
def test_a_slot_whose_every_tier_is_forbidden_is_rejected_but_an_allowed_tier_covers_the_rest(session):
    """add-classification-aware-model-routing (design.md D6): a forbidden tier is accepted when another tier of its
    slot is allowed - the runtime skips it for requests it may not serve; with no allowed tier it is still rejected."""
    repo.create_provider(session, kind="azure-openai", name="azure-main", key_env="AZ", base_url="https://x.openai.azure.com",
                         ack_at=None)
    org = OrgBaseline(allowed_providers={"public": ["*"], "internal": ["*"], "confidential": ["local"],
                                         "restricted": ["local"]})
    mixed = specs.tiered_slot(tiers={"low": "qwen3:8b", "medium": "qwen3:8b", "high": "@azure-main/gpt-5"})
    spec = specs.chatbot(models={"default": mixed}, governance={"data_classification": "confidential"})
    assert _errors(spec, session, org) == []
    cloud = specs.tiered_slot(tiers={"low": "@azure-main/a", "high": "@azure-main/gpt-5"}, default="low", thresholds=[0.5])
    spec = specs.chatbot(models={"default": cloud}, governance={"data_classification": "confidential"})
    assert {(e["path"], e["rule"]) for e in _errors(spec, session, org)} == {
        ("models.default.tiers.low", "org_provider"), ("models.default.tiers.high", "org_provider")}

def test_an_unregistered_tier_provider_is_rejected(session):
    slot = specs.tiered_slot(tiers={"low": "qwen3:8b", "high": "@nowhere/gpt-5"}, thresholds=[0.5])
    errors = _errors(specs.chatbot(models={"default": slot}), session)
    assert {"path": "models.default.tiers.high", "rule": "unknown_provider",
            "message": "no registered provider named 'nowhere'"} in errors


# ------------------------------------------------------------------ 1.4 org per-turn cap
def test_the_org_cap_bounds_the_specs_ceiling():
    from app.harness.budgets import effective_limits
    from app.harness.tiering.selection import effective_ceiling

    spec = AgentSpec.model_validate(specs.tiered_chatbot(tiering={"objective": {"max_cost_per_turn_usd": 0.05}}))
    org = OrgBaseline(budget_caps={"max_cost_per_turn_usd": 0.02})
    assert effective_ceiling(spec, org.budget_caps, effective_limits(spec.budgets, org.budget_caps)) == 0.02
    assert effective_ceiling(spec, OrgBaseline().budget_caps, {}) == 0.05
    # the run's own cost budget bounds it too, but only once a tier ceiling is declared at all
    assert effective_ceiling(spec, OrgBaseline().budget_caps, {"max_cost_usd": 0.01}) == 0.01
    plain = AgentSpec.model_validate(specs.tiered_chatbot())
    assert effective_ceiling(plain, OrgBaseline().budget_caps, {"max_cost_usd": 0.01}) is None


def test_an_unset_org_cap_leaves_the_baseline_hash_unchanged():
    from app.harness.hashing import content_hash

    assert "max_cost_per_turn_usd" not in OrgBaseline().model_dump(mode="json")["budget_caps"]
    # the permissive baseline seeded before add-classification-aware-model-routing, and the hash it has carried
    # since add-config-first-agent-harness (the shipped file has since gained sensitive-data rules)
    seeded = OrgBaseline.model_validate({
        "policies": [], "required_policies": [],
        "budget_caps": {"max_llm_calls": 50, "max_tool_calls": 50, "max_total_tokens": 2000000, "max_cost_usd": 50.0,
                        "timeout_s": 1800, "max_handoff_depth": 3, "max_concurrent_turns": 16},
        "allowed_connectors": ["*"], "allowed_providers": dict.fromkeys(
            ("public", "internal", "confidential", "restricted"), ["*"]),
        "require_gate_on_promote": False, "require_gate_on_rollback": False,
    })
    assert content_hash(seeded.model_dump(mode="json")) == (
        "dab09ef5cb590a97f696c1e5ea9eedc14a0f022fc79ff732b090e4e2edcf52e2"
    )


# ------------------------------------------------------------------ 1.5 published schema
def test_tiered_specs_validate_against_the_published_schema():
    import json

    import yaml
    from jsonschema import Draft202012Validator

    schema = json.loads((specs.ROOT / "harness" / "schema" / "agent-spec.v1.json").read_text())
    validator = Draft202012Validator(schema)
    for doc in (yaml.safe_load(D1_EXAMPLE), specs.tiered_chatbot(), specs.tiered_pipeline()):
        assert not list(validator.iter_errors(doc))
    bad = specs.chatbot(models={"default": {"tiers": {"low": "a:1"}, "default": "low", "thresholds": [], "x": 1}})
    assert list(validator.iter_errors(bad))
