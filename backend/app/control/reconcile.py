"""Turn reconciliation and governance status (add-shared-control-plane D7, specs `trace-ingestion` and
`agent-control-plane`).

`reconcile_turn`, when an external turn ends, compares the model calls the turn reports (`llm_calls`, or "any model
named" from an older SDK) with the control-plane decisions recorded for that agent and turn:

| turn reports | decided calls | governance |
|---|---|---|
| no calls | - | `none` |
| n calls | >= n | `governed` |
| n calls | 1 .. n-1 | `partial` |
| calls | 0 | `ungoverned` |

A router-kind turn with no catalog route decision, while the org baseline requires catalog routing, is
`ungoverned` with the reason `catalog_bypass`. A hosted turn is `governed` (or `none`): its runtime is the
enforcement. Governance never rejects an event; it is recorded on the turn.

`agent_status` summarises an agent's last 7 days: `ungoverned` (any ungoverned or partial turn), `monitored`
(monitor mode), `governed`, or `unknown` (no turns). Hosted agents are always `governed`.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Agent, AgentTurn, ControlDecision, utcnow

STATUS_WINDOW = timedelta(days=7)


def reconcile_turn(session: Session, agent: Agent, turn: AgentTurn, *, llm_calls: int | None) -> str:
    models = list(turn.models or [])
    if (agent.runtime or "external") == "hosted":
        turn.governance = "governed" if models or llm_calls else "none"
        turn.governance_detail = {"enforced_by": "harness"}
        return turn.governance

    def count(kind: str) -> int:
        return session.scalar(select(func.count()).select_from(ControlDecision).where(
            ControlDecision.agent_id == agent.id, ControlDecision.turn_external_id == turn.external_id,
            ControlDecision.kind == kind, ControlDecision.decision != "deny",
            ControlDecision.runtime != "evaluation")) or 0  # the platform judging this turn is not the agent's call

    decided, routes = count("model"), count("route")
    reported = llm_calls if llm_calls is not None else (None if models else 0)
    detail: dict = {"llm_calls": llm_calls, "decided": decided, "routes": routes}
    if reported == 0:
        state = "none"
    elif reported is None:  # an older SDK: it made calls, but did not say how many
        state = "governed" if decided else "ungoverned"
    elif decided >= reported:
        state = "governed"
    elif decided == 0:
        state = "ungoverned"
    else:
        state = "partial"
    if state != "ungoverned" and reported != 0 and agent.kind == "router" and routes == 0:
        from app.harness.org_policy import current_baseline

        if current_baseline(session).require_catalog_routing:
            state, detail["reason"] = "ungoverned", "catalog_bypass"
    if state in ("ungoverned", "partial") and "reason" not in detail:
        detail["reason"] = "model calls the control plane never decided (a direct provider call, or missing headers)"
    turn.governance, turn.governance_detail = state, detail
    return state


def agent_status(session: Session, agent: Agent) -> dict:
    if (agent.runtime or "external") == "hosted":
        return {"status": "governed", "enforced_by": "harness"}
    since = utcnow() - STATUS_WINDOW
    rows = session.execute(select(AgentTurn.governance, func.count()).where(
        AgentTurn.agent_id == agent.id, AgentTurn.created_at >= since, AgentTurn.governance.is_not(None),
        AgentTurn.traffic == "live",  # add-external-agent-policy-specs: Test console turns do not count
    ).group_by(AgentTurn.governance)).all()
    counts = {g: n for g, n in rows}
    total = session.scalar(select(func.count()).select_from(AgentTurn).where(
        AgentTurn.agent_id == agent.id, AgentTurn.created_at >= since, AgentTurn.traffic == "live",
        AgentTurn.author == "agent")) or 0
    would_deny = session.scalar(select(func.count()).select_from(ControlDecision).where(
        ControlDecision.agent_id == agent.id, ControlDecision.ts >= since,
        ControlDecision.would_decision == "deny", ControlDecision.runtime != "evaluation")) or 0
    if total == 0:
        status = "unknown"
    elif counts.get("ungoverned") or counts.get("partial"):
        status = "ungoverned"
    elif (agent.enforcement_mode or "enforce") == "monitor":
        status = "monitored"
    else:
        status = "governed"
    out = {"status": status, "turns": total, "by_governance": counts, "would_deny": would_deny}
    if status == "ungoverned":
        last = session.scalar(select(AgentTurn).where(
            AgentTurn.agent_id == agent.id, AgentTurn.created_at >= since, AgentTurn.traffic == "live",
            AgentTurn.governance.in_(("ungoverned", "partial"))).order_by(AgentTurn.id.desc()).limit(1))
        if last is not None:
            out["last_ungoverned_turn"] = {"id": last.id, "turn_id": last.external_id, "governance": last.governance,
                                           "reason": (last.governance_detail or {}).get("reason")}
    return out
