"""External test runs (openspec change `add-external-test-run-ledger`).

A Test console run of an external agent is recorded before its script starts (D3) and completed when it returns. Its
grants - its own and, for a router, one per hand-off target (D5) - belong to it. A turn reported under one of those
grants records the grant, so the run's turns are exactly the turns of its grants, whoever reported them (D2). The
list summary is computed when read, over the turns' usage and control-plane decisions (D4).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.control import test_grants
from app.models import (
    Agent,
    AgentTurn,
    ControlDecision,
    ControlTestGrant,
    ControlTurnUsage,
    ExternalTestRun,
    utcnow,
)

STDERR_LIMIT = 8 * 1024
# a router hand-off child's grant, next to that target's credentials (D5) - mirrors `_HANDOFF_ENV_BY_KIND`
HANDOFF_GRANT_ENV_BY_KIND: dict[str, str] = {
    "reasoning": "EVAL_REASONING_AGENT_TEST_GRANT",
    "chatbot": "EVAL_CHATBOT_AGENT_TEST_GRANT",
    "qa": "EVAL_QA_AGENT_TEST_GRANT",
}
FINAL_STATUSES = ("ok", "error", "timeout", "spawn_failed", "abandoned")


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _iso(dt: datetime | None) -> str | None:
    dt = _aware(dt)
    return dt.isoformat() if dt else None


def tail(text: str | None, limit: int = STDERR_LIMIT) -> str | None:
    """The last `limit` characters of a process's stderr - where its error is."""
    if not text:
        return None
    return text if len(text) <= limit else "…" + text[-limit:]


# ------------------------------------------------------------------ recording
@dataclass
class Started:
    run: ExternalTestRun
    env: dict[str, str] = field(default_factory=dict)  # the spawn's grant variables


def start(session: Session, agent: Agent, *, actor: str, requested_revision: str, revision_id: int | None,
          governance_revision: int | None, input: str, system_prompt: str | None, skills: list[str], ttl_s: float,
          handoff_targets: dict[str, Agent] | None = None, traffic: str = "test") -> Started:
    """Creates the run (`running`) and its grants: the agent's own (staged `revision_id`, or the active revision) and,
    for a router, one grant per hand-off target kind on that target's active revision. `traffic` (D9): `live` for a
    live-revision run with no instructions override - its turns, and its children's, are ordinary live turns - and
    `test` otherwise. Does not commit."""
    run = ExternalTestRun(id=uuid.uuid4().hex, agent_id=agent.id, actor=actor, requested_revision=requested_revision,
                          revision_id=revision_id, governance_revision=governance_revision, input=input,
                          system_prompt=system_prompt, skills=list(skills), status="running", started_at=utcnow(),
                          traffic=traffic)
    session.add(run)
    session.flush()
    token, _ = test_grants.issue(session, agent, revision_id=revision_id, ttl_s=ttl_s, actor=actor,
                                 test_run_id=run.id, traffic=traffic)
    env = {test_grants.ENV: token}
    for kind, target in (handoff_targets or {}).items():
        var = HANDOFF_GRANT_ENV_BY_KIND.get(kind)
        if var is None:
            continue
        child_token, _ = test_grants.issue(session, target, revision_id=None, ttl_s=ttl_s, actor=actor,
                                           test_run_id=run.id, traffic=traffic)
        env[var] = child_token
    return Started(run, env)


def finish(session: Session, run_id: str, *, status: str, returncode: int | None = None,
           stderr: str | None = None) -> None:
    """Completes a run and revokes all of its grants. Does not commit."""
    run = session.get(ExternalTestRun, run_id)
    if run is None:
        return
    run.status, run.returncode, run.stderr, run.ended_at = status, returncode, tail(stderr), utcnow()
    test_grants.revoke_run(session, run_id)


def discard(session: Session, run_id: str) -> None:
    """Removes a run that never spawned (the agent was busy); its grants go with it."""
    run = session.get(ExternalTestRun, run_id)
    if run is not None:
        session.delete(run)
        session.flush()


def sweep_abandoned(session: Session, *, timeout_for=None, now: datetime | None = None) -> int:
    """Closes runs left `running` by a restart (D3): those older than their agent's spawn timeout plus 30 s are marked
    `abandoned` and their grants revoked. Returns how many. Does not commit."""
    if timeout_for is None:
        from app.core.playground_spawn import spawn_timeout as timeout_for
    now = _aware(now or utcnow())
    closed = 0
    for run in session.scalars(select(ExternalTestRun).where(ExternalTestRun.status == "running")).all():
        agent = session.get(Agent, run.agent_id)
        limit = (timeout_for(agent) if agent is not None else 0) + 30
        if _aware(run.started_at) + timedelta(seconds=limit) <= now:
            run.status, run.ended_at = "abandoned", now
            test_grants.revoke_run(session, run.id)
            closed += 1
    session.flush()
    return closed


