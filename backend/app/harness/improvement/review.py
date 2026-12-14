"""The review queue, fresh gold and the training/gold exports (spec `classifier-improvement-loop`, "Disagreements and
audit samples are reviewed by a person" and "The training and gold data can be exported"; design.md D5-D7).

A training row is an `agreed_unsure` item (status `auto`) or a resolved item with destination `train`. A turn sent to
fresh gold is never training data: all its items are left out of every training export.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.harness import audit
from app.harness.catalog.model import TaskCatalog
from app.models import AgentTurn, HarnessGoldTurn, HarnessLabelItem, HarnessRun, utcnow

ACTIONS = ("accept_classifier", "accept_labeller", "choose", "discard")
COLUMNS = ("text", "intent", "label", "difficulty", "source")


class ReviewRejected(ValueError):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _turn_text(session: Session, run_id: str) -> str | None:
    run = session.get(HarnessRun, run_id)
    if run is None:
        return None
    turn = session.scalar(select(AgentTurn).where(AgentTurn.agent_id == run.agent_id,
                                                  AgentTurn.external_id == run.turn_external_id))
    return turn.input if turn is not None else None


def item_out(session: Session, item: HarnessLabelItem) -> dict:
    return {"id": item.id, "run_id": item.run_id, "dimension": item.dimension, "outcome": item.outcome,
            "queue_reason": item.queue_reason, "status": item.status, "text": _turn_text(session, item.run_id),
            "classifier": {"value": item.classifier_value, "confidence": item.classifier_confidence,
                           "confident": item.classifier_confident},
            "labeller": {"value": item.labeller_value, "confidence": item.labeller_confidence},
            "catalog_version": item.catalog_version, "final_value": item.final_value,
            "destination": item.destination, "resolved_by": item.resolved_by,
            "resolved_at": item.resolved_at.isoformat() if item.resolved_at else None}


def queue(session: Session, agent_id: int, *, status: str = "open") -> list[HarnessLabelItem]:
    """Confident disagreements first (the likeliest misroutes), then unsure ones, then audit samples."""
    items = list(session.scalars(select(HarnessLabelItem).where(HarnessLabelItem.agent_id == agent_id,
                                                                HarnessLabelItem.status == status)))

    def key(i: HarnessLabelItem):
        return (i.queue_reason != "disagreed", not i.classifier_confident, -(i.classifier_confidence or 0), i.id)

    return sorted(items, key=key)


def _catalog_values(cat: TaskCatalog, dimension: str) -> set[str]:
    if dimension == "intent":
        return set(cat.intents)
    if dimension == "domain":
        return cat.all_domains()
    return {b.id for b in cat.bands_sorted()}


def resolve(session: Session, item: HarnessLabelItem, cat: TaskCatalog, *, action: str, destination: str | None,
            value: str | None, actor: str) -> HarnessLabelItem:
    if item.status != "open":
        raise ReviewRejected("not_open", f"item {item.id} is {item.status}, not open", 409)
    if action not in ACTIONS:
        raise ReviewRejected("invalid_action", f"action must be one of {', '.join(ACTIONS)}")
    if action == "discard":
        item.status = "discarded"
    else:
        final = {"accept_classifier": item.classifier_value, "accept_labeller": item.labeller_value}.get(action, value)
        if not final or final not in _catalog_values(cat, item.dimension):
            raise ReviewRejected("unknown_value", f"'{final}' is not a {item.dimension} the catalog declares")
        if destination not in ("train", "gold"):
            raise ReviewRejected("invalid_destination", "destination must be `train` or `gold`")
        gold = session.scalar(select(HarnessGoldTurn).where(HarnessGoldTurn.run_id == item.run_id))
        if destination == "train" and gold is not None:
            raise ReviewRejected("in_gold", "this turn is in fresh gold, so none of it can be training data", 409)
        item.status, item.final_value, item.destination = "resolved", final, destination
        if destination == "gold":
            if gold is None:
                gold = HarnessGoldTurn(agent_id=item.agent_id, run_id=item.run_id, labels={},
                                       catalog_version=item.catalog_version, added_by=actor)
                session.add(gold)
            gold.labels = {**(gold.labels or {}), item.dimension: final}
    item.resolved_by, item.resolved_at = actor, utcnow()
    audit.record(session, actor=actor, action="improvement.review", target_type="agent", target_id=item.agent_id,
                 details={"item_id": item.id, "run_id": item.run_id, "dimension": item.dimension, "action": action,
                          "final_value": item.final_value, "destination": item.destination})
    return item


# ------------------------------------------------------------------ exports (design.md D7)
class Translator:
    """Catalog values back to the classifier's labels through the inverse of the catalog's signal maps. A value with no
    inverse entry, or with several, is not translatable - never guessed."""

    def __init__(self, cat: TaskCatalog):
        self.cat = cat
        self.intent: dict[str, list[str]] = {}
        self.domain: dict[str, list[str]] = {}
        self.level: dict[str, list[str]] = {}
        for m in cat.signals:
            for label, value in (m.intent or {}).items():
                self.intent.setdefault(value, []).append(label)
            for label, value in (m.domain or {}).items():
                self.domain.setdefault(value, []).append(label)
            for label, score in (m.difficulty or {}).items():
                self.level.setdefault(cat.band_of(float(score)), []).append(label)

    def __call__(self, dimension: str, value: str) -> str | None:
        table = {"intent": self.intent, "domain": self.domain, "band": self.level}[dimension]
        labels = table.get(value) or []
        return labels[0] if len(labels) == 1 else None


_COLUMN = {"intent": "intent", "domain": "label", "band": "difficulty"}
_ORIGIN_RANK = {"agreed": 0, "audit": 1, "reviewed": 2}


def _origin(item: HarnessLabelItem) -> str:
    if item.status == "auto":
        return "agreed"
    return "audit" if item.queue_reason == "audit" else "reviewed"


def export(session: Session, agent_id: int, cat: TaskCatalog, *, cutoff: datetime | None = None) -> dict:
    """The training and gold files (llms build columns), their counts by origin and what was left out."""
    cutoff = cutoff or utcnow()
    translate = Translator(cat)
    gold_runs = {g.run_id: g for g in session.scalars(select(HarnessGoldTurn).where(
        HarnessGoldTurn.agent_id == agent_id))}
    excluded: dict[str, int] = {}

    def leave_out(reason: str) -> None:
        excluded[reason] = excluded.get(reason, 0) + 1

    def labels_for(values: dict[str, str]) -> dict[str, str] | None:
        out = {}
        for dim, value in values.items():
            if value not in _catalog_values(cat, dim):
                leave_out("not_in_catalog")
                return None
            label = translate(dim, value)
            if label is None:
                leave_out("untranslatable")
                return None
            out[_COLUMN[dim]] = label
        return out

    rows: dict[str, dict] = {}
    items = session.scalars(select(HarnessLabelItem).where(
        HarnessLabelItem.agent_id == agent_id, HarnessLabelItem.destination == "train",
        HarnessLabelItem.status.in_(("auto", "resolved"))).order_by(HarnessLabelItem.id))
    for item in items:
        when = item.resolved_at or item.created_at
        if when is not None and when.replace(tzinfo=None) > cutoff.replace(tzinfo=None):
            continue
        if item.run_id in gold_runs:
            leave_out("in_gold")
            continue
        row = rows.setdefault(item.run_id, {"values": {}, "origin": "agreed"})
        row["values"][item.dimension] = item.final_value
        if _ORIGIN_RANK[_origin(item)] > _ORIGIN_RANK[row["origin"]]:
            row["origin"] = _origin(item)

    def write(entries: list[tuple[str, dict, str]]) -> tuple[str, dict]:
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        counts: dict[str, int] = {}
        for text, labels, origin in entries:
            w.writerow({"text": text, "intent": labels.get("intent", ""), "label": labels.get("label", ""),
                        "difficulty": labels.get("difficulty", ""), "source": f"platform:{origin}"})
            counts[origin] = counts.get(origin, 0) + 1
        return buf.getvalue(), counts

    train_entries = []
    for run_id, row in rows.items():
        text = _turn_text(session, run_id)
        if not text or text.startswith("[input withheld"):
            leave_out("text_unavailable")
            continue
        labels = labels_for(row["values"])
        if labels is not None:
            train_entries.append((text, labels, row["origin"]))
    gold_entries = []
    for run_id, gold in gold_runs.items():
        text = _turn_text(session, run_id)
        if not text:
            leave_out("text_unavailable")
            continue
        labels = labels_for(gold.labels or {})
        if labels is not None:
            gold_entries.append((text, labels, "gold"))
    # the same text from another run must not be in both files: gold is scarcer, so the training copy goes
    gold_texts = {t for t, _, _ in gold_entries}
    kept = []
    for entry in train_entries:
        if entry[0] in gold_texts:
            leave_out("text_in_gold")
        else:
            kept.append(entry)
    train_entries = kept
    train_csv, train_counts = write(train_entries)
    gold_csv, gold_counts = write(gold_entries)
    return {"cutoff": cutoff.isoformat(), "train": {"csv": train_csv, "rows": len(train_entries), "by_origin": train_counts},
            "gold": {"csv": gold_csv, "rows": len(gold_entries), "by_origin": gold_counts}, "excluded": excluded}
