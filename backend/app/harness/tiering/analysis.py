"""Tier analysis (spec `agent-harness-tier-learning`; design.md D8-D10).

From a finished sweep (which compares tiers on identical inputs) and the agent's evaluated live turns, per tiered
slot and per difficulty bucket: the cheapest tier whose sweep score meets the quality floor within the hard per-turn
cost ceiling, or - when none does - the best-scoring tier within the ceiling plus a floor-unmet finding. Choices are
made monotone in difficulty, and turned into the slot's thresholds and default tier. Live observations never change
a recommendation; they supply per-tier cost once there are enough of them and flag live divergence.

Applying an analysis creates a draft revision only (D10). Nothing here changes a running agent.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.harness import audit
from app.harness.budgets import effective_limits
from app.harness.org_policy import current_baseline
from app.harness.spec import TIERS, AgentSpec, TieredSlot
from app.harness.tiering.selection import effective_ceiling
from app.models import (
    Agent,
    AgentSpecRevision,
    AgentTurn,
    HarnessRun,
    HarnessTierAnalysis,
    HarnessTierSweep,
    TurnEvaluation,
)
from app.providers.refs import is_cloud_ref
from app.schemas import declared_model_ref

BUCKETS = 5
MIN_SWEEP_CASES = 3
MIN_LIVE_OBSERVATIONS = 10
MIN_THRESHOLD = 0.01  # thresholds live in (0, 1]; a lowest bucket choosing a higher tier uses this edge


class AnalysisError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def bucket_of(difficulty: float) -> int:
    return min(int(difficulty * BUCKETS), BUCKETS - 1)


def bucket_range(b: int) -> list[float]:
    return [round(b / BUCKETS, 4), round((b + 1) / BUCKETS, 4)]


@dataclass
class Objective:
    quality_floor: float | None
    ceiling: float | None

    def as_dict(self) -> dict:
        return {"quality_floor": self.quality_floor, "max_cost_per_turn_usd": self.ceiling}


def _cell(values: list[tuple[float, float]]) -> dict:
    scores = [s for s, _ in values]
    costs = [c for _, c in values]
    return {"n": len(values), "score": round(statistics.fmean(scores), 4) if scores else None,
            "cost": round(statistics.fmean(costs), 6) if costs else None}


def _slot_used(run: HarnessRun | None, slot: str) -> str | None:
    for choice in (run.tier_choices or []) if run is not None else []:
        if choice.get("slot") == slot:
            return choice.get("used")
    return None


# ------------------------------------------------------------------ inputs
def sweep_matrix(session: Session, sweep: HarnessTierSweep, spec: AgentSpec) -> dict:
    """slot -> bucket -> tier -> {n, score, cost} from the sweep's scored, difficulty-rated cases."""
    raw: dict[str, dict[int, dict[str, list]]] = {slot: {} for slot in spec.tiered_slots()}
    runs = {r.id: r for r in session.scalars(
        select(HarnessRun).where(HarnessRun.id.in_([c.run_id for c in sweep.cases if c.run_id])))}
    for c in sweep.cases:
        if c.score is None or c.difficulty is None:
            continue
        run = runs.get(c.run_id)
        for slot in raw:
            used = _slot_used(run, slot)
            if used is None:
                continue
            raw[slot].setdefault(bucket_of(c.difficulty), {}).setdefault(used, []).append((c.score, c.cost or 0.0))
    return {slot: {str(b): {t: _cell(v) for t, v in tiers.items()} for b, tiers in buckets.items()}
            for slot, buckets in raw.items()}


def live_observations(session: Session, agent_id: int, spec: AgentSpec) -> dict:
    """slot -> {"cells": bucket -> tier -> {n, score, cost, sufficient}, "tier_cost": tier -> {n, cost}} from live
    runs with tier choices joined to their turn's latest finished evaluation (design.md D8)."""
    runs = list(session.scalars(
        select(HarnessRun).where(HarnessRun.agent_id == agent_id, HarnessRun.traffic == "live",
                                 HarnessRun.tier_choices.is_not(None))))
    raw: dict[str, dict[int, dict[str, list]]] = {slot: {} for slot in spec.tiered_slots()}
    cost_raw: dict[str, dict[str, list[float]]] = {slot: {} for slot in spec.tiered_slots()}
    difficulties: list[float] = []
    for run in runs:
        cost = (run.usage or {}).get("cost") or 0.0
        for slot in raw:
            used = _slot_used(run, slot)
            if used is not None:
                cost_raw[slot].setdefault(used, []).append(cost)
        if run.difficulty is None:
            continue
        difficulties.append(run.difficulty)
        turn = session.scalar(
            select(AgentTurn).where(AgentTurn.agent_id == agent_id, AgentTurn.external_id == run.turn_external_id))
        if turn is None:
            continue
        ev = session.scalar(
            select(TurnEvaluation).where(TurnEvaluation.turn_id == turn.id, TurnEvaluation.target == "answer",
                                         TurnEvaluation.status == "done",
                                         TurnEvaluation.value.is_not(None))
            .order_by(TurnEvaluation.id.desc()).limit(1))
        if ev is None:
            continue
        for slot in raw:
            used = _slot_used(run, slot)
            if used is not None:
                raw[slot].setdefault(bucket_of(run.difficulty), {}).setdefault(used, []).append((ev.value, cost))
    out: dict = {"difficulties": difficulties, "slots": {}}
    for slot in raw:
        cells = {str(b): {t: {**_cell(v), "sufficient": len(v) >= MIN_LIVE_OBSERVATIONS} for t, v in tiers.items()}
                 for b, tiers in raw[slot].items()}
        tier_cost = {t: {"n": len(v), "cost": round(statistics.fmean(v), 6)} for t, v in cost_raw[slot].items() if v}
        out["slots"][slot] = {"cells": cells, "tier_cost": tier_cost}
    return out