# ------------------------------------------------------------------ reading
def turns_of(session: Session, run_ids: list[str]) -> dict[str, list[AgentTurn]]:
    """Each run's turns, through its grants, oldest first."""
    if not run_ids:
        return {}
    rows = session.execute(
        select(ControlTestGrant.test_run_id, AgentTurn)
        .join(AgentTurn, AgentTurn.test_grant_id == ControlTestGrant.id)
        .where(ControlTestGrant.test_run_id.in_(run_ids))
        .order_by(AgentTurn.id)
    ).all()
    out: dict[str, list[AgentTurn]] = defaultdict(list)
    for run_id, turn in rows:
        out[run_id].append(turn)
    return out


def _keys(turns: list[AgentTurn]) -> list[tuple[int, str]]:
    return [(t.agent_id, t.external_id) for t in turns]


def _usage(session: Session, keys: list[tuple[int, str]]) -> dict[tuple[int, str], dict]:
    if not keys:
        return {}
    ext = {k[1] for k in keys}
    rows = session.execute(
        select(ControlTurnUsage.agent_id, ControlTurnUsage.turn_external_id, func.sum(ControlTurnUsage.llm_calls),
               func.sum(ControlTurnUsage.tool_calls), func.sum(ControlTurnUsage.tokens))
        .where(ControlTurnUsage.turn_external_id.in_(ext))
        .group_by(ControlTurnUsage.agent_id, ControlTurnUsage.turn_external_id)
    ).all()
    wanted = set(keys)
    return {(a, t): {"llm_calls": int(llm or 0), "tool_calls": int(tools or 0), "tokens": int(tok or 0)}
            for a, t, llm, tools, tok in rows if (a, t) in wanted}


def _decision_counts(session: Session, keys: list[tuple[int, str]]) -> dict[tuple[int, str], dict[str, int]]:
    if not keys:
        return {}
    ext = {k[1] for k in keys}
    rows = session.execute(
        select(ControlDecision.agent_id, ControlDecision.turn_external_id, ControlDecision.decision, func.count())
        .where(ControlDecision.turn_external_id.in_(ext), ControlDecision.runtime != "evaluation")
        .group_by(ControlDecision.agent_id, ControlDecision.turn_external_id, ControlDecision.decision)
    ).all()
    wanted = set(keys)
    out: dict[tuple[int, str], dict[str, int]] = defaultdict(dict)
    for a, t, decision, n in rows:
        if (a, t) in wanted:
            out[(a, t)][decision] = int(n)
    return out


def _decisions(session: Session, keys: list[tuple[int, str]]) -> dict[tuple[int, str], list[dict]]:
    """Each turn's control-plane decisions, oldest first - the agent's own calls, never the evaluator's."""
    from app.api.control import decision_out

    out: dict[tuple[int, str], list[dict]] = defaultdict(list)
    if not keys:
        return out
    rows = session.scalars(
        select(ControlDecision).where(ControlDecision.turn_external_id.in_({k[1] for k in keys}),
                                      ControlDecision.runtime != "evaluation").order_by(ControlDecision.id)
    ).all()
    wanted = set(keys)
    for row in rows:
        if (row.agent_id, row.turn_external_id) in wanted:
            out[(row.agent_id, row.turn_external_id)].append(decision_out(row))
    return out


def turn_control(session: Session, turn: AgentTurn) -> dict:
    """How the control plane governed one external turn, for its turn page (the external counterpart of a hosted
    turn's run): the revision and traffic, the Test console run it belongs to, its usage and its decisions."""
    key = (turn.agent_id, turn.external_id)
    cost = session.scalar(select(func.sum(ControlTurnUsage.cost)).where(
        ControlTurnUsage.agent_id == turn.agent_id, ControlTurnUsage.turn_external_id == turn.external_id))
    run_id = (session.scalar(select(ControlTestGrant.test_run_id).where(ControlTestGrant.id == turn.test_grant_id))
              if turn.test_grant_id is not None else None)
    decisions = _decisions(session, [key]).get(key, [])
    counts: dict[str, int] = defaultdict(int)
    for d in decisions:
        counts[d["decision"]] += 1
    return {
        "turn_id": turn.id, "traffic": turn.traffic or "live", "governance_revision": turn.governance_revision,
        "test_run_id": run_id,
        "usage": {**_usage(session, [key]).get(key, {"llm_calls": 0, "tool_calls": 0, "tokens": 0}),
                  "cost": float(cost) if cost is not None else None},
        "decision_counts": dict(counts), "decisions": decisions,
    }


def _run_out(run: ExternalTestRun) -> dict:
    return {
        "id": run.id, "agent_id": run.agent_id, "actor": run.actor, "requested_revision": run.requested_revision,
        "traffic": run.traffic or "test",
        "governance_revision": run.governance_revision, "input": run.input, "system_prompt": run.system_prompt,
        "skills": list(run.skills or []), "status": run.status, "returncode": run.returncode,
        "started_at": _iso(run.started_at), "ended_at": _iso(run.ended_at),
    }


