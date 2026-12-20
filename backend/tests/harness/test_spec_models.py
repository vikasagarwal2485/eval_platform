"""`add-config-first-agent-harness` tasks 2.1-2.4: the `harness/v1` models, structural cross-checks, the restricted
template renderer and content hashing (spec `agent-harness-spec`)."""

from __future__ import annotations

import json

import pytest
import yaml

from app.harness import templating
from app.harness.spec import AgentSpec
from app.harness.validate import validate_document
from tests.harness import specs


def _issues(source) -> list[dict]:
    return validate_document(None, source).as_dict()["errors"]


def _rules(source) -> set[str]:
    return {i["rule"] for i in _issues(source)}


# ------------------------------------------------------------------ 2.1 models
def test_a_minimal_spec_is_accepted_with_defaults():
    report = validate_document(None, specs.chatbot(instructions=None) | {"instructions": {}})
    assert report.ok, report.as_dict()
    spec = report.spec
    assert spec.instructions.skills == [] and spec.instructions.system_prompt is None
    assert spec.policies == [] and spec.connectors == []
    assert spec.governance.data_classification == "internal"
    assert spec.history().enabled is True  # chatbot profile default


def test_history_defaults_off_for_non_chatbot_profiles():
    report = validate_document(None, specs.classification())
    assert report.ok, report.as_dict()
    assert report.spec.history().enabled is False


def test_unknown_field_is_rejected_with_its_path():
    issues = _issues(specs.chatbot(polices=[]))
    assert {"path": "polices", "message": "unknown field 'polices' (not part of harness/v1)", "rule": "unknown_field"} in issues


def test_unknown_nested_field_path_omits_union_tags():
    spec = specs.pipeline()
    spec["driver"]["steps"][0]["temprature"] = 0.2
    paths = [i["path"] for i in _issues(spec)]
    assert "driver.steps[0].temprature" in paths


def test_unknown_api_version_is_rejected_naming_the_supported_one():
    issues = _issues(specs.chatbot(apiVersion="harness/v2"))
    assert issues[0]["path"] == "apiVersion"
    assert "harness/v1" in issues[0]["message"]


def test_declared_model_object_shape_is_accepted():
    spec = specs.chatbot(models={"default": {"model": "qwen3:8b", "params": {"temperature": 0.2}, "fallback": "gemma4:e4b"}})
    assert validate_document(None, spec).ok


# ------------------------------------------------------------------ 2.2 structural cross-checks (one per rule)
def test_profile_and_driver_must_agree():
    spec = specs.pipeline()
    spec["profile"] = "chatbot"
    issues = [i for i in _issues(spec) if i["rule"] == "profile_driver"]
    assert issues and "single_shot" in issues[0]["message"]


def test_classification_needs_labels():
    spec = specs.classification(output={}, policies=[])
    assert "classification_labels" in _rules(spec)


def test_qa_needs_a_tool_step_through_a_declared_connector():
    spec = specs.pipeline(profile="qa")
    issues = [i for i in _issues(spec) if i["rule"] == "qa_retrieval"]
    assert issues and "connector" in issues[0]["message"]


def test_step_naming_an_undeclared_slot_is_rejected():
    spec = specs.pipeline()
    del spec["models"]["generation"]
    issues = [i for i in _issues(spec) if i["rule"] == "undeclared_slot"]
    assert issues == [
        {"path": "driver.steps[1].model", "message": "model slot 'generation' is not declared in models", "rule": "undeclared_slot"}
    ]


def test_unused_slot_is_rejected():
    spec = specs.chatbot(models={"default": "qwen3:8b", "spare": "gemma4:e4b"})
    assert [i["path"] for i in _issues(spec) if i["rule"] == "unused_slot"] == ["models.spare"]


def test_invalid_fallback_reference_names_the_slots_fallback():
    spec = specs.chatbot(models={"default": {"model": "qwen3:8b", "fallback": "@bad"}})
    assert [i["path"] for i in _issues(spec) if i["rule"] == "invalid_model_ref"] == ["models.default.fallback"]