# ------------------------------------------------------------------ the recommendation
def recommend_slot(slot: str, entry: TieredSlot, cells: dict, live: dict, objective: Objective,
                   default_difficulty: float | None) -> tuple[dict, list[dict]]:
    tiers = entry.ordered_tiers()
    order = {t: i for i, t in enumerate(tiers)}
    findings: list[dict] = []
    tier_cost = {t: v["cost"] for t, v in (live.get("tier_cost") or {}).items() if v["n"] >= MIN_LIVE_OBSERVATIONS}
    cloud = {t for t in tiers if is_cloud_ref(declared_model_ref(entry.tiers[t]))}  # type: ignore[index]

    def cost_of(t: str, cell: dict) -> float:
        return tier_cost.get(t, cell["cost"] or 0.0)

    buckets: list[dict] = []
    for b in range(BUCKETS):
        observed = {t: c for t, c in (cells.get(str(b)) or {}).items() if t in order and c["n"] >= MIN_SWEEP_CASES}
        row = {"bucket": b, "range": bucket_range(b), "choice": None, "reason": None,
               "cells": {t: {**c, "cost": cost_of(t, c)} for t, c in observed.items()}}
        if not observed:
            row["reason"] = "insufficient"
            buckets.append(row)
            continue
        floor, ceiling = objective.quality_floor, objective.ceiling
        within = [t for t in observed if ceiling is None or cost_of(t, observed[t]) <= ceiling]
        feasible = [t for t in within if floor is None or observed[t]["score"] >= floor]
        if feasible:
            row["choice"] = min(feasible, key=lambda t: (cost_of(t, observed[t]), order[t]))
            row["reason"] = "meets_objective"
        elif within:
            best = max(within, key=lambda t: (observed[t]["score"], -cost_of(t, observed[t]), -order[t]))
            row["choice"], row["reason"] = best, "floor_unmet"
            passing = [t for t in observed if floor is not None and observed[t]["score"] >= floor]
            cheapest = min(passing, key=lambda t: (cost_of(t, observed[t]), order[t])) if passing else None
            findings.append({
                "type": "floor_unmet", "slot": slot, "bucket": b, "range": bucket_range(b), "quality_floor": floor,
                "ceiling": ceiling, "best_tier_within_ceiling": best, "best_score_within_ceiling": observed[best]["score"],
                "tier_meeting_floor": cheapest,
                "tier_meeting_floor_cost": cost_of(cheapest, observed[cheapest]) if cheapest else None,
                "tier_meeting_floor_score": observed[cheapest]["score"] if cheapest else None,
            })
        else:
            row["choice"], row["reason"] = tiers[0], "ceiling_unmet"
            findings.append({"type": "ceiling_unmet", "slot": slot, "bucket": b, "range": bucket_range(b),
                             "ceiling": ceiling,
                             "cheapest_cost": min(cost_of(t, observed[t]) for t in observed)})
        if any(t in cloud and t not in tier_cost and (observed[t]["cost"] or 0) == 0 for t in observed):
            row["note"] = "a cloud tier's cost was not measurable (unpriced); its cost is treated as 0"
        buckets.append(row)

    # insufficient buckets inherit their lower neighbour's choice (the lowest inherits the first observed one)
    known = [r for r in buckets if r["choice"] is not None]
    if not known:
        findings.append({"type": "insufficient", "slot": slot,
                         "message": f"no difficulty bucket has {MIN_SWEEP_CASES}+ scored sweep cases on any tier"})
        return {"buckets": buckets, "thresholds": None, "default": None,
                "current": {"thresholds": entry.thresholds, "default": entry.default}}, findings
    previous = known[0]["choice"]
    for r in buckets:
        if r["choice"] is None:
            r["choice"], r["inherited"] = previous, True
        previous = r["choice"]

    # monotone smoothing: the tier never goes down as difficulty goes up
    running = 0
    for r in buckets:
        idx = order[r["choice"]]
        if idx < running:
            r["choice"], r["smoothed"] = tiers[running], True
        running = max(running, order[r["choice"]])

    thresholds = []
    for j in range(1, len(tiers)):
        first = next((r["bucket"] for r in buckets if order[r["choice"]] >= j), None)
        thresholds.append(1.0 if first is None else max(MIN_THRESHOLD, round(first / BUCKETS, 4)))
    b_default = bucket_of(default_difficulty) if default_difficulty is not None else BUCKETS // 2
    default = buckets[b_default]["choice"]

    for r in buckets:  # live divergence (never changes the recommendation)
        cell = ((live.get("cells") or {}).get(str(r["bucket"])) or {}).get(r["choice"])
        if (cell and cell["sufficient"] and objective.quality_floor is not None
                and cell["score"] < objective.quality_floor):
            findings.append({"type": "live_divergence", "slot": slot, "bucket": r["bucket"], "range": r["range"],
                             "tier": r["choice"], "live_score": cell["score"], "observations": cell["n"],
                             "quality_floor": objective.quality_floor})
    return {"buckets": buckets, "thresholds": thresholds, "default": default,
            "current": {"thresholds": entry.thresholds, "default": entry.default}}, findings