def routed_from(session: Session, run: ExternalTestRun, viewer: int | None) -> dict | None:
    """For a run another agent started that routed to `viewer`: that agent and its run, else None."""
    if viewer is None or viewer == run.agent_id:
        return None
    return {"agent_id": run.agent_id, "agent_name": session.scalar(select(Agent.name).where(Agent.id == run.agent_id)),
            "id": run.id, "status": run.status}


def summaries(session: Session, runs: list[ExternalTestRun], viewer: int | None = None) -> list[dict]:
    """List entries: the run plus a summary over its turns - turn count, model and tool calls, tokens, and decision
    counts by outcome (D4). Seen from `viewer`, an agent another agent's run routed to, the row is that agent's part
    of the run: its turns and what it routed on, as a hosted child run's row is."""
    by_run = turns_of(session, [r.id for r in runs])
    keys = [k for ts in by_run.values() for k in _keys(ts)]
    usage, decisions = _usage(session, keys), _decision_counts(session, keys)
    from app.core.run_view import external_handoffs

    names = dict(session.execute(select(Agent.id, Agent.name).where(
        Agent.id.in_({t.agent_id for ts in by_run.values() for t in ts} or {0}))).all())
    out = []
    for run in runs:
        totals = {"llm_calls": 0, "tool_calls": 0, "tokens": 0}
        counts: dict[str, int] = defaultdict(int)
        me = run.agent_id if viewer is None else viewer
        turns = by_run.get(run.id, [])
        if me != run.agent_id:  # routed here: only the part below the agent that started it
            turns = [t for t in turns if t.agent_id != run.agent_id]
        for key in _keys(turns):
            for k, v in usage.get(key, {}).items():
                totals[k] += v
            for d, n in decisions.get(key, {}).items():
                counts[d] += n
        out.append({**_run_out(run), "has_stderr": bool(run.stderr), "turns": len(turns),
                    "usage": totals, "decisions": dict(counts),
                    # as a hosted run's row: the agent's own turns, where it routed, and hand-offs to a person
                    "turn_ids": [t.id for t in turns if t.agent_id == me],
                    "routed_to": list(dict.fromkeys(names.get(t.agent_id) or f"agent {t.agent_id}"
                                                    for t in turns if t.agent_id != me)),
                    "routed_from": routed_from(session, run, me),
                    "handoffs_to_person": external_handoffs(session, [
                        {"agent_id": t.agent_id, "external_id": t.external_id} for t in turns])})
    return out


def detail(session: Session, run: ExternalTestRun, viewer: int | None = None) -> dict:
    """One run with each of its turns: the agent, `own` or `handoff`, status, answer, output findings, decisions (with
    revision and grant result), usage and trace id.

    Seen from `viewer`, an agent another agent's run routed to, it is that agent's part of the run, as a hosted child
    run is: its own turns and those it routed on, never the turns of the agent that started the run (nor that agent's
    routing, process stderr or Test console overrides); its input is what it was asked."""
    me = run.agent_id if viewer is None else viewer
    turns = turns_of(session, [run.id]).get(run.id, [])
    if me != run.agent_id:
        turns = [t for t in turns if t.agent_id != run.agent_id]
    keys = _keys(turns)
    usage = _usage(session, keys)
    names = dict(session.execute(select(Agent.id, Agent.name).where(Agent.id.in_({t.agent_id for t in turns}
                                                                                  or {run.agent_id}))).all())
    decisions = _decisions(session, keys)
    from app.core.run_view import external_handoffs, route_record

    own = [t for t in turns if t.agent_id == me]
    routing = next((r for r in (route_record(decisions.get((t.agent_id, t.external_id), [])) for t in own) if r),
                   None)
    entries = [{
            "turn_id": t.id, "external_id": t.external_id, "agent_id": t.agent_id,
            "agent_name": names.get(t.agent_id), "role": "own" if t.agent_id == me else "handoff",
            "status": t.status, "input": t.input, "output": t.output, "error": t.error,
            "traffic": t.traffic, "governance_revision": t.governance_revision,
            "governance_detail": t.governance_detail, "trace_id": t.trace_id,
            "usage": usage.get((t.agent_id, t.external_id), {"llm_calls": 0, "tool_calls": 0, "tokens": 0}),
            "decisions": decisions.get((t.agent_id, t.external_id), []),
        } for t in turns]
    out = {
        **_run_out(run), "stderr": run.stderr, "turns": entries,
        # as a hosted run's detail: how the router routed it (its `route` decision) and hand-offs to a person
        "routing_signal": routing,
        "handoffs_to_person": external_handoffs(session, entries),
    }
    if me != run.agent_id:  # the router's own process and overrides are not this agent's
        out.update(stderr=None, system_prompt=None, skills=[], input=own[0].input if own else out["input"])
    return out


def own_turn_ids(session: Session, run_id: str, agent_id: int) -> list[int]:
    return [t.id for t in turns_of(session, [run_id]).get(run_id, []) if t.agent_id == agent_id]