def test_template_referencing_a_later_step_names_both_steps():
    spec = specs.pipeline(
        steps=[
            {"id": "plan", "type": "llm", "model": "reasoning", "prompt": "{steps.solve.output}"},
            {"id": "solve", "type": "llm", "model": "generation", "prompt": "{input}"},
        ]
    )
    msgs = [i["message"] for i in _issues(spec) if i["rule"] == "template_variable"]
    assert msgs == ["step 'plan' references the output of step 'solve', which runs after it"]


def test_template_referencing_an_unknown_variable_names_it():
    spec = specs.pipeline(steps=[{"id": "a", "type": "llm", "model": "reasoning", "prompt": "{question}"}])
    msgs = [i["message"] for i in _issues(spec) if i["rule"] == "template_variable"]
    assert len(msgs) == 1 and "{question}" in msgs[0]


def test_duplicate_step_ids_are_rejected():
    spec = specs.pipeline(
        steps=[
            {"id": "a", "type": "llm", "model": "reasoning", "prompt": "{input}"},
            {"id": "a", "type": "llm", "model": "reasoning", "prompt": "{input}"},
        ]
    )
    assert "duplicate_step_id" in _rules(spec)


def test_duplicate_policy_ids_are_rejected():
    p = {"id": "p", "type": "pii", "hooks": ["output"]}
    assert "duplicate_policy_id" in _rules(specs.chatbot(policies=[p, p]))


def test_a_policy_naming_an_unsupported_hook_is_rejected():
    p = {"id": "len", "type": "input_length", "hooks": ["output"], "config": {"max_chars": 10}}
    issues = [i for i in _issues(specs.chatbot(policies=[p])) if i["rule"] == "unsupported_hook"]
    assert issues and issues[0]["path"] == "policies[0].hooks"


def test_output_step_must_exist():
    spec = specs.pipeline()
    spec["driver"]["output"] = "nope"
    assert "unknown_output_step" in _rules(spec)


def test_tool_step_must_use_a_declared_connector_and_tool():
    spec = specs.pipeline(
        steps=[
            {"id": "fetch", "type": "tool", "connector": "kb", "tool": "search", "arguments": {"query": "{input}"}},
            {"id": "answer", "type": "llm", "model": "generation", "prompt": "{steps.fetch.output}"},
        ]
    )
    assert "undeclared_connector" in _rules(spec)
    spec["connectors"] = [{"name": "kb", "tools": ["other"]}]
    assert "undeclared_tool" in _rules(spec)
    spec["connectors"] = [{"name": "kb", "tools": ["search"]}]
    assert validate_document(None, spec).ok


def test_classic_rules_routers_are_rejected():
    """Routers route by the shared task catalog only; inline rules, a routing connector and the fields that went with
    them no longer parse."""
    spec = specs.catalog_router()
    spec["driver"]["rules"] = {"inline": [{"head": "spam", "routes": [{"label": "spam", "action": "short_circuit"}]}]}
    assert any(i["path"].startswith("driver.rules") for i in _issues(spec))
    for field, value in (("handoff_kinds", ["chatbot"]), ("emit_difficulty", True)):
        spec = specs.catalog_router()
        spec["driver"][field] = value
        assert any(i["path"] == f"driver.{field}" for i in _issues(spec)), field


def test_a_stored_catalog_router_with_the_retired_defaults_still_loads():
    spec = specs.catalog_router()
    spec["driver"].update(handoff_kinds=[], emit_difficulty=False)
    normalized = AgentSpec.model_validate(spec).normalized()["driver"]
    assert "handoff_kinds" not in normalized and "emit_difficulty" not in normalized


def test_output_schema_policy_needs_something_to_check():
    p = {"id": "s", "type": "output_schema", "hooks": ["output"]}
    assert "policy_config" in _rules(specs.chatbot(policies=[p]))


