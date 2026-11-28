"""`add-config-first-agent-harness` tasks 3.1-3.5: the policy engine, the built-in policy types and the budget meter
(spec `agent-harness-policies`)."""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter

from app.harness.budgets import BudgetExceeded, BudgetMeter, effective_limits
from app.harness.org_policy import BudgetCaps
from app.harness.policies import PolicyDenied, PolicyEngine
from app.harness.policies.builtin import SchemaTarget, find_pii, luhn_ok, normalize_label
from app.harness.spec import Budgets, Policy

_policy = TypeAdapter(Policy)


def P(**kw) -> Policy:
    return _policy.validate_python(kw)


def _guard(pid, patterns, action="deny", hooks=("output",)):
    return P(id=pid, type="pattern_guard", hooks=list(hooks), action=action, config={"patterns": patterns})


# ------------------------------------------------------------------ 3.1 engine
def test_one_deny_outweighs_any_number_of_allows():
    allows = [_guard(f"a{i}", [f"never{i}"]) for i in range(3)]
    engine = PolicyEngine([], [*allows, _guard("blocker", ["secret plan"])])
    result = engine.run("output", "here is the secret plan")
    assert result.denied is not None and result.denied.policy_id == "blocker"
    assert engine.evaluated == 4


def test_org_policies_run_first_and_deny_short_circuits():
    org = [_guard("org-block", ["x"])]
    agent = [_guard("agent-block", ["x"])]
    engine = PolicyEngine(org, agent)
    result = engine.run("output", "x")
    assert result.denied.policy_id == "org-block" and result.denied.source == "org"
    assert engine.evaluated == 1  # the agent policy never ran


def test_redactions_compose_in_order():
    a = _guard("cats", ["cat"], action="redact")
    b = _guard("dogs", ["dog"], action="redact")
    engine = PolicyEngine([], [a, b])
    assert engine.check("output", "cat and dog") == "[REDACTED] and [REDACTED]"
    assert [d.policy_id for d in engine.decisions] == ["cats", "dogs"]


def test_decisions_never_contain_the_original_text():
    engine = PolicyEngine([], [P(id="pii", type="pii", hooks=["output"])])
    out = engine.check("output", "call me on 415-555-0132")
    assert "415" not in out
    record = str([d.as_dict() for d in engine.decisions])
    assert "415-555-0132" not in record
    d = engine.decisions[0]
    assert (d.hook, d.policy_id, d.decision, d.meta["types"]) == ("output", "pii", "redact", ["phone"])


def test_disabled_policies_do_not_run():
    engine = PolicyEngine([], [P(id="g", type="pattern_guard", hooks=["input"], enabled=False, config={"patterns": ["x"]})])
    assert engine.check("input", "x") == "x"


def test_check_raises_policy_denied():
    engine = PolicyEngine([], [_guard("b", ["bad"], hooks=["input"])])
    with pytest.raises(PolicyDenied, match="'b'"):
        engine.check("input", "bad input")


def test_pre_model_runs_over_each_message_and_pre_tool_over_each_argument_string():
    engine = PolicyEngine([], [P(id="pii", type="pii", hooks=["pre_model", "pre_tool"])])
    msgs = engine.check_messages("pre_model", [{"role": "user", "content": "mail a@b.co"}])
    assert msgs == [{"role": "user", "content": "mail [REDACTED_EMAIL]"}]
    args = engine.check_value("pre_tool", {"q": "a@b.co", "n": 3, "l": ["x@y.io"]})
    assert args == {"q": "[REDACTED_EMAIL]", "n": 3, "l": ["[REDACTED_EMAIL]"]}


# ------------------------------------------------------------------ 3.2 input_length, pattern_guard
def test_input_length():
    p = P(id="len", type="input_length", hooks=["input"], config={"max_chars": 5})
    engine = PolicyEngine([], [p])
    assert engine.run("input", "12345").allowed
    assert engine.run("input", "123456").denied.reason == "input is 6 characters, over the limit of 5"


def test_pattern_guard_allow_deny_redact():
    deny = PolicyEngine([], [_guard("d", [r"\bdrop table\b"], hooks=["input"])])
    assert deny.run("input", "select 1").allowed
    assert deny.run("input", "DROP TABLE users").denied is not None  # case-insensitive by default
    redact = PolicyEngine([], [_guard("r", [r"sk-[a-z0-9]+"], action="redact", hooks=["output"])])
    assert redact.check("output", "key sk-abc123 here") == "key [REDACTED] here"


# ------------------------------------------------------------------ 3.3 pii
@pytest.mark.parametrize(
    "kind,text",
    [
        ("email", "write to jane.doe+x@example.co.uk today"),
        ("phone", "call +1 415-555-0132 now"),
        ("phone", "ring (020) 7946 0958"),
        ("card", "card 4111 1111 1111 1111 exp 12/29"),
        ("card", "card 5500-0000-0000-0004"),
        ("ip", "from 192.168.10.254 ok"),
        ("ip", "from 2001:db8:85a3::8a2e:370:7334 ok"),
        ("national_id", "ssn 123-45-6789 on file"),
    ],
)
def test_pii_positive_fixtures(kind, text):
    redacted, counts = find_pii(text, [kind])
    assert counts == {kind: 1}, (redacted, counts)
    assert f"[REDACTED_{kind.upper()}]" in redacted


