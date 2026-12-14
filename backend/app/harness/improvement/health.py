"""The classifier health report (spec `classifier-improvement-loop`, "A scheduled health report says where the
classifier is weak").

Over the router's runs in the window it reports how much the classifier decided on its own, how it agrees with the
labeller (split by whether the classifier was confident), how accurate it is against reviewed labels by confidence
band, and the review queue. Findings name taxonomy cells - the classifier's own (intent, label, level) ids - so the
llms build can generate targeted training data for them (`--extra-batches`).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.harness.catalog.model import TaskCatalog
from app.harness.improvement.compare import DIMENSIONS
from app.harness.improvement.review import Translator
from app.models import (
    HarnessClassifierReport,
    HarnessImprovementConfig,
    HarnessLabelItem,
    HarnessRun,
    HarnessRunLabel,
    utcnow,
)

HEAD = {"intent": "intent", "domain": "label", "band": "difficulty"}
BANDS = [(0.0, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.0001)]
# minimum sample sizes before a finding is raised
MIN_AGREEMENT_N, MIN_RECALL_N, MIN_BAND_N, MIN_UNCOVERED = 20, 10, 10, 5
AGREEMENT_BAR, RECALL_DROP, CALIBRATION_GAP = 0.8, 0.05, 0.1


def _rate(hit: int, n: int) -> float | None:
    return round(hit / n, 4) if n else None


def _naive(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=None) if dt is not None else None


def compute(session: Session, cfg: HarnessImprovementConfig, cat: TaskCatalog, *, start: datetime | None,
            end: datetime, previous: dict | None = None) -> tuple[dict, list[dict]]:
    translate = Translator(cat)
    runs = [r for r in session.scalars(select(HarnessRun).where(
        HarnessRun.agent_id == cfg.agent_id, HarnessRun.traffic == "live", HarnessRun.routing_signal.is_not(None)))
        if (start is None or _naive(r.started_at) >= _naive(start)) and _naive(r.started_at) <= _naive(end)]
    run_ids = {r.id for r in runs}
    items = [i for i in session.scalars(select(HarnessLabelItem).where(HarnessLabelItem.agent_id == cfg.agent_id))
             if i.run_id in run_ids]
    labels = {lb.run_id: lb for lb in session.scalars(select(HarnessRunLabel).where(
        HarnessRunLabel.agent_id == cfg.agent_id)) if lb.run_id in run_ids}

    # -- how much the classifier decided on its own, per head
    decided: dict[str, Counter] = {d: Counter() for d in DIMENSIONS}
    for r in runs:
        own = (r.routing_signal or {}).get("classifier_signal")
        if own is None:
            continue
        for dim in DIMENSIONS:
            if dim in own:
                decided[dim]["n"] += 1
                decided[dim]["confident"] += bool(own[dim].get("confident"))
    decided_share = {HEAD[d]: {"turns": c["n"], "decided": c["confident"], "share": _rate(c["confident"], c["n"])}
                     for d, c in decided.items()}

    # -- agreement with the labeller, split by confidence, with confusion tables
    agreement = {}
    for dim in DIMENSIONS:
        rows = [i for i in items if i.dimension == dim]
        split = {}
        for name, confident in (("confident", True), ("deferred", False)):
            sub = [i for i in rows if i.classifier_confident is confident]
            agreed = sum(i.outcome != "disagreed" for i in sub)
            split[name] = {"compared": len(sub), "agreed": agreed, "agreement": _rate(agreed, len(sub))}
        confusion: dict[str, Counter] = defaultdict(Counter)
        for i in rows:
            confusion[i.classifier_value][i.labeller_value] += 1
        agreement[dim] = {**split, "confusion": {k: dict(v) for k, v in sorted(confusion.items())}}

    # -- accuracy against reviewed labels: by confidence band, and per value (recall)
    reviewed = [i for i in items if i.status == "resolved" and i.final_value]
    by_band = []
    for lo, hi in BANDS:
        sub = [i for i in reviewed if lo <= (i.classifier_confidence or 0) < hi]
        hit = sum(i.classifier_value == i.final_value for i in sub)
        by_band.append({"from": lo, "to": min(hi, 1.0), "reviewed": len(sub), "accuracy": _rate(hit, len(sub))})
    recall: dict[str, dict] = {}
    for dim in DIMENSIONS:
        per: dict[str, Counter] = defaultdict(Counter)
        for i in (i for i in reviewed if i.dimension == dim):
            per[i.final_value]["n"] += 1
            per[i.final_value]["hit"] += i.classifier_value == i.final_value
        recall[dim] = {v: {"reviewed": c["n"], "recall": _rate(c["hit"], c["n"])} for v, c in sorted(per.items())}

    # -- the review queue
    all_items = list(session.scalars(select(HarnessLabelItem).where(HarnessLabelItem.agent_id == cfg.agent_id)))
    queue = {"open": sum(i.status == "open" for i in all_items),
             "resolved_in_window": len(reviewed), "discarded_in_window": sum(i.status == "discarded" for i in items),
             "classifier_right": sum(i.classifier_value == i.final_value for i in reviewed),
             "labeller_right": sum(i.labeller_value == i.final_value for i in reviewed)}

    # -- findings
    findings: list[dict] = []
    labeller_cell: dict[str, dict] = {}
    for run_id, lb in labels.items():
        view = lb.label or {}
        labeller_cell[run_id] = {"intent": (view.get("intent") or {}).get("value"),
                                 "domain": (view.get("domain") or {}).get("value")}

    def cell(intent: str | None, domain: str | None, band: str | None = None) -> dict:
        return {"intent": translate("intent", intent) if intent else None,
                "label": translate("domain", domain) if domain else None,
                "level": translate("band", band) if band else None}

    for dim in DIMENSIONS:
        groups: dict[tuple, list[HarnessLabelItem]] = defaultdict(list)
        for i in items:
            if i.dimension == dim:
                c = labeller_cell.get(i.run_id, {})
                groups[(c.get("intent"), c.get("domain"), i.labeller_value if dim == "band" else None)].append(i)
        for (intent, domain, band), group in sorted(groups.items(), key=lambda kv: str(kv[0])):
            agreed = sum(i.outcome != "disagreed" for i in group)
            if len(group) >= MIN_AGREEMENT_N and agreed / len(group) < AGREEMENT_BAR:
                findings.append({"type": "low_agreement", "dimension": dim, "cells": [cell(intent, domain, band)],
                                 "agreed": agreed, "compared": len(group),
                                 "message": f"{dim}: {agreed} of {len(group)} turns the labeller placed in "
                                            f"{intent}/{domain} agree"})
    for dim, values in recall.items():
        before = ((previous or {}).get("recall") or {}).get(dim) or {}
        for value, now in values.items():
            old = before.get(value)
            if (old and old.get("recall") is not None and now["recall"] is not None
                    and now["reviewed"] >= MIN_RECALL_N and old.get("reviewed", 0) >= MIN_RECALL_N
                    and old["recall"] - now["recall"] > RECALL_DROP):
                findings.append({"type": "recall_drop", "dimension": dim,
                                 "cells": [cell(value if dim == "intent" else None, value if dim == "domain" else None,
                                                value if dim == "band" else None)],
                                 "before": old["recall"], "now": now["recall"],
                                 "message": f"{dim} {value}: recall against reviewed labels fell from "
                                            f"{old['recall']} to {now['recall']}"})
    for band in by_band:
        if band["reviewed"] >= MIN_BAND_N and band["accuracy"] is not None and band["accuracy"] < band["from"] - CALIBRATION_GAP:
            findings.append({"type": "calibration_gap", "cells": [], "band": [band["from"], band["to"]],
                             "accuracy": band["accuracy"],
                             "message": f"confidence {band['from']}-{band['to']}: only {band['accuracy']} accurate"})
    uncovered = Counter()
    for lb in labels.values():
        for d in lb.off_catalog or []:
            uncovered[(d.get("dimension"), str(d.get("value")))] += 1
    total_uncovered = sum(uncovered.values())
    if total_uncovered >= MIN_UNCOVERED:
        findings.append({"type": "uncovered", "cells": [], "count": total_uncovered,
                         "values": [{"dimension": k[0], "value": k[1], "count": n} for k, n in uncovered.most_common(10)],
                         "message": f"{total_uncovered} labeller answers fit no catalog value - a possible new intent "
                                    "or domain for a person to consider"})

    weak = sorted({c["label"] for f in findings for c in f.get("cells", []) if c.get("label")})
    body = {"runs": len(runs), "decided_share": decided_share, "agreement": agreement, "accuracy_by_confidence": by_band,
            "recall": recall, "queue": queue,
            "suggested_build": (" ".join(f"--extra-batches {label}=2" for label in weak) if weak else None)}
    return body, findings


def produce(session: Session, cfg: HarnessImprovementConfig, cat: TaskCatalog, *, trigger: str, actor: str,
            now: datetime | None = None) -> HarnessClassifierReport:
    now = now or utcnow()
    # a scheduled report picks up where the last one ended, so consecutive reports cover all time once; an on-demand
    # report covers the last schedule's length up to now - since the last scheduled report it would be nearly empty
    # right after one, which is when it is most often asked for. Neither moves the other's window.
    if trigger == "schedule" and cfg.last_report_at is not None:
        start = cfg.last_report_at
    else:
        start = now - timedelta(days=cfg.schedule_days)
    previous = session.scalar(select(HarnessClassifierReport).where(HarnessClassifierReport.agent_id == cfg.agent_id)
                              .order_by(HarnessClassifierReport.id.desc()))
    body, findings = compute(session, cfg, cat, start=start, end=now, previous=previous.body if previous else None)
    row = HarnessClassifierReport(agent_id=cfg.agent_id, window_start=start, window_end=now, trigger=trigger,
                                  body=body, findings=findings, created_by=actor)
    session.add(row)
    if trigger == "schedule":
        cfg.last_report_at = now
    session.flush()
    return row


def due(cfg: HarnessImprovementConfig, now: datetime) -> bool:
    if cfg.last_report_at is None:
        return True
    return _naive(now) - _naive(cfg.last_report_at) >= timedelta(days=cfg.schedule_days)


def out(row: HarnessClassifierReport) -> dict:
    return {"id": row.id, "trigger": row.trigger, "window_start": row.window_start.isoformat() if row.window_start else None,
            "window_end": row.window_end.isoformat(), "body": row.body, "findings": row.findings,
            "created_by": row.created_by, "created_at": row.created_at.isoformat()}
