"""What a turn's page says about how it was judged, besides the answer's live evaluation.

    routing_check          a router turn's routing decision as the improvement loop checked it: the labeller's
                           answer per dimension next to the classifier's, or why the turn is not checked (yet)
    evaluator_exclusions   for an answer no evaluator could judge, which model - and which agent's step - wrote part
                           of it for each evaluator, instead of a bare "every one produced (part of) this turn"
"""

from __future__ import annotations

from datetime import UTC

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.eligibility import same_model
from app.models import (
    Agent,
    AgentTurn,
    HarnessImprovementConfig,
    HarnessLabelItem,
    HarnessRun,
    HarnessRunLabel,
)

DIMENSIONS = ("intent", "domain", "band")
_MAX_DEPTH = 5  # hand-off chains are bounded by the runtime's depth limit; this only stops a malformed loop


def _naive(at):
    """SQLite hands back naive UTC datetimes and a fresh one may be aware: compared as naive UTC."""
    return at.astimezone(UTC).replace(tzinfo=None) if at.tzinfo is not None else at


def root_run(session: Session, turn: AgentTurn) -> HarnessRun | None:
    """The hosted run that produced `turn` (not a hand-off target's run)."""
    return session.scalar(select(HarnessRun).where(HarnessRun.agent_id == turn.agent_id,
                                                   HarnessRun.turn_external_id == turn.external_id,
                                                   HarnessRun.parent_run_id.is_(None)))


def _runs(session: Session, root: HarnessRun) -> list[HarnessRun]:
    """`root` and every hand-off run under it."""
    out, frontier = [root], [root.id]
    for _ in range(_MAX_DEPTH):
        children = list(session.scalars(select(HarnessRun).where(HarnessRun.parent_run_id.in_(frontier))))
        if not children:
            break
        out += children
        frontier = [c.id for c in children]
    return out


def _model_steps(session: Session, turn: AgentTurn) -> list[dict]:
    """[{model, agent, step}] for every model call that went into the turn's answer, hand-off targets' included."""
    root = root_run(session, turn)
    if root is None:
        return []
    names = dict(session.execute(select(Agent.id, Agent.name)).all())
    steps = []
    for run in _runs(session, root):
        for span in run.spans or []:
            if span.get("type") == "llm" and span.get("model"):
                steps.append({"model": span["model"], "agent": names.get(run.agent_id), "step": span.get("kind")})
    return steps


def evaluator_exclusions(session: Session, turn: AgentTurn, evaluators: list[str]) -> list[dict]:
    """For each evaluator that wrote part of the turn: the turn model it is, and the agents' steps that used it."""
    from app.repo import ollama_provider_names

    local = ollama_provider_names(session)
    steps = _model_steps(session, turn)
    out = []
    for e in evaluators:
        model = next((m for m in turn.models or [] if same_model(e, m, local_providers=local)), None)
        if model is None:
            continue
        where = [{"agent": s["agent"], "step": s["step"]} for s in steps
                 if same_model(e, s["model"], local_providers=local)]
        out.append({"evaluator": e, "model": model, "steps": where})
    return out


def routing_check(session: Session, turn: AgentTurn) -> dict | None:
    """A routed turn's routing decision, checked by the loop's labeller; None for a turn that was not routed."""
    from app.harness.improvement.compare import skip_reason

    run = root_run(session, turn)
    if run is None or not run.routing_signal:
        return None
    label = session.get(HarnessRunLabel, run.id)
    if label is not None:
        items = {i.dimension: i for i in session.scalars(select(HarnessLabelItem)
                                                         .where(HarnessLabelItem.run_id == run.id))}
        own = (run.routing_signal or {}).get("classifier_signal") or {}
        dims = []
        for dim in DIMENSIONS:
            item, theirs, mine = items.get(dim), (label.label or {}).get(dim), own.get(dim)
            if item is None and theirs is None and mine is None:
                continue
            dims.append({
                "dimension": dim,
                "classifier_value": item.classifier_value if item else (mine or {}).get("value"),
                "classifier_confidence": item.classifier_confidence if item else (mine or {}).get("confidence"),
                "classifier_confident": item.classifier_confident if item else bool((mine or {}).get("confident")),
                "labeller_value": item.labeller_value if item else (theirs or {}).get("value"),
                "labeller_confidence": item.labeller_confidence if item else (theirs or {}).get("confidence"),
                "outcome": item.outcome if item else None,  # None: one side has no value, so it is not compared
                "status": item.status if item else None,
                "final_value": item.final_value if item else None,
            })
        return {"state": "failed" if label.error else "checked", "labeller": label.model, "error": label.error,
                "off_catalog": label.off_catalog or [], "latency_ms": label.latency_ms,
                "checked_at": label.created_at.isoformat() if label.created_at else None, "dimensions": dims}
    cfg = session.get(HarnessImprovementConfig, run.agent_id)
    if cfg is None or not cfg.enabled:
        return {"state": "off"}
    if run.traffic != "live":
        return {"state": "skipped", "reason": "not_live"}
    reason, _ = skip_reason(session, run, cfg.max_classification)
    if reason is not None:
        return {"state": "skipped", "reason": reason}
    if cfg.watermark_at is not None and run.started_at is not None and (
            (_naive(run.started_at), run.id) <= (_naive(cfg.watermark_at), cfg.watermark_run_id or "")):
        # passed by the loop without a label: before it was enabled, or skipped by a rule that needs its labeller
        return {"state": "skipped", "reason": "not_labelled"}
    return {"state": "pending", "labeller": cfg.labeller}


def routing_summaries(session: Session, agent_id: int, external_ids: list[str]) -> dict[str, dict]:
    """For a page of turns, in three queries: external id -> {"checked": the labeller answered validly, "disagreed":
    dimensions waiting for review} for each turn the router routed. Turns not routed are absent."""
    if not external_ids:
        return {}
    runs = dict(session.execute(select(HarnessRun.id, HarnessRun.turn_external_id).where(
        HarnessRun.agent_id == agent_id, HarnessRun.turn_external_id.in_(external_ids),
        HarnessRun.parent_run_id.is_(None), HarnessRun.routing_signal.is_not(None))).all())
    if not runs:
        return {}
    labels = dict(session.execute(select(HarnessRunLabel.run_id, HarnessRunLabel.error)
                                  .where(HarnessRunLabel.run_id.in_(list(runs)))).all())
    open_items: dict[str, int] = {}
    for run_id in session.scalars(select(HarnessLabelItem.run_id).where(
            HarnessLabelItem.run_id.in_(list(runs)), HarnessLabelItem.outcome == "disagreed",
            HarnessLabelItem.status == "open")):
        open_items[run_id] = open_items.get(run_id, 0) + 1
    return {ext: {"checked": run_id in labels and labels[run_id] is None, "disagreed": open_items.get(run_id, 0)}
            for run_id, ext in runs.items()}
