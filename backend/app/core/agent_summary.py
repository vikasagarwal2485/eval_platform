"""Aggregate metrics for the Agents monitoring views (design D10, spec `agent-monitoring`).

Computed in Python over a bounded window, not a pre-aggregation table - single-machine scale (design Goals),
mirroring how cross-model judging's per-judge statistics are computed from stored rows rather than maintained
incrementally.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from statistics import mean

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Agent, AgentTurn, TurnEvaluation, TurnJudgement, utcnow

WINDOWS = {"1h": timedelta(hours=1), "24h": timedelta(hours=24), "7d": timedelta(days=7)}
DEFAULT_ATTENTION_THRESHOLD = 0.5


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)


def window_since(window: str) -> datetime | None:
    delta = WINDOWS.get(window)
    return utcnow() - delta if delta else None


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = max(0, min(len(s) - 1, round(p * (len(s) - 1))))
    return s[k]


def _bucket_key(dt: datetime, window: str) -> str:
    return dt.strftime("%Y-%m-%d") if window == "7d" else dt.strftime("%Y-%m-%dT%H:00")


def _latest_by_turn(evals: list[TurnEvaluation]) -> dict[int, TurnEvaluation]:
    """`evals` ordered by attempt_no ascending: the last one seen per turn is the current attempt."""
    out: dict[int, TurnEvaluation] = {}
    for e in evals:
        out[e.turn_id] = e
    return out


def tier_turn_ids(session: Session, agent_id: int, tier: str) -> set[str]:
    """add-tiered-model-routing (task 8.4): the external ids of a hosted agent's live turns in which any tiered slot
    was called on `tier` (from the run ledger's tier choices)."""
    from app.models import HarnessRun

    rows = session.execute(
        select(HarnessRun.turn_external_id, HarnessRun.tier_choices)
        .where(HarnessRun.agent_id == agent_id, HarnessRun.traffic == "live", HarnessRun.tier_choices.is_not(None))
    ).all()
    return {ext for ext, choices in rows if any(c.get("used") == tier for c in choices or [])}


def build_agent_summary(session: Session, agent: Agent, *, window: str = "24h", tier: str | None = None) -> dict:
    since = window_since(window)
    # add-human-handoff-ledger (D10): a person's reply is not an agent turn - left out of every answer roll-up
    q = select(AgentTurn).where(AgentTurn.agent_id == agent.id, AgentTurn.traffic == "live",
                                AgentTurn.author == "agent")
    if since is not None:
        q = q.where(AgentTurn.ended_at >= since)
    turns = list(session.scalars(q))
    if tier is not None:
        keep = tier_turn_ids(session, agent.id, tier)
        turns = [t for t in turns if t.external_id in keep]

    by_status: dict[str, int] = {}
    latencies: list[float] = []
    prompt_tokens = completion_tokens = 0
    for t in turns:
        by_status[t.status] = by_status.get(t.status, 0) + 1
        if t.latency_ms is not None:
            latencies.append(t.latency_ms)
        prompt_tokens += t.prompt_tokens or 0
        completion_tokens += t.completion_tokens or 0

    ok_ids = [t.id for t in turns if t.status == "ok"]
    evals: list[TurnEvaluation] = []
    if ok_ids:
        evals = list(
            session.scalars(
                select(TurnEvaluation).where(TurnEvaluation.turn_id.in_(ok_ids), TurnEvaluation.target == "answer").order_by(TurnEvaluation.attempt_no)
            )
        )
    latest = _latest_by_turn(evals)

    threshold = float((agent.eval_config or {}).get("attention_threshold", DEFAULT_ATTENTION_THRESHOLD))
    scored = [e for e in latest.values() if e.status == "done" and e.value is not None]
    below = [e for e in scored if e.value < threshold]
    skipped_by_reason: dict[str, int] = {}
    pending = 0
    for e in latest.values():
        if e.status == "skipped":
            reason = e.skip_reason or "unknown"
            skipped_by_reason[reason] = skipped_by_reason.get(reason, 0) + 1
        elif e.status in ("pending", "running"):
            pending += 1

    judge_stats: dict[str, dict] = {}
    if latest:
        judgements = session.scalars(
            select(TurnJudgement).where(TurnJudgement.evaluation_id.in_([e.id for e in latest.values()]))
        )
        for j in judgements:
            s = judge_stats.setdefault(j.judge_model, {"values": [], "errors": 0})
            if j.outcome == "judged" and j.value is not None:
                s["values"].append(j.value)
            else:
                s["errors"] += 1
    evaluators = [
        {
            "model": model,
            "mean_score": mean(s["values"]) if s["values"] else None,
            "judged": len(s["values"]),
            "errors": s["errors"],
        }
        for model, s in sorted(judge_stats.items())
    ]

    counts: dict[str, int] = {}
    quality_by_bucket: dict[str, list[float]] = {}
    for t in turns:
        ended = _aware(t.ended_at)
        if ended is None:
            continue
        key = _bucket_key(ended, window)
        counts[key] = counts.get(key, 0) + 1
        e = latest.get(t.id)
        if e and e.status == "done" and e.value is not None:
            quality_by_bucket.setdefault(key, []).append(e.value)
    series = [
        {"bucket": k, "count": counts[k], "quality_mean": mean(v) if (v := quality_by_bucket.get(k)) else None}
        for k in sorted(counts)
    ]

    total = len(turns)
    return {
        "window": window,
        "turns": {"total": total, **by_status},
        "quality": {
            "mean": mean([e.value for e in scored]) if scored else None,
            "evaluated": len(scored),
            "below_threshold": len(below),
            "threshold": threshold,
        },
        "latency_ms": {"p50": _percentile(latencies, 0.5), "p95": _percentile(latencies, 0.95)},
        "error_rate": (by_status.get("error", 0) / total) if total else None,
        "tokens": {"prompt": prompt_tokens, "completion": completion_tokens},
        "evaluators": evaluators,
        "backlog": {"pending": pending, "skipped": skipped_by_reason},
        "series": series,
        "handoffs": handoff_summary(session, agent, turns),
    }


NO_OUTCOME_AFTER = timedelta(days=7)


def handoff_summary(session: Session, agent: Agent, turns: list[AgentTurn]) -> dict:
    """add-human-handoff-ledger: the window's hand-offs to a person - the rate (escalated turns over all turns),
    the median time to pick-up, the shares resolved and with `info_requested`, the share a person replied to and the
    median time to the first reply, and the mean `handoff_v1` score.
    `no_outcome_after_7d` is not windowed (no hand-off in a 24-hour window is 7 days old): every delivered live
    hand-off of the agent older than 7 days with no outcome event. Never folded into the answer quality."""
    from app.models import HumanHandoff, HumanHandoffEvent

    by_ext = {t.external_id: t for t in turns}
    rows = list(session.scalars(select(HumanHandoff).where(
        HumanHandoff.agent_id == agent.id, HumanHandoff.traffic == "live",
        HumanHandoff.turn_external_id.in_(list(by_ext))))) if by_ext else []
    total = len(rows)
    escalated_turns = {h.turn_external_id for h in rows}
    sent = [h for h in rows if h.decision != "deny"]
    pickups: list[float] = []
    replies: list[float] = []
    resolved = info = 0
    for h in sent:
        types = {e.type for e in h.events}
        first = min((_aware(e.ts) for e in h.events if e.type == "picked_up"), default=None)
        if first is not None:
            pickups.append((first - _aware(h.created_at)).total_seconds() / 60)
        first_reply = min((_aware(e.ts) for e in h.events if e.type == "replied"), default=None)
        if first_reply is not None:
            replies.append((first_reply - _aware(h.created_at)).total_seconds() / 60)
        resolved += bool(types & {"resolved", "closed"})
        info += "info_requested" in types
    no_outcome = session.scalar(select(func.count()).select_from(HumanHandoff).where(
        HumanHandoff.agent_id == agent.id, HumanHandoff.traffic == "live", HumanHandoff.decision != "deny",
        HumanHandoff.created_at <= utcnow() - NO_OUTCOME_AFTER,
        ~select(HumanHandoffEvent.id).where(HumanHandoffEvent.handoff_id == HumanHandoff.id).exists())) or 0
    scores: list[float] = []
    if escalated_turns:
        evals = list(session.scalars(select(TurnEvaluation).where(
            TurnEvaluation.turn_id.in_([by_ext[e].id for e in escalated_turns]), TurnEvaluation.target == "handoff")
            .order_by(TurnEvaluation.attempt_no)))
        scores = [e.value for e in _latest_by_turn(evals).values() if e.status == "done" and e.value is not None]
    return {
        "total": total,
        "denied": total - len(sent),
        "rate": len(escalated_turns) / len(turns) if turns else None,
        "picked_up": len(pickups),
        "median_pickup_minutes": _percentile(pickups, 0.5),
        "resolved_share": resolved / len(sent) if sent else None,
        "info_requested_share": info / len(sent) if sent else None,
        "replied_share": len(replies) / len(sent) if sent else None,
        "median_reply_minutes": _percentile(replies, 0.5),
        "no_outcome_after_7d": no_outcome,
        "score_mean": mean(scores) if scores else None,
        "scored": len(scores),
    }


def list_needs_attention(session: Session, agent: Agent, *, window: str = "24h", limit: int = 20) -> list[dict]:
    since = window_since(window)
    threshold = float((agent.eval_config or {}).get("attention_threshold", DEFAULT_ATTENTION_THRESHOLD))
    q = select(AgentTurn).where(AgentTurn.agent_id == agent.id, AgentTurn.status == "ok",
                                AgentTurn.traffic == "live", AgentTurn.author == "agent")
    if since is not None:
        q = q.where(AgentTurn.ended_at >= since)
    turns = {t.id: t for t in session.scalars(q)}
    if not turns:
        return []
    evals = list(
        session.scalars(
            select(TurnEvaluation).where(TurnEvaluation.turn_id.in_(turns.keys()), TurnEvaluation.target == "answer").order_by(TurnEvaluation.attempt_no)
        )
    )
    latest = _latest_by_turn(evals)
    out = [
        {
            "turn_id": e.turn_id,
            "value": e.value,
            "input": turns[e.turn_id].input,
            "output": turns[e.turn_id].output,
            "ended_at": (t.ended_at.isoformat() if (t := turns[e.turn_id]).ended_at else None),
        }
        for e in latest.values()
        if e.status == "done" and e.value is not None and e.value < threshold
    ]
    out.sort(key=lambda r: r["value"])
    return out[:limit]