def analyse(session: Session, sweep_id: int, *, actor: str) -> HarnessTierAnalysis:
    sweep = session.get(HarnessTierSweep, sweep_id)
    if sweep is None:
        raise AnalysisError("not_found", f"sweep {sweep_id} not found")
    if sweep.status not in ("done", "stopped"):
        raise AnalysisError("sweep_not_finished", f"sweep {sweep_id} is {sweep.status}; analyse it once it has finished")
    rev = session.scalar(select(AgentSpecRevision).where(
        AgentSpecRevision.agent_id == sweep.agent_id, AgentSpecRevision.number == sweep.revision_number))
    spec = AgentSpec.model_validate(rev.spec)
    org = current_baseline(session)
    objective = Objective(
        spec.tiering.objective.quality_floor if spec.tiering is not None else None,
        effective_ceiling(spec, org.budget_caps, effective_limits(spec.budgets, org.budget_caps)),
    )
    matrix = sweep_matrix(session, sweep, spec)
    live = live_observations(session, sweep.agent_id, spec)
    live_d = live["difficulties"]
    sweep_d = [c.difficulty for c in sweep.cases if c.difficulty is not None]
    default_difficulty = (statistics.median(live_d) if len(live_d) >= MIN_LIVE_OBSERVATIONS
                          else statistics.median(sweep_d) if sweep_d else None)
    recommendations, findings = {}, []
    for slot, entry in spec.tiered_slots().items():
        rec, f = recommend_slot(slot, entry, matrix.get(slot, {}), live["slots"].get(slot, {}), objective,
                                default_difficulty)
        recommendations[slot] = rec
        findings += f
    row = HarnessTierAnalysis(
        agent_id=sweep.agent_id, sweep_id=sweep.id, source_revision=sweep.revision_number,
        objective=objective.as_dict(), matrix=matrix, live={"slots": live["slots"], "observations": len(live_d)},
        recommendations=recommendations, findings=findings, created_by=actor,
    )
    session.add(row)
    session.flush()
    audit.record(session, actor=actor, action="tiering.analyse", target_type="agent", target_id=sweep.agent_id,
                 details={"analysis": row.id, "sweep": sweep.id, "findings": len(findings)})
    return row


def apply(session: Session, analysis_id: int, *, actor: str, settings) -> tuple[HarnessTierAnalysis, AgentSpecRevision, bool]:
    """Creates a draft revision from the analysis's source revision with only the recommended thresholds and
    default tiers changed (spec "A recommendation is applied only as a draft revision")."""
    from app.harness import governance

    row = session.get(HarnessTierAnalysis, analysis_id)
    if row is None:
        raise AnalysisError("not_found", f"analysis {analysis_id} not found")
    agent = session.get(Agent, row.agent_id)
    source = governance.get_revision(session, row.agent_id, row.source_revision)
    doc = AgentSpec.model_validate(source.spec).normalized()
    changed = False
    for slot, rec in (row.recommendations or {}).items():
        if rec.get("thresholds") is None or slot not in doc["models"]:
            continue
        doc["models"][slot]["thresholds"] = rec["thresholds"]
        doc["models"][slot]["default"] = rec["default"]
        changed = True
    if not changed:
        raise AnalysisError("no_recommendation", "the analysis has no recommendation to apply (insufficient data)")
    rev, created = governance.create_revision(session, agent, doc, actor=actor, note=f"tiering analysis {row.id}")
    row.applied_revision = rev.number
    audit.record(session, actor=actor, action="tiering.apply", target_type="agent", target_id=row.agent_id,
                 details={"analysis": row.id, "revision": rev.number, "created": created, "findings": row.findings})
    return row, rev, created


def analysis_out(row: HarnessTierAnalysis) -> dict:
    return {
        "id": row.id, "agent_id": row.agent_id, "sweep_id": row.sweep_id, "source_revision": row.source_revision,
        "objective": row.objective, "matrix": row.matrix, "live": row.live, "recommendations": row.recommendations,
        "findings": row.findings, "applied_revision": row.applied_revision, "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


__all__ = ["TIERS", "AnalysisError", "analyse", "apply", "analysis_out", "recommend_slot", "bucket_of"]