@pytest.mark.parametrize(
    "kind,text",
    [
        ("email", "the @ sign and example.com"),
        ("phone", "version 1.2.3 released in 2026"),
        ("card", "order 4111 1111 1111 1112"),  # fails the Luhn check
        ("ip", "version 1.2.3.4.5 and 999.1.1.1"),
        ("national_id", "ssn 000-12-3456 and 666-12-3456"),
    ],
)
def test_pii_negative_fixtures(kind, text):
    _, counts = find_pii(text, [kind])
    assert counts == {}


def test_luhn():
    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")


def test_pii_deny_mode():
    engine = PolicyEngine([], [P(id="p", type="pii", hooks=["input"], action="deny")])
    result = engine.run("input", "my email is a@b.co")
    assert result.denied is not None and result.denied.meta["types"] == ["email"]


def test_pii_redacts_a_card_before_it_could_look_like_a_phone():
    redacted, counts = find_pii("pay with 4111-1111-1111-1111", ["card", "phone"])
    assert counts == {"card": 1} and redacted == "pay with [REDACTED_CARD]"


# ------------------------------------------------------------------ 3.4 output_schema
LABELS = ["billing", "technical", "other"]


def _schema_policy(on_fail="retry_once", **cfg):
    return P(id="labels", type="output_schema", hooks=["post_model", "output"], config={"on_fail": on_fail, **cfg})


def test_a_classification_label_is_normalized_to_the_declared_spelling():
    engine = PolicyEngine([], [_schema_policy()], target=SchemaTarget(labels=tuple(LABELS)))
    assert engine.check("output", " Billing\n") == "billing"
    assert normalize_label("TECHNICAL.", LABELS) == "technical"


def test_an_invalid_label_gets_one_retry_then_is_denied():
    engine = PolicyEngine([], [_schema_policy()], target=SchemaTarget(labels=tuple(LABELS)))
    first = engine.run("post_model", "maybe billing?", retry_allowed=True)
    assert first.retry is not None and "billing, technical, other" in first.retry_prompt
    second = engine.run("post_model", "still not sure", retry_allowed=False)
    assert second.denied is not None and second.denied.policy_id == "labels"


def test_on_fail_deny_never_retries():
    engine = PolicyEngine([], [_schema_policy(on_fail="deny")], target=SchemaTarget(labels=tuple(LABELS)))
    assert engine.run("post_model", "nope", retry_allowed=True).denied is not None


def test_json_schema_validation():
    schema = {"type": "object", "required": ["score"], "properties": {"score": {"type": "integer"}}}
    engine = PolicyEngine([], [_schema_policy(on_fail="deny", json_schema=schema)])
    assert engine.check("output", '```json\n{"score": 3}\n```') == '{"score": 3}'
    assert engine.run("output", '{"score": "high"}').denied.reason.startswith("output does not match the schema")
    assert engine.run("output", "not json").denied.reason == "output is not valid JSON"


# ------------------------------------------------------------------ 3.5 budgets
def test_effective_limits_take_defaults_and_org_caps():
    limits = effective_limits(Budgets(max_llm_calls=20), BudgetCaps(max_llm_calls=10, timeout_s=60))
    assert limits["max_llm_calls"] == 10 and limits["timeout_s"] == 60 and limits["max_tool_calls"] == 16


def test_the_over_budget_model_call_is_refused_before_it_is_made():
    meter = BudgetMeter({"max_llm_calls": 4})
    for _ in range(4):
        meter.before_llm_call()
        meter.after_llm_call(1, 1, None)
    with pytest.raises(BudgetExceeded) as exc:
        meter.before_llm_call()
    assert exc.value.budget == "max_llm_calls" and meter.usage.llm_calls == 4


def test_cost_budget_is_checked_against_actual_usage():
    meter = BudgetMeter({"max_cost_usd": 0.01})
    meter.before_llm_call()
    with pytest.raises(BudgetExceeded) as exc:
        meter.after_llm_call(1000, 1000, 0.02)
    assert exc.value.budget == "max_cost_usd"


def test_token_and_tool_and_depth_budgets():
    meter = BudgetMeter({"max_total_tokens": 10, "max_tool_calls": 0, "max_handoff_depth": 1})
    with pytest.raises(BudgetExceeded):
        meter.after_llm_call(8, 5, None)
    with pytest.raises(BudgetExceeded) as exc:
        meter.before_tool_call()
    assert exc.value.budget == "max_tool_calls"
    meter.check_handoff_depth(1)
    with pytest.raises(BudgetExceeded):
        meter.check_handoff_depth(2)
