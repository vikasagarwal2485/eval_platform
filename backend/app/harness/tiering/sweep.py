"""Tier sweeps (spec `agent-harness-tier-learning`, "A tier sweep measures every tier on the same inputs"; design.md
D7).

A sweep replays a test suite's cases against one revision once per declared tier, forcing that tier on every tiered
slot, in non-live `sweep` traffic (so nothing is ingested, evaluated as a live turn or able to change a revision).
Each output is scored deterministically when the case allows it (`gate.score_case`), otherwise by the agent's own
evaluators with its live rubric. Each case's difficulty is measured once - from its own config, a difficulty-emitting
router that hands off to this agent (routing call only), or the agent's estimator - so the analysis can bucket it.

With several tiered slots, a sweep forces the same tier on all of them at once; the analysis attributes a run's
score to the tier each slot actually used (its `tier_choices`).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.harness.gate import POLL_S, score_case
from app.harness.runtime import HarnessRuntime, InvokeRejected, tier_history
from app.harness.spec import TIERS, AgentSpec, LlmStep, PipelineDriver, RouterDriver, SingleShotDriver
from app.harness.tiering.selection import estimate_call_cost, estimate_prompt_tokens
from app.models import Agent, AgentSpecRevision, HarnessTierSweep, HarnessTierSweepCase, Suite, TestCase, utcnow
from app.schemas import declared_model_ref

log = logging.getLogger(__name__)

# (agent_id, case prompt, output, models the run used) -> judged score in [0, 1], or None when nothing could judge it
Judge = Callable[[int, str, str, list[str]], Awaitable[float | None]]


class SweepRejected(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class SweepTarget:
    agent_id: int
    agent_name: str
    revision_number: int
    mode: str  # "live" runs the active revision, "test" the staged one
    spec: AgentSpec
    tiers: list[str]
    cases: list[dict]
    difficulty: dict = field(default_factory=dict)  # {"router_id": int} | {"estimator": True} | {}


def sweep_tiers(spec: AgentSpec) -> list[str]:
    """Every tier any tiered slot declares, in low < medium < high order."""
    declared = {t for slot in spec.tiered_slots().values() for t in slot.tiers}
    return [t for t in TIERS if t in declared]


def llm_slots_per_run(spec: AgentSpec) -> list[str]:
    """The model slots one run calls (one entry per call), for the cost estimate."""
    d = spec.driver
    if isinstance(d, SingleShotDriver):
        return [d.model]
    if isinstance(d, PipelineDriver):
        return [s.model for s in d.steps if isinstance(s, LlmStep)]
    return [d.routing_model]


def _router_for(session: Session, agent: Agent) -> Agent | None:
    """A hosted router whose active revision rates difficulty (emit_difficulty, or catalog rules) and hands off to
    `agent` (design.md D7)."""
    from app.harness.runtime import active_revision

    for router in session.scalars(select(Agent).where(Agent.runtime == "hosted", Agent.kind == "router")):
        rev = active_revision(session, router.id)
        if rev is None:
            continue
        spec = AgentSpec.model_validate(rev.spec)
        # a catalog router always rates difficulty (add-harness-task-catalog); others only with emit_difficulty
        rates = (spec.driver.emit_difficulty or spec.driver.uses_catalog()) if isinstance(spec.driver, RouterDriver) else False
        if rates and agent.name in spec.driver.handoff_targets:
            return router
    return None


DIFFICULTY_TAG = "difficulty:"


def _case_difficulty(case: TestCase) -> float | None:
    """A case's own difficulty: a `difficulty:<0-1>` tag (the authoring format has free-form tags but no difficulty
    field), or a `difficulty` number in its config."""
    candidates: list = [t[len(DIFFICULTY_TAG):] for t in (case.tags or []) if isinstance(t, str)
                        and t.startswith(DIFFICULTY_TAG)]
    candidates.append((case.config or {}).get("difficulty"))
    for value in candidates:
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                continue
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
            return float(value)
    return None


def plan_sweep(session: Session, agent_id: int, revision_number: int, suite_name: str,
               categories: list[str] | None = None) -> SweepTarget:
    from app.harness import governance

    agent = session.get(Agent, agent_id)
    if agent is None or (agent.runtime or "external") != "hosted":
        raise SweepRejected("not_hosted", f"agent {agent_id} is not a hosted agent")
    rev: AgentSpecRevision = governance.get_revision(session, agent_id, revision_number)
    if rev.status not in ("active", "staged"):
        raise SweepRejected(
            "invalid_state", f"revision {revision_number} is {rev.status}; only the active or staged revision has "
            "gateway groups to sweep")
    spec = AgentSpec.model_validate(rev.spec)
    tiers = sweep_tiers(spec)
    if not tiers:
        raise SweepRejected("not_tiered", f"revision {revision_number} declares no tiered model slot")
    suite = session.scalar(select(Suite).where(Suite.name == suite_name))
    if suite is None:
        raise SweepRejected("unknown_suite", f"no test suite named '{suite_name}' exists")
    rows = [c for c in suite.cases if not categories or c.category in categories]
    if not rows:
        raise SweepRejected("no_cases", "the suite has no case in the selected categories")
    cases = [{"id": c.id, "prompt": c.prompt, "expected": c.expected, "category": c.category,
              "config": dict(c.config or {}), "difficulty": _case_difficulty(c)} for c in rows]
    difficulty: dict = {}
    if any(c["difficulty"] is None for c in cases):
        router = _router_for(session, agent)
        if router is not None:
            difficulty = {"router_id": router.id, "router_name": router.name}
        elif spec.tiering is not None and spec.tiering.estimator is not None:
            difficulty = {"estimator": True}
        else:
            raise SweepRejected(
                "no_difficulty_source",
                "the sweep cannot rate these cases' difficulty: give each case a `difficulty` in its config, register "
                f"a difficulty-emitting router that hands off to '{agent.name}', or declare `tiering.estimator`",
            )
    return SweepTarget(agent.id, agent.name, rev.number, "live" if rev.status == "active" else "test", spec, tiers,
                       cases, difficulty)


def estimate(session: Session, target: SweepTarget) -> dict:
    """Calls and estimated USD cost per tier (design.md D5 estimator x cases), without running anything. An
    unpriced cloud tier makes its cost a lower bound, reported in `unpriced`."""
    spec = target.spec
    history = tier_history(session, target.agent_id)
    expected = spec.tiering.expected_completion_tokens if spec.tiering is not None else 512
    slots = llm_slots_per_run(spec)
    per_tier: dict[str, dict] = {}
    for tier in target.tiers:
        cost, unpriced = 0.0, set()
        for case in target.cases:
            prompt_tokens = estimate_prompt_tokens([{"content": case["prompt"]}])
            for slot in slots:
                entry = spec.models[slot]
                tiered = spec.tiered_slots().get(slot)
                if tiered is not None:
                    used = tier if tier in tiered.tiers else tiered.default
                    ref, key = declared_model_ref(tiered.tiers[used]), f"{slot}__{used}"  # type: ignore[index]
                else:
                    ref, key = declared_model_ref(entry), slot  # type: ignore[arg-type]
                c = estimate_call_cost(ref, prompt_tokens, expected, history.get(key))
                if c is None:
                    unpriced.add(key)
                else:
                    cost += c
        per_tier[tier] = {"runs": len(target.cases), "calls": len(target.cases) * len(slots),
                          "cost_usd": round(cost, 6), "unpriced": sorted(unpriced)}
    total = round(sum(t["cost_usd"] for t in per_tier.values()), 6)
    rated = sum(1 for c in target.cases if c["difficulty"] is None)
    return {"tiers": per_tier, "total_cost_usd": total, "runs": len(target.cases) * len(target.tiers),
            "difficulty_runs": rated, "difficulty_source": _source_label(target),
            "unpriced": sorted({k for t in per_tier.values() for k in t["unpriced"]})}


def _source_label(target: SweepTarget) -> str:
    if "router_id" in target.difficulty:
        return "router"
    if target.difficulty.get("estimator"):
        return "estimator"
    return "case_config"


# ------------------------------------------------------------------ scoring
def score_output(case: dict, output: str, status: str) -> tuple[float | None, str]:
    """(score, method) by deterministic scoring when the case allows it; `("judge", None)` is signalled by the
    method `needs_judge`."""
    row = SimpleNamespace(expected=case["expected"], category=case["category"], config=case["config"])
    verdict, value, _outcome = score_case(row, output, status)  # type: ignore[arg-type]
    if verdict != "unscored":
        return value, "deterministic"
    if status != "ok":
        return 0.0, "run_failed"
    return None, "needs_judge"


def make_judge(session_factory, router) -> Judge:
    """The live evaluation path applied to a sweep output: the agent's configured evaluators (same-model ones
    excluded, unavailable ones skipped), its live rubric, the panel mean."""
    from app.core.eval_context import resolve_rubric
    from app.core.eval_resolution import resolve_evaluators
    from app.core.scoring.judge import JudgeCall, run_judge
    from app.core.scoring.judging import aggregate_judgements

    async def judge(agent_id: int, prompt: str, output: str, models: list[str]) -> float | None:
        with session_factory() as session:
            agent = session.get(Agent, agent_id)
            evaluators = list((agent.eval_config or {}).get("evaluators") or [])
            rubric = resolve_rubric(agent)
        resolved = resolve_evaluators(router, evaluators, models)
        if not resolved.available:
            return None
        judgements = []
        for ev in resolved.available:
            score, _ = await run_judge(router, ev, JudgeCall(task=prompt, response=output, rubric=rubric, kind="turn_eval"))
            judgements.append(SimpleNamespace(judge_model=ev, value=score.value, outcome=score.outcome, detail=score.detail))
        return aggregate_judgements(judgements, kind="turn_eval", mode="panel").value

    return judge


# ------------------------------------------------------------------ the job
def _update(rt: HarnessRuntime, sweep_id: int, **fields) -> None:
    with rt.sf() as session:
        row = session.get(HarnessTierSweep, sweep_id)
        for k, v in fields.items():
            setattr(row, k, v)
        session.commit()


async def _measure_difficulty(rt: HarnessRuntime, target: SweepTarget, case: dict) -> tuple[float | None, str | None, float]:
    if case["difficulty"] is not None:
        return case["difficulty"], "case_config", 0.0
    if "router_id" in target.difficulty:
        agent_id, mode = target.difficulty["router_id"], "live"
    else:
        agent_id, mode = target.agent_id, target.mode
    try:
        result = await rt.invoke(agent_id, case["prompt"], mode=mode, traffic="sweep", difficulty_only=True,
                                 session_id=f"sweep-{uuid.uuid4().hex}")
    except InvokeRejected:
        return None, None, 0.0
    signal = result.difficulty_signal or {}
    source = "router" if "router_id" in target.difficulty else "estimator"
    return signal.get("difficulty"), source if signal.get("difficulty") is not None else None, result.usage.get("cost") or 0.0


async def run_sweep(rt: HarnessRuntime, sweep_id: int, target: SweepTarget, judge: Judge | None) -> None:
    spent = 0.0
    try:
        with rt.sf() as session:
            budget = session.get(HarnessTierSweep, sweep_id).budget_usd
        _update(rt, sweep_id, status="running", total=len(target.cases) * len(target.tiers))
        completed = 0
        for case in target.cases:
            difficulty, d_source, cost = await _measure_difficulty(rt, target, case)
            spent += cost
            for tier in target.tiers:
                while rt.is_measuring():  # never overlap a benchmark measurement
                    await asyncio.sleep(POLL_S)
                if spent > budget or (spent > 0 and spent >= budget):
                    _update(rt, sweep_id, status="stopped", spent_usd=round(spent, 6), finished_at=utcnow(),
                            error=f"the confirmed budget of ${budget:g} was spent before the sweep finished")
                    return
                try:
                    result = await rt.invoke(
                        target.agent_id, case["prompt"], reference=case["expected"], mode=target.mode, traffic="sweep",
                        force_tier=tier, difficulty=difficulty, session_id=f"sweep-{uuid.uuid4().hex}",
                    )
                    status, output, run_id, usage = result.status, result.output, result.run_id, result.usage
                    models = _run_models(rt, run_id)
                except InvokeRejected as exc:
                    status, output, run_id, usage, models = "error", "", None, {}, []
                    log.warning("sweep %s: case %s tier %s rejected: %s", sweep_id, case["id"], tier, exc.message)
                run_cost = usage.get("cost") or 0.0
                spent += run_cost
                score, method = score_output(case, output, status)
                if method == "needs_judge":
                    score = await judge(target.agent_id, case["prompt"], output, models) if judge else None
                    method = "judge" if score is not None else "unscored"
                completed += 1
                with rt.sf() as session:
                    session.add(HarnessTierSweepCase(
                        sweep_id=sweep_id, case_id=case["id"], tier=tier, run_id=run_id, status=status, score=score,
                        method=method, cost=usage.get("cost"), latency_ms=usage.get("duration_ms"),
                        difficulty=difficulty, difficulty_source=d_source,
                    ))
                    row = session.get(HarnessTierSweep, sweep_id)
                    row.completed, row.spent_usd = completed, round(spent, 6)
                    session.commit()
        _update(rt, sweep_id, status="done", spent_usd=round(spent, 6), finished_at=utcnow())
    except asyncio.CancelledError:
        _update(rt, sweep_id, status="error", error="the sweep was cancelled", finished_at=utcnow())
        raise
    except Exception as exc:  # noqa: BLE001 - a sweep failure is recorded, never a crash
        log.exception("tier sweep %s failed", sweep_id)
        _update(rt, sweep_id, status="error", error=str(exc), spent_usd=round(spent, 6), finished_at=utcnow())


def _run_models(rt: HarnessRuntime, run_id: str | None) -> list[str]:
    from app.models import HarnessRun

    if run_id is None:
        return []
    with rt.sf() as session:
        run = session.get(HarnessRun, run_id)
        return sorted({s["model"] for s in (run.spans or []) if s.get("type") == "llm" and s.get("model")})


def sweep_out(row: HarnessTierSweep, *, with_cases: bool = False) -> dict:
    out = {
        "id": row.id, "agent_id": row.agent_id, "revision": row.revision_number, "suite_id": row.suite_id,
        "categories": row.categories, "status": row.status, "error": row.error, "budget_usd": row.budget_usd,
        "spent_usd": row.spent_usd, "estimate": row.estimate, "total": row.total, "completed": row.completed,
        "created_by": row.created_by, "created_at": row.created_at.isoformat() if row.created_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }
    if with_cases:
        out["cases"] = [
            {"case_id": c.case_id, "tier": c.tier, "run_id": c.run_id, "status": c.status, "score": c.score,
             "method": c.method, "cost": c.cost, "latency_ms": c.latency_ms, "difficulty": c.difficulty,
             "difficulty_source": c.difficulty_source}
            for c in sorted(row.cases, key=lambda c: c.id)
        ]
    return out
