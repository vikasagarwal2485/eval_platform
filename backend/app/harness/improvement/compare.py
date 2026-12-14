"""Each live routed turn's classifier answer against the labeller's, dimension by dimension (spec
`classifier-improvement-loop`, "Every eligible routed turn is labelled and compared once, dimension by dimension";
design.md D2, D3, D8). The labeller - one of the router's evaluators - is asked here, after the turn, never inside it.

    agreed_confident  same value, the classifier at or above its threshold: nothing, except a deterministic audit sample
    agreed_unsure     same value, the classifier below its threshold: a training row with that value
    disagreed         different values: a review item

The classifier's own value never becomes a label on its own: a training row needs the labeller's agreement or a person.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.control.classification import LEVELS
from app.harness.improvement.label import Label, LabellerUnreachable
from app.models import AgentTurn, HarnessImprovementConfig, HarnessLabelItem, HarnessRun, HarnessRunLabel, utcnow

DIMENSIONS = ("intent", "domain", "band")
# design.md D3: a run still `running` holds the watermark - a later run can finish first, and moving past the running
# one would mean it is never compared. One still running this long after it started (the backend stopped) is skipped.
RUNNING_GRACE = timedelta(hours=1)
# design.md D4: each compared run costs one labeller call, so a tick takes at most this many
MAX_PER_TICK = 50


@dataclass
class Labeller:
    """The loop's labeller for one router this tick: its model, whether the org baseline lets a turn of a given
    classification reach its provider, and the call itself (`text -> Label`)."""

    model: str
    allowed: Callable[[str], bool]
    label: Callable[[str], Awaitable[Label]]


@dataclass
class Collected:
    runs: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    items: dict[str, int] = field(default_factory=dict)
    labelled: int = 0
    stopped: str | None = None  # why the pass stopped early (the labeller could not be reached)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def count(self, outcome: str) -> None:
        self.items[outcome] = self.items.get(outcome, 0) + 1


def audited(run_id: str, dimension: str, rate: float) -> bool:
    """Deterministic: the same (run, dimension) is always in or out of the sample for a given rate (design.md D8)."""
    if rate <= 0:
        return False
    digest = hashlib.sha256(f"{run_id}:{dimension}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64 < rate


def skip_reason(session: Session, run: HarnessRun, limit: str) -> tuple[str | None, str | None]:
    """(why the run is not labelled, its recorded input) - the rules that need no labeller call."""
    rec = run.routing_signal or {}
    if (rec.get("decision") or {}).get("action") == "short_circuit":
        return "guarded", None
    if run.status == "denied":
        return "denied", None
    turn = session.scalar(select(AgentTurn).where(AgentTurn.agent_id == run.agent_id,
                                                  AgentTurn.external_id == run.turn_external_id))
    if turn is None or not turn.input or turn.input.startswith("[input withheld"):
        return "input_withheld", None
    level = run.data_classification
    if level in LEVELS and LEVELS.index(level) > LEVELS.index(limit):
        return "classification_above_limit", None
    if "classifier_signal" not in rec:
        return "no_classifier_signal", None
    return None, turn.input


def write_items(session: Session, run: HarnessRun, cfg: HarnessImprovementConfig, theirs: dict[str, dict],
                out: Collected) -> None:
    """The run's items from the classifier's own view and the labeller's."""
    rec = run.routing_signal
    own = rec.get("classifier_signal") or {}
    version = (rec.get("catalog") or {}).get("version")
    for dim in DIMENSIONS:
        mine, other = own.get(dim), theirs.get(dim)
        if not mine or not other or mine.get("value") is None or other.get("value") is None:
            continue
        item = HarnessLabelItem(
            agent_id=run.agent_id, run_id=run.id, dimension=dim, catalog_version=version,
            classifier_value=str(mine["value"]), classifier_confidence=mine.get("confidence"),
            classifier_confident=bool(mine.get("confident")),
            labeller_value=str(other["value"]), labeller_confidence=other.get("confidence"),
        )
        if item.classifier_value != item.labeller_value:
            item.outcome, item.status, item.queue_reason = "disagreed", "open", "disagreed"
        elif not item.classifier_confident:
            item.outcome, item.status = "agreed_unsure", "auto"
            item.final_value, item.destination = item.labeller_value, "train"
        else:
            item.outcome = "agreed_confident"
            if audited(run.id, dim, cfg.audit_rate):
                item.status, item.queue_reason = "open", "audit"
            else:
                item.status = "none"
        session.add(item)
        out.count(item.outcome if item.queue_reason != "audit" else "audit")


async def compare_run(session: Session, run: HarnessRun, cfg: HarnessImprovementConfig, labeller: Labeller | None,
                      out: Collected) -> None:
    """Labels the run and writes its items, once. Raises `LabellerUnreachable` before writing anything."""
    out.runs += 1
    reason, text = skip_reason(session, run, cfg.max_classification)
    if reason is None and labeller is None:
        reason = "labeller_not_configured"
    if reason is None and not labeller.allowed(run.data_classification or "internal"):
        reason = "labeller_not_allowed"  # never sent the turn (design.md D3 step 2)
    if reason is not None:
        out.skip(reason)
        return
    if session.get(HarnessRunLabel, run.id) is not None or session.scalar(
            select(HarnessLabelItem.id).where(HarnessLabelItem.run_id == run.id).limit(1)) is not None:
        out.skip("already_compared")
        return
    got = await labeller.label(text)  # LabellerUnreachable propagates: the caller stops without moving the watermark
    session.add(HarnessRunLabel(run_id=run.id, agent_id=run.agent_id, model=labeller.model, label=got.view,
                                off_catalog=got.off_catalog, error=got.error, latency_ms=got.latency_ms,
                                prompt_tokens=got.prompt_tokens, completion_tokens=got.completion_tokens))
    out.labelled += 1
    if got.error is not None:
        out.skip("label_failed")
        return
    write_items(session, run, cfg, got.view, out)


def _within(at, grace: timedelta) -> bool:
    if at is None:
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=utcnow().tzinfo)
    return utcnow() - at < grace


async def collect(session: Session, cfg: HarnessImprovementConfig, labeller: Labeller | None, *,
                  limit: int = MAX_PER_TICK) -> Collected:
    """Labels and compares the router's finished live routed runs after the watermark, oldest first, committing each
    run with the watermark so no write lock is held across a labeller call. Stops at a running run, and at a labeller
    that cannot be reached, without moving past it."""
    out = Collected()
    q = select(HarnessRun).where(HarnessRun.agent_id == cfg.agent_id, HarnessRun.traffic == "live",
                                 or_(HarnessRun.routing_signal.is_not(None), HarnessRun.status == "running"))
    if cfg.watermark_at is not None:
        q = q.where(or_(HarnessRun.started_at > cfg.watermark_at,
                        and_(HarnessRun.started_at == cfg.watermark_at, HarnessRun.id > (cfg.watermark_run_id or ""))))
    runs = list(session.scalars(q.order_by(HarnessRun.started_at, HarnessRun.id).limit(limit)))
    session.commit()  # end the read before the first labeller call
    for run in runs:
        if run.status == "running":
            if _within(run.started_at, RUNNING_GRACE):
                break  # compared on a later tick, once it has finished
            out.runs += 1
            out.skip("never_finished")
        else:
            try:
                await compare_run(session, run, cfg, labeller, out)
            except LabellerUnreachable as exc:
                out.runs -= 1
                out.stopped = str(exc)
                session.rollback()
                break
        cfg.watermark_at, cfg.watermark_run_id = run.started_at, run.id
        session.commit()
    return out
