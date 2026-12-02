"""add-shared-control-plane task 1.3: per-turn budgets for external turns."""

from __future__ import annotations

from app.control import budgets
from app.harness.org_policy import BudgetCaps
from tests.control.helpers import external_agent


def test_the_sixth_call_of_a_turn_is_refused_when_the_cap_is_five(session):
    agent = external_agent(session)
    caps = BudgetCaps(max_llm_calls=5)
    assert all(budgets.check_and_reserve(session, agent.id, "t1", caps) is None for _ in range(5))
    refusal = budgets.check_and_reserve(session, agent.id, "t1", caps)
    assert (refusal.budget, refusal.limit, refusal.used) == ("max_llm_calls", 5, 5)
    assert budgets.usage(session, agent.id, "t1")["llm_calls"] == 5  # a refused call is not counted
    assert budgets.check_and_reserve(session, agent.id, "t2", caps) is None  # another turn has its own budget


def test_token_and_cost_caps_use_reported_usage(session):
    agent = external_agent(session)
    caps = BudgetCaps(max_total_tokens=1000, max_cost_usd=0.05)
    assert budgets.check_and_reserve(session, agent.id, "t", caps) is None
    budgets.record_usage(session, agent.id, "t", tokens=600, cost=0.01)
    assert budgets.check(session, agent.id, "t", caps) is None
    budgets.record_usage(session, agent.id, "t", tokens=400, cost=0.0)
    assert budgets.check(session, agent.id, "t", caps).budget == "max_total_tokens"
    caps2 = BudgetCaps(max_cost_usd=0.01)
    assert budgets.check(session, agent.id, "t", caps2).budget == "max_cost_usd"


def test_a_call_without_a_turn_has_no_per_turn_budget(session):
    agent = external_agent(session)
    caps = BudgetCaps(max_llm_calls=1)
    assert budgets.check_and_reserve(session, agent.id, None, caps) is None
    assert budgets.check_and_reserve(session, agent.id, None, caps) is None