def test_invalid_pattern_guard_regex_is_rejected():
    p = {"id": "g", "type": "pattern_guard", "hooks": ["input"], "config": {"patterns": ["("]}}
    assert "policy_config" in _rules(specs.chatbot(policies=[p]))


# ------------------------------------------------------------------ 2.3 templates
def test_template_renders_input_and_earlier_steps():
    out = templating.render("Problem: {input}\n\nPlan:\n{steps.plan.output}", input="2+2", steps={"plan": "1. add"})
    assert out == "Problem: 2+2\n\nPlan:\n1. add"


def test_template_escapes():
    assert templating.render('{{"a": {input}}}', input="1", steps={}) == '{"a": 1}'


@pytest.mark.parametrize("bad", ["{input.__class__}", "{input[0]}", "{input!r}", "{input:>10}", "{steps.a.output.x}"])
def test_attribute_index_and_format_access_is_rejected(bad):
    with pytest.raises(templating.TemplateError):
        templating.render(bad, input="x", steps={"a": "y"})


def test_history_renders_the_conversation():
    """add-human-handoff-ledger 9.9: `{history}`, with a person's reply kept as stored."""
    text = templating.history_text([
        {"role": "user", "content": "I was charged twice"},
        {"role": "assistant", "content": "I've passed this to our billing team."},
        {"role": "assistant", "content": "[Reply from billing-support] Refunded; 3-5 days."},
    ])
    assert text == ("Customer: I was charged twice\nAgent: I've passed this to our billing team.\n"
                    "[Reply from billing-support] Refunded; 3-5 days.")
    assert templating.render("{history}\n\nQ: {input}", input="when?", steps={}, history=text).endswith("Q: when?")
    assert templating.render("{history}Q", input="x", steps={}) == "Q"  # no conversation: empty
    with pytest.raises(templating.TemplateError):
        templating.variables("{history.__class__}")


def test_history_is_allowed_in_llm_prompts_only():
    ok = specs.pipeline(steps=[{"id": "a", "type": "llm", "model": "generation", "prompt": "{history}\n{input}"}])
    assert "template_variable" not in _rules(ok)
    tool = specs.pipeline(steps=[
        {"id": "r", "type": "tool", "connector": "kb-search", "tool": "search", "arguments": {"query": "{history}"}},
        {"id": "a", "type": "llm", "model": "generation", "prompt": "{input}"}])
    assert any(i["rule"] == "template_variable" and i["path"] == "driver.steps[0].arguments"
               and "{history}" in i["message"] for i in _issues(tool))


def test_unbalanced_braces_are_rejected():
    for bad in ["{input", "a } b"]:
        with pytest.raises(templating.TemplateError):
            templating.variables(bad)


# ------------------------------------------------------------------ 2.4 hashing
def test_yaml_and_json_forms_have_the_same_hash():
    spec = specs.reference("reasoning")
    as_yaml = yaml.safe_dump(spec, sort_keys=False)
    as_json = json.dumps(spec)
    assert validate_document(None, as_yaml).spec_hash == validate_document(None, as_json).spec_hash


def test_reordered_and_reindented_copy_has_the_same_hash():
    spec = specs.reference("reasoning")
    reordered = dict(reversed(list(spec.items())))
    text = json.dumps(reordered, indent=7)
    assert validate_document(None, spec).spec_hash == validate_document(None, text).spec_hash


def test_spelling_out_a_default_does_not_change_the_hash():
    a = specs.chatbot()
    b = specs.chatbot(policies=[], connectors=[], description="")
    assert validate_document(None, a).spec_hash == validate_document(None, b).spec_hash


def test_a_changed_value_changes_the_hash():
    a = specs.chatbot()
    b = specs.chatbot(models={"default": "gemma4:e4b"})
    assert validate_document(None, a).spec_hash != validate_document(None, b).spec_hash
