"""One shape for a run's turns, hosted or external, so the Runs tab shows both the same way.

A hosted run (`harness_run`) answers one turn and may route it on to other hosted agents (child runs); an external
Test console run (`external_test_run`) spawns the agent's script, whose turns - its own and its hand-off children's -
are found through the run's test grants. Either way the Runs tab shows one card per turn, in the shape
`test_runs.detail` already gives an external run's turns:

    turn_id, external_id, agent_id, agent_name, role ("own" | "handoff"), status, input, output, error, traffic,
    governance_revision, governance_detail, trace_id, usage {llm_calls, tool_calls, tokens}, decisions

A hosted turn adds what only the runtime records: `run_id`, `spans` (as the run ledger recorded them, each model
call's messages as sent) and `policy_decisions` (the run's policy hook decisions).

Routing is read the same way for both: a hosted router's run keeps its `routing_signal`; an external router reports
its routing as a `route` control decision whose first policy entry is the same record (signal, decision, catalog).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Agent, AgentTurn, HarnessRun


def route_record(decisions: list[dict]) -> dict | None:
    """The routing record an external router reported: its `route` decision's first policy entry (signal, decision,
    catalog), or None."""
    for d in decisions:
        if d.get("kind") != "route":
            continue
        for p in d.get("policies") or []:
            if isinstance(p, dict) and isinstance(p.get("decision"), dict) and isinstance(p.get("signal"), dict):
                return {"signal": p["signal"], "decision": p["decision"], "catalog": p.get("catalog") or {},
                        "shadow": p.get("shadow"), "classifier": p.get("classifier"),
                        "prompt_hash": p.get("prompt_hash")}
    return None


def _ordered_tree(session: Session, root: HarnessRun) -> list[HarnessRun]:
    """The run and every run under it, root first, then by start time."""
    from app.control.handoff import descendant_runs

    ids = descendant_runs(session, {root.id: root.id})
    runs = list(session.scalars(select(HarnessRun).where(HarnessRun.id.in_(list(ids)))))
    return sorted(runs, key=lambda r: (r.id != root.id, r.depth, r.started_at))


def hosted_turns(session: Session, root: HarnessRun) -> list[dict[str, Any]]:
    """A hosted run's turns: its own and those of the runs it routed to, each with its control decisions, recorded
    spans and policy decisions."""
    from app.core.test_runs import _decisions

    runs = _ordered_tree(session, root)
    keys = [(r.agent_id, r.turn_external_id) for r in runs]
    turns = {(t.agent_id, t.external_id): t for t in session.scalars(select(AgentTurn).where(
        AgentTurn.external_id.in_([k[1] for k in keys])))}
    names = dict(session.execute(select(Agent.id, Agent.name).where(Agent.id.in_({r.agent_id for r in runs}))).all())
    decisions = _decisions(session, keys)
    out = []
    for r in runs:
        t = turns.get((r.agent_id, r.turn_external_id))
        u = r.usage or {}
        out.append({
            "turn_id": t.id if t else None, "external_id": r.turn_external_id, "agent_id": r.agent_id,
            "agent_name": names.get(r.agent_id), "role": "own" if r.id == root.id else "handoff",
            "status": r.status, "input": r.input, "output": r.output, "error": r.error, "traffic": r.traffic,
            "governance_revision": r.revision_number, "governance_detail": t.governance_detail if t else None,
            "trace_id": t.trace_id if t else None,
            "usage": {"llm_calls": int(u.get("llm_calls") or 0), "tool_calls": int(u.get("tool_calls") or 0),
                      "tokens": int(u.get("total_tokens") or 0)},
            "decisions": decisions.get((r.agent_id, r.turn_external_id), []),
            "run_id": r.id, "spans": r.spans or [], "policy_decisions": r.decisions or [],
        })
    return out


def hosted_decision_counts(session: Session, runs: list[HarnessRun]) -> dict[str, dict[str, int]]:
    """For a page of hosted runs: decision counts by outcome over each run's tree - the control plane's decisions on
    every turn, plus the runs' own policy decisions - so the list reads like an external run's."""
    from app.control.handoff import descendant_runs
    from app.core.test_runs import _decision_counts

    if not runs:
        return {}
    tree = descendant_runs(session, {r.id: r.id for r in runs})
    rows = list(session.scalars(select(HarnessRun).where(HarnessRun.id.in_(list(tree)))))
    control = _decision_counts(session, [(r.agent_id, r.turn_external_id) for r in rows])
    out: dict[str, dict[str, int]] = {r.id: defaultdict(int) for r in runs}
    for r in rows:
        counts = out[tree[r.id]]
        for d, n in control.get((r.agent_id, r.turn_external_id), {}).items():
            counts[d] += n
        for d in r.decisions or []:
            counts[d.get("decision") or "deny"] += 1
    return {k: dict(v) for k, v in out.items()}


def external_handoffs(session: Session, turns: list[dict]) -> list[dict]:
    """The hand-offs to a person raised on an external run's turns, as one-line briefs."""
    from app.control.handoff import handoff_briefs
    from app.models import HumanHandoff

    keys = {(t["agent_id"], t["external_id"]) for t in turns}
    if not keys:
        return []
    hs = [h for h in session.scalars(select(HumanHandoff).where(
        HumanHandoff.turn_external_id.in_({k[1] for k in keys})).order_by(HumanHandoff.created_at))
        if (h.agent_id, h.turn_external_id) in keys]
    return list(handoff_briefs(session, hs).values())
