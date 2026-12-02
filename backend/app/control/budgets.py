"""Per-turn budgets for external agents (add-shared-control-plane D4 step 5), generalised from the hosted
`BudgetMeter`.

A hosted turn keeps its usage in memory, because one process runs the whole turn. An external turn's calls arrive at
the gateway one by one, so its usage lives in `control_turn_usage`, keyed by (agent, turn external id):
- **`check_and_reserve`**, at decision time: refuses a call when the turn has already made `max_llm_calls`, or
  reached `max_total_tokens` or `max_cost_usd`, and otherwise counts the call;
- **`record_usage`**, after the call: adds the tokens and cost the gateway reports.

A call with no turn id has no per-turn budget (design.md D3).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ControlTurnUsage, utcnow


@dataclass(frozen=True)
class BudgetRefusal:
    budget: str  # max_llm_calls | max_total_tokens | max_cost_usd
    limit: float
    used: float

    @property
    def reason(self) -> str:
        return f"the turn's {self.budget} of {self.limit:g} is used up ({self.used:g})"


def _row(session: Session, agent_id: int, turn: str, *, create: bool) -> ControlTurnUsage | None:
    row = session.scalar(select(ControlTurnUsage).where(
        ControlTurnUsage.agent_id == agent_id, ControlTurnUsage.turn_external_id == turn))
    if row is None and create:
        row = ControlTurnUsage(agent_id=agent_id, turn_external_id=turn, llm_calls=0, tokens=0, cost=0.0)
        session.add(row)
        session.flush()
    return row


def check(session: Session, agent_id: int, turn: str | None, caps) -> BudgetRefusal | None:
    """The cap the next call of `turn` would exceed, or None."""
    if turn is None:
        return None
    row = _row(session, agent_id, turn, create=False)
    calls, tokens, cost = (row.llm_calls, row.tokens, row.cost) if row else (0, 0, 0.0)
    if caps.max_llm_calls is not None and calls + 1 > caps.max_llm_calls:
        return BudgetRefusal("max_llm_calls", caps.max_llm_calls, calls)
    if caps.max_total_tokens is not None and tokens >= caps.max_total_tokens:
        return BudgetRefusal("max_total_tokens", caps.max_total_tokens, tokens)
    if caps.max_cost_usd is not None and cost >= caps.max_cost_usd:
        return BudgetRefusal("max_cost_usd", caps.max_cost_usd, cost)
    return None


def check_and_reserve(session: Session, agent_id: int, turn: str | None, caps) -> BudgetRefusal | None:
    """`check`, then counts the call against the turn when it is allowed."""
    refusal = check(session, agent_id, turn, caps)
    if refusal is None and turn is not None:
        row = _row(session, agent_id, turn, create=True)
        row.llm_calls += 1
        row.updated_at = utcnow()
    return refusal


def record_usage(session: Session, agent_id: int, turn: str | None, *, tokens: int | None, cost: float | None) -> None:
    if turn is None:
        return
    row = _row(session, agent_id, turn, create=True)
    row.tokens += int(tokens or 0)
    row.cost += float(cost or 0.0)
    row.updated_at = utcnow()


def usage(session: Session, agent_id: int, turn: str) -> dict:
    row = _row(session, agent_id, turn, create=False)
    return {"llm_calls": row.llm_calls, "tokens": row.tokens, "cost": row.cost} if row else {
        "llm_calls": 0, "tokens": 0, "cost": 0.0}
