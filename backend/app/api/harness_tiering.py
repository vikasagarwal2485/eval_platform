"""Tier sweeps and analyses (`add-tiered-model-routing`, design.md D12), under `/api/harness/agents/{id}/tiering`."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import repo
from app.api.deps import get_actor, get_session
from app.harness import audit, governance
from app.harness.tiering import analysis as analysis_mod
from app.harness.tiering import sweep as sweep_mod
from app.harness.validate import SpecInvalid
from app.models import HarnessTierAnalysis, HarnessTierSweep, Suite

router = APIRouter(prefix="/api/harness/agents/{agent_id}/tiering")


def _err(status: int, code: str, message: str, **extra):
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message, **extra}})


_SWEEP_STATUS = {"not_hosted": 422, "invalid_state": 409, "not_tiered": 422, "unknown_suite": 422, "no_cases": 422,
                 "no_difficulty_source": 422}
_ANALYSIS_STATUS = {"not_found": 404, "sweep_not_finished": 409, "no_recommendation": 409}


class SweepTargetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    suite: str = Field(min_length=1)
    categories: list[str] = []


class SweepIn(SweepTargetIn):
    confirm_budget_usd: float = Field(ge=0, description="The most this sweep may spend; must cover the estimate.")


class AnalysisIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sweep_id: int = Field(ge=1)


def _plan(session: Session, agent_id: int, body: SweepTargetIn):
    repo.get_agent(session, agent_id)
    return sweep_mod.plan_sweep(session, agent_id, body.revision, body.suite, body.categories or None)


@router.post("/estimate")
def estimate(agent_id: int, body: SweepTargetIn, session: Session = Depends(get_session)):
    try:
        target = _plan(session, agent_id, body)
    except sweep_mod.SweepRejected as exc:
        return _err(_SWEEP_STATUS[exc.code], exc.code, exc.message)
    return sweep_mod.estimate(session, target)


@router.post("/sweeps", status_code=202)
def start_sweep(agent_id: int, body: SweepIn, request: Request, actor: str = Depends(get_actor),
                session: Session = Depends(get_session)):
    try:
        target = _plan(session, agent_id, body)
    except sweep_mod.SweepRejected as exc:
        return _err(_SWEEP_STATUS[exc.code], exc.code, exc.message)
    est = sweep_mod.estimate(session, target)
    if est["total_cost_usd"] > body.confirm_budget_usd:
        return _err(422, "budget_not_confirmed",
                    f"the sweep is estimated at ${est['total_cost_usd']:g}, above the confirmed ${body.confirm_budget_usd:g}",
                    estimate=est)
    suite = session.scalar(select(Suite).where(Suite.name == body.suite))
    row = HarnessTierSweep(agent_id=agent_id, revision_number=target.revision_number, suite_id=suite.id,
                           categories=list(body.categories), status="pending", budget_usd=body.confirm_budget_usd,
                           estimate=est, total=est["runs"], created_by=actor)
    session.add(row)
    session.flush()
    audit.record(session, actor=actor, action="tiering.sweep", target_type="agent", target_id=agent_id,
                 details={"sweep": row.id, "revision": target.revision_number, "suite": body.suite,
                          "budget_usd": body.confirm_budget_usd, "estimate_usd": est["total_cost_usd"]})
    session.commit()
    rt = request.app.state.harness
    judge = getattr(request.app.state, "tier_judge", None) or sweep_mod.make_judge(rt.sf, request.app.state.router)
    rt.spawn(sweep_mod.run_sweep(rt, row.id, target, judge))
    return sweep_mod.sweep_out(row)


@router.get("/sweeps")
def list_sweeps(agent_id: int, session: Session = Depends(get_session)):
    repo.get_agent(session, agent_id)
    rows = session.scalars(select(HarnessTierSweep).where(HarnessTierSweep.agent_id == agent_id)
                           .order_by(HarnessTierSweep.id.desc()))
    return [sweep_mod.sweep_out(r) for r in rows]


@router.get("/sweeps/{sweep_id}")
def get_sweep(agent_id: int, sweep_id: int, session: Session = Depends(get_session)):
    row = session.get(HarnessTierSweep, sweep_id)
    if row is None or row.agent_id != agent_id:
        return _err(404, "not_found", f"sweep {sweep_id} not found")
    return sweep_mod.sweep_out(row, with_cases=True)


@router.post("/analyses", status_code=201)
def create_analysis(agent_id: int, body: AnalysisIn, actor: str = Depends(get_actor),
                    session: Session = Depends(get_session)):
    sweep = session.get(HarnessTierSweep, body.sweep_id)
    if sweep is None or sweep.agent_id != agent_id:
        return _err(404, "not_found", f"sweep {body.sweep_id} not found")
    try:
        row = analysis_mod.analyse(session, body.sweep_id, actor=actor)
    except analysis_mod.AnalysisError as exc:
        return _err(_ANALYSIS_STATUS[exc.code], exc.code, exc.message)
    session.commit()
    return analysis_mod.analysis_out(row)


@router.get("/analyses")
def list_analyses(agent_id: int, session: Session = Depends(get_session)):
    repo.get_agent(session, agent_id)
    rows = session.scalars(select(HarnessTierAnalysis).where(HarnessTierAnalysis.agent_id == agent_id)
                           .order_by(HarnessTierAnalysis.id.desc()))
    return [analysis_mod.analysis_out(r) for r in rows]


@router.get("/analyses/{analysis_id}")
def get_analysis(agent_id: int, analysis_id: int, session: Session = Depends(get_session)):
    row = session.get(HarnessTierAnalysis, analysis_id)
    if row is None or row.agent_id != agent_id:
        return _err(404, "not_found", f"analysis {analysis_id} not found")
    return analysis_mod.analysis_out(row)


@router.post("/analyses/{analysis_id}/apply", status_code=201)
def apply_analysis(agent_id: int, analysis_id: int, request: Request, actor: str = Depends(get_actor),
                   session: Session = Depends(get_session)):
    row = session.get(HarnessTierAnalysis, analysis_id)
    if row is None or row.agent_id != agent_id:
        return _err(404, "not_found", f"analysis {analysis_id} not found")
    try:
        row, rev, created = analysis_mod.apply(session, analysis_id, actor=actor, settings=request.app.state.settings)
    except analysis_mod.AnalysisError as exc:
        return _err(_ANALYSIS_STATUS[exc.code], exc.code, exc.message)
    except SpecInvalid as exc:
        return _err(422, "invalid_spec", "the recommended revision is not valid",
                    errors=[i.as_dict() for i in exc.issues])
    session.commit()
    return {"revision": governance.revision_out(rev, with_spec=False), "created": created,
            "analysis": analysis_mod.analysis_out(row)}
