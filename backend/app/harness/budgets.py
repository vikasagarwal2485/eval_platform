"""The per-turn budget meter (spec `agent-harness-policies`, "Budgets bound every turn").

Each budget is checked *before* the call that would exceed it, so an over-budget call is never made; token and cost
budgets are also checked after each call against its actual usage. The effective limit of every budget is the
spec's value (or the platform default when it gives none), bounded by the org baseline's cap - so lowering a cap
takes effect on the very next turn of every agent.

The wall-clock budget (`timeout_s`) is enforced by the runtime with cancellation and ends a turn as `timeout`,
not `budget_exceeded`.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.harness.org_policy import BudgetCaps
from app.harness.spec import Budgets

PLATFORM_DEFAULTS: dict[str, float | int | None] = {
    "max_llm_calls": 16,
    "max_tool_calls": 16,
    "max_total_tokens": None,  # unbounded unless the spec or org sets one
    "max_cost_usd": None,
    "timeout_s": 600.0,
    "max_handoff_depth": 2,
    "max_concurrent_turns": 4,
}

_LABELS = {
    "max_llm_calls": "model-call budget (max_llm_calls)",
    "max_tool_calls": "tool-call budget (max_tool_calls)",
    "max_total_tokens": "token budget (max_total_tokens)",
    "max_cost_usd": "cost budget (max_cost_usd)",
    "max_handoff_depth": "hand-off depth budget (max_handoff_depth)",
    "max_cost_per_turn_usd": "per-turn tier cost ceiling (max_cost_per_turn_usd)",
}


class BudgetExceeded(Exception):
    def __init__(self, budget: str, limit, used):
        super().__init__(f"{_LABELS.get(budget, budget)} exhausted: limit {limit}, used {used}")
        self.budget = budget
        self.limit = limit
        self.used = used


def effective_limits(budgets: Budgets, caps: BudgetCaps) -> dict[str, float | int | None]:
    out: dict[str, float | int | None] = {}
    for name, default in PLATFORM_DEFAULTS.items():
        value = getattr(budgets, name)
        if value is None:
            value = default
        cap = getattr(caps, name)
        if cap is not None:
            value = cap if value is None else min(value, cap)
        out[name] = value
    return out


@dataclass
class Usage:
    llm_calls: int = 0
    tool_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float | None = None
    duration_ms: float | None = None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def as_dict(self) -> dict:
        return {
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost": self.cost,
            "duration_ms": self.duration_ms,
        }


class BudgetMeter:
    def __init__(self, limits: dict[str, float | int | None]):
        self.limits = limits
        self.usage = Usage()

    def _over(self, name: str, used) -> None:
        limit = self.limits.get(name)
        if limit is not None and used > limit:
            raise BudgetExceeded(name, limit, used)

    # -- model calls
    def before_llm_call(self) -> None:
        self._over("max_llm_calls", self.usage.llm_calls + 1)
        limit = self.limits.get("max_total_tokens")
        if limit is not None and self.usage.total_tokens >= limit:
            raise BudgetExceeded("max_total_tokens", limit, self.usage.total_tokens)
        limit = self.limits.get("max_cost_usd")
        if limit is not None and (self.usage.cost or 0.0) >= limit:
            raise BudgetExceeded("max_cost_usd", limit, self.usage.cost)

    def after_llm_call(self, prompt_tokens: int | None, completion_tokens: int | None, cost: float | None) -> None:
        self.usage.llm_calls += 1
        self.usage.prompt_tokens += prompt_tokens or 0
        self.usage.completion_tokens += completion_tokens or 0
        if cost is not None:
            self.usage.cost = (self.usage.cost or 0.0) + cost
        self._over("max_total_tokens", self.usage.total_tokens)
        if self.usage.cost is not None:
            self._over("max_cost_usd", self.usage.cost)

    # -- tool calls
    def before_tool_call(self) -> None:
        self._over("max_tool_calls", self.usage.tool_calls + 1)

    def after_tool_call(self) -> None:
        self.usage.tool_calls += 1

    # -- hand-offs
    def check_handoff_depth(self, child_depth: int) -> None:
        self._over("max_handoff_depth", child_depth)
