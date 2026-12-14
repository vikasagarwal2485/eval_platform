"""Classifier agreement and the labelled-dataset export (spec `agent-harness-catalog-routing`, "Classifier agreement can
be reported and a labelled dataset exported"; design.md D10) - the loop for improving a local classifier: measure it
as a shadow against a stronger classifier, then train new heads from the stronger one's labels."""

from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AgentTurn, HarnessRun, utcnow

WINDOWS = {"1h": timedelta(hours=1), "24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30),
           "90d": timedelta(days=90), "all": None}


class UnknownWindow(ValueError):
    pass


def window_since(window: str):
    if window not in WINDOWS:
        raise UnknownWindow(f"unknown window '{window}' (one of {', '.join(WINDOWS)})")
    delta = WINDOWS[window]
    return utcnow() - delta if delta else None


def _live_routed_runs(session: Session, agent_id: int, window: str) -> list[HarnessRun]:
    q = select(HarnessRun).where(HarnessRun.agent_id == agent_id, HarnessRun.traffic == "live",
                                 HarnessRun.routing_signal.is_not(None))
    since = window_since(window)
    if since is not None:
        q = q.where(HarnessRun.started_at >= since)
    return list(session.scalars(q.order_by(HarnessRun.started_at)))


def _labels(sig: dict | None) -> dict[str, Any]:
    """dimension -> label for one signal (None when absent); difficulty compares by band."""
    if not sig:
        return {}
    out = {
        "intent": (sig.get("intent") or {}).get("value"),
        "domain": (sig.get("domain") or {}).get("value"),
        "band": (sig.get("difficulty") or {}).get("band"),
    }
    for gid, g in (sig.get("guards") or {}).items():
        out[f"guard:{gid}"] = g.get("triggered") if g.get("producer") else None
    return out


def agreement(session: Session, agent_id: int, *, window: str = "7d") -> dict:
    """Per dimension: how many runs compared (both produced it), how many the shadow did not cover, agreement and a
    confusion table (classifier label -> shadow label -> count)."""
    runs = [r for r in _live_routed_runs(session, agent_id, window)
            if ((r.routing_signal or {}).get("shadow") or {}).get("signal") is not None]
    dims: dict[str, dict] = {}
    for run in runs:
        rec = run.routing_signal
        main, shadow = _labels(rec.get("signal")), _labels(rec["shadow"]["signal"])
        methods = _methods(rec.get("signal")), _methods(rec["shadow"]["signal"])
        for dim, value in main.items():
            if value is None:
                continue
            d = dims.setdefault(dim, {"compared": 0, "agreed": 0, "not_covered": 0, "confusion": {},
                                      "methods": Counter(), "shadow_methods": Counter(),
                                      "split": {k: Counter() for k in ("confident", "deferred", "unknown")}})
            if methods[0].get(dim):
                d["methods"][methods[0][dim]] += 1
            if methods[1].get(dim):
                d["shadow_methods"][methods[1][dim]] += 1
            other = shadow.get(dim)
            if other is None:
                d["not_covered"] += 1
                continue
            d["compared"] += 1
            d["agreed"] += other == value
            # add-classifier-improvement-loop: did the classifier settle this dimension itself, or defer it?
            own = (rec.get("classifier_signal") or {}).get(dim) if "classifier_signal" in rec else None
            bucket = "unknown" if own is None else ("confident" if own.get("confident") else "deferred")
            d["split"][bucket]["compared"] += 1
            d["split"][bucket]["agreed"] += other == value
            row = d["confusion"].setdefault(str(value), Counter())
            row[str(other)] += 1
    out = {}
    for dim, d in sorted(dims.items()):
        out[dim] = {
            "compared": d["compared"], "agreed": d["agreed"], "not_covered": d["not_covered"],
            "agreement": round(d["agreed"] / d["compared"], 4) if d["compared"] else None,
            "covered": d["compared"] > 0,
            "confusion": {k: dict(v) for k, v in sorted(d["confusion"].items())},
            # how each side's labels were produced (design.md D15), e.g. {"llm_classification": 200}
            "methods": dict(d["methods"]), "shadow_methods": dict(d["shadow_methods"]),
            # agreement where the classifier was confident vs where it deferred (unknown: runs recorded before the
            # classifier's own answer was kept, or a dimension it gave no value for)
            "by_confidence": {k: {"compared": c["compared"], "agreed": c["agreed"],
                                  "agreement": round(c["agreed"] / c["compared"], 4) if c["compared"] else None}
                              for k, c in d["split"].items()},
        }
    classifiers = {"classifier": None, "shadow": None}
    if runs:
        classifiers = {"classifier": runs[-1].routing_signal.get("classifier"),
                       "shadow": runs[-1].routing_signal["shadow"].get("classifier")}
    return {"window": window, "runs": len(runs), **classifiers, "dimensions": out}


def _methods(sig: dict | None) -> dict[str, str]:
    out = {}
    for dim, key in (("intent", "intent"), ("domain", "domain"), ("band", "difficulty")):
        method = (((sig or {}).get(key) or {}).get("producer") or {}).get("method")
        if method:
            out[dim] = method
    for gid, g in ((sig or {}).get("guards") or {}).items():
        method = (g.get("producer") or {}).get("method")
        if method:
            out[f"guard:{gid}"] = method
    return out


def export_lines(session: Session, agent_id: int, *, window: str = "30d", method: str = "any",
                 model: str | None = None) -> list[dict]:
    """One line per live routed run whose input was not guarded or denied: the recorded (policy-redacted) input text
    and each dimension's label with its producer and confidence. `method` (and optionally `model`) keeps only labels
    produced that way; a line left with no label is dropped."""
    lines = []
    for run in _live_routed_runs(session, agent_id, window):
        rec = run.routing_signal or {}
        if run.status == "denied" or (rec.get("decision") or {}).get("action") == "short_circuit":
            continue
        turn = session.scalar(select(AgentTurn).where(AgentTurn.agent_id == agent_id,
                                                      AgentTurn.external_id == run.turn_external_id))
        if turn is None or not turn.input or turn.input.startswith("[input withheld"):
            continue
        sig = rec.get("signal") or {}
        labels, producers, confidences = {}, {}, {}
        for dim, key in (("intent", "intent"), ("domain", "domain"), ("band", "difficulty")):
            entry = sig.get(key) or {}
            prod = entry.get("producer") or {}
            value = entry.get("band") if dim == "band" else entry.get("value")
            if value is None or (method != "any" and prod.get("method") != method):
                continue
            if model is not None and prod.get("model") != model:
                continue
            labels[dim] = value
            producers[dim] = {k: prod[k] for k in ("method", "model") if prod.get(k)}
            confidences[dim] = entry.get("confidence")
            if dim == "band":
                labels["difficulty"] = entry.get("value")
        if not labels:
            continue
        lines.append({"text": turn.input, **labels, "producers": producers, "confidences": confidences,
                      # add-classifier-improvement-loop: both opinions next to the label that was used
                      "classifier": rec.get("classifier_signal") or {},
                      "shadow": _shadow_view(rec.get("shadow")),
                      "classifier_version": rec.get("classifier_version"),
                      "catalog_version": (rec.get("catalog") or {}).get("version"), "run_id": run.id})
    return lines


def _shadow_view(shadow: dict | None) -> dict:
    """The shadow's value and confidence per dimension (intent, domain, band), or {} when no shadow signal ran."""
    sig = (shadow or {}).get("signal")
    if not sig:
        return {}
    out = {}
    for dim, key in (("intent", "intent"), ("domain", "domain"), ("band", "difficulty")):
        entry = sig.get(key) or {}
        value = entry.get("band") if dim == "band" else entry.get("value")
        if value is not None:
            out[dim] = {"value": value, "confidence": entry.get("confidence")}
    return out


def to_jsonl(lines: list[dict]) -> str:
    return "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines)
