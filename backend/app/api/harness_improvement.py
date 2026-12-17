"""The classifier improvement loop's API (`add-classifier-improvement-loop`): labeller reports, a router's loop, its
review queue, exports, health reports and classifier releases."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import repo
from app.api.deps import get_actor, get_session
from app.harness.improvement import config as config_mod
from app.harness.improvement import labeller as labeller_mod
from app.models import HarnessLabellerReport

router = APIRouter(prefix="/api/harness")


def _err(status: int, code: str, message: str, **extra):
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message, **extra}})


def _transport(request: Request):
    return getattr(request.app.state.harness, "classifier_transport", None)


# ------------------------------------------------------------------ labeller reports (design.md D9)
class LabellerReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report: dict = Field(description="An llms `route_eval` JSON report, as written to reports/routing/.")
    model: str | None = Field(default=None, description="The labeller backend to take, when the report has several.")


@router.post("/improvement/labeller-reports", status_code=201)
def upload_labeller_report(body: LabellerReportIn, actor: str = Depends(get_actor),
                           session: Session = Depends(get_session)):
    try:
        row = labeller_mod.record(session, body.report, model=body.model, actor=actor)
    except labeller_mod.ReportRejected as exc:
        return _err(422, exc.code, exc.message)
    session.commit()
    return labeller_mod.out(row)


@router.get("/improvement/labeller-reports")
def list_labeller_reports(session: Session = Depends(get_session)):
    rows = session.scalars(select(HarnessLabellerReport).order_by(HarnessLabellerReport.id.desc()))
    return [labeller_mod.out(r) for r in rows]


# ------------------------------------------------------------------ a router's loop
class LoopIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    labeller: str | None = Field(default=None, description="One of the router's evaluators; by default the first "
                                                          "with a passing labeller report.")
    schedule_days: int = 7
    audit_rate: float = 0.02
    max_classification: str = "confidential"


@router.get("/agents/{agent_id}/improvement")
async def get_loop(agent_id: int, request: Request, session: Session = Depends(get_session)):
    agent = repo.get_agent(session, agent_id)
    row = config_mod.get(session, agent_id)
    unmet, facts = await config_mod.preconditions(session, agent, labeller=row.labeller if row else None,
                                                  transport=_transport(request))
    return {**facts, "unmet": unmet, **config_mod.out(row)}  # an enabled loop's own labeller wins over the candidate


@router.put("/agents/{agent_id}/improvement")
async def put_loop(agent_id: int, body: LoopIn, request: Request, actor: str = Depends(get_actor),
                   session: Session = Depends(get_session)):
    agent = repo.get_agent(session, agent_id)
    if not body.enabled:
        row = config_mod.disable(session, agent, actor=actor)
        session.commit()
        return config_mod.out(row)
    settings = config_mod.Settings(body.schedule_days, body.audit_rate, body.max_classification,
                                   labeller=body.labeller)
    try:
        row = await config_mod.enable(session, agent, settings, actor=actor, transport=_transport(request))
    except config_mod.EnableRefused as exc:
        return _err(422, "preconditions_unmet", str(exc), unmet=exc.unmet)
    session.commit()
    return config_mod.out(row)


# ------------------------------------------------------------------ review queue and exports
def _not_router(agent):
    return _err(422, "not_catalog_router", f"'{agent.name}' is not a catalog router (a hosted one needs an active "
                "revision of one, an external one a declared classification model)")


def _catalog(session: Session, agent):
    from app.harness.catalog.store import current
    from app.harness.improvement.router import router_models

    models = router_models(session, agent)
    if models is None:
        return None, None, None
    cat, row = current(session, models.spec.driver.rules.catalog)
    return cat, row, models


@router.get("/agents/{agent_id}/improvement/queue")
def get_queue(agent_id: int, status: str = "open", session: Session = Depends(get_session)):
    from app.harness.improvement import review

    repo.get_agent(session, agent_id)
    return [review.item_out(session, i) for i in review.queue(session, agent_id, status=status)]


class ResolveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = Field(description="accept_classifier | accept_labeller | choose | discard")
    value: str | None = Field(default=None, description="The catalog value, for `choose`.")
    destination: str | None = Field(default=None, description="train | gold (not for `discard`).")


@router.post("/agents/{agent_id}/improvement/queue/{item_id}")
def resolve_item(agent_id: int, item_id: int, body: ResolveIn, actor: str = Depends(get_actor),
                 session: Session = Depends(get_session)):
    from app.harness.improvement import review
    from app.models import HarnessLabelItem

    agent = repo.get_agent(session, agent_id)
    item = session.get(HarnessLabelItem, item_id)
    if item is None or item.agent_id != agent_id:
        return _err(404, "not_found", f"review item {item_id} not found for agent {agent_id}")
    cat, _, _ = _catalog(session, agent)
    if cat is None:
        return _not_router(agent)
    try:
        review.resolve(session, item, cat, action=body.action, destination=body.destination, value=body.value,
                       actor=actor)
    except review.ReviewRejected as exc:
        return _err(exc.status, exc.code, exc.message)
    session.commit()
    return review.item_out(session, item)


@router.get("/agents/{agent_id}/improvement/export")
async def get_export(agent_id: int, request: Request, session: Session = Depends(get_session)):
    from app.harness.improvement import review
    from app.harness.improvement.router import taxonomy_hash

    agent = repo.get_agent(session, agent_id)
    cat, row, models = _catalog(session, agent)
    if cat is None:
        return _not_router(agent)
    taxonomy = (await taxonomy_hash(models.classifier_endpoint, transport=_transport(request))
                if models.classifier_endpoint else None)
    return {**review.export(session, agent_id, cat), "catalog": {"name": row.name, "version": row.version},
            "taxonomy_hash": taxonomy}


# ------------------------------------------------------------------ health reports
@router.get("/agents/{agent_id}/improvement/reports")
def list_reports(agent_id: int, limit: int = 20, session: Session = Depends(get_session)):
    from app.harness.improvement import health
    from app.models import HarnessClassifierReport

    repo.get_agent(session, agent_id)
    rows = session.scalars(select(HarnessClassifierReport).where(HarnessClassifierReport.agent_id == agent_id)
                           .order_by(HarnessClassifierReport.id.desc()).limit(limit))
    return [health.out(r) for r in rows]


@router.post("/agents/{agent_id}/improvement/reports", status_code=201)
def create_report(agent_id: int, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    """An on-demand report over the last schedule's length (7 days by default) up to now. It does not move the
    schedule."""
    from app.harness.improvement import health

    agent = repo.get_agent(session, agent_id)
    cfg = config_mod.get(session, agent_id)
    if cfg is None:
        return _err(409, "loop_not_configured", f"the improvement loop was never enabled for '{agent.name}'")
    cat, _, _ = _catalog(session, agent)
    if cat is None:
        return _not_router(agent)
    row = health.produce(session, cfg, cat, trigger="manual", actor=actor)
    session.commit()
    return health.out(row)


# ------------------------------------------------------------------ classifier releases (spec `classifier-release`)
class ReleaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_provider: str = Field(min_length=1, description="The custom-kind provider serving the candidate.")
    training_cutoff: datetime = Field(description="The cut-off of the training export the candidate was built from.")
    frozen_gold: dict | None = Field(default=None, description="The candidate's llms `route_eval` report.")
    baseline_frozen_gold: dict | None = Field(default=None,
                                              description="The current classifier's report, when no promoted release "
                                                          "has one.")


class EvaluateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    basis: Literal["fresh_gold", "frozen_gold", "both"] = Field(
        default="both", description="The gates that decide the release: fresh gold, the frozen-gold reports, or both.")


class FrozenGoldIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frozen_gold: dict = Field(description="The candidate's llms `route_eval` report on the frozen gold set.")
    baseline_frozen_gold: dict | None = Field(default=None,
                                              description="The current classifier's report, when no promoted release "
                                                          "has one.")


class PromoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thresholds: dict[str, float] | None = Field(default=None, description="Edited `min_confidence` per signal head.")


def _release(session: Session, agent_id: int, release_id: int):
    from app.models import HarnessClassifierRelease

    row = session.get(HarnessClassifierRelease, release_id)
    return row if row is not None and row.agent_id == agent_id else None


@router.get("/agents/{agent_id}/releases")
def list_releases(agent_id: int, session: Session = Depends(get_session)):
    from app.harness.improvement import release as release_mod
    from app.models import HarnessClassifierRelease

    repo.get_agent(session, agent_id)
    rows = list(session.scalars(select(HarnessClassifierRelease).where(HarnessClassifierRelease.agent_id == agent_id)
                                .order_by(HarnessClassifierRelease.id.desc())))
    # who a promotion would affect: every router using the same classifier provider, shown before anyone confirms
    affected = {p: release_mod.affected_routers(session, p) for p in {r.provider for r in rows}}
    return [{**release_mod.out(r), "affected_routers": affected[r.provider]} for r in rows]


@router.post("/agents/{agent_id}/releases", status_code=201)
async def register_release(agent_id: int, body: ReleaseIn, request: Request, actor: str = Depends(get_actor),
                           session: Session = Depends(get_session)):
    from app.harness.improvement import release as release_mod

    agent = repo.get_agent(session, agent_id)
    cat, _, _ = _catalog(session, agent)
    if cat is None:
        return _not_router(agent)
    try:
        row = await release_mod.register(session, agent, cat, candidate_provider=body.candidate_provider,
                                         training_cutoff=body.training_cutoff, frozen_gold=body.frozen_gold,
                                         baseline_frozen_gold=body.baseline_frozen_gold, actor=actor,
                                         transport=_transport(request))
    except release_mod.ReleaseRejected as exc:
        return _err(exc.status, exc.code, exc.message)
    session.commit()
    return release_mod.out(row)


@router.post("/agents/{agent_id}/releases/{release_id}/evaluate")
async def evaluate_release(agent_id: int, release_id: int, request: Request, body: EvaluateIn | None = None,
                           actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    from app.harness import audit
    from app.harness.improvement import release as release_mod

    agent = repo.get_agent(session, agent_id)
    row = _release(session, agent_id, release_id)
    if row is None:
        return _err(404, "not_found", f"release {release_id} not found for agent {agent_id}")
    cat, _, models = _catalog(session, agent)
    if cat is None or models.classifier_endpoint is None:
        return _err(422, "not_custom_classifier", f"'{agent.name}' does not route with a custom-kind classifier")
    if row.status in ("promoted", "superseded", "rolled_back"):
        return _err(409, "already_promoted", f"release {release_id} is {row.status}")
    basis = body.basis if body else "both"
    try:
        await release_mod.evaluate(session, row, cat, current_endpoint=models.classifier_endpoint,
                                   transport=_transport(request), basis=basis)
    except release_mod.ReleaseRejected as exc:
        return _err(exc.status, exc.code, exc.message)
    except httpx.HTTPError as exc:
        return _err(502, "classifier_failed", f"a classifier did not answer: {exc}")
    audit.record(session, actor=actor, action="classifier.evaluate", target_type="agent", target_id=agent_id,
                 details={"release_id": row.id, "status": row.status, "recommended": row.recommended,
                          "basis": basis})
    session.commit()
    return release_mod.out(row)


@router.put("/agents/{agent_id}/releases/{release_id}/frozen-gold")
def attach_frozen_gold(agent_id: int, release_id: int, body: FrozenGoldIn, actor: str = Depends(get_actor),
                       session: Session = Depends(get_session)):
    """Attach (or replace) the llms `route_eval` reports a frozen-gold evaluation compares."""
    from app.harness import audit
    from app.harness.improvement import release as release_mod

    repo.get_agent(session, agent_id)
    row = _release(session, agent_id, release_id)
    if row is None:
        return _err(404, "not_found", f"release {release_id} not found for agent {agent_id}")
    try:
        release_mod.attach_frozen_gold(row, body.frozen_gold, body.baseline_frozen_gold)
    except release_mod.ReleaseRejected as exc:
        return _err(exc.status, exc.code, exc.message)
    audit.record(session, actor=actor, action="classifier.frozen_gold", target_type="agent", target_id=agent_id,
                 details={"release_id": row.id, "baseline": body.baseline_frozen_gold is not None})
    session.commit()
    return release_mod.out(row)


@router.post("/agents/{agent_id}/releases/{release_id}/promote")
def promote_release(agent_id: int, release_id: int, body: PromoteIn | None = None, actor: str = Depends(get_actor),
                    session: Session = Depends(get_session)):
    from app.harness.catalog.store import CatalogImpact
    from app.harness.improvement import release as release_mod

    agent = repo.get_agent(session, agent_id)
    row = _release(session, agent_id, release_id)
    if row is None:
        return _err(404, "not_found", f"release {release_id} not found for agent {agent_id}")
    cat, cat_row, _ = _catalog(session, agent)
    try:
        result = release_mod.promote(session, row, cat, cat_row.name, thresholds=(body.thresholds if body else None),
                                     actor=actor)
    except release_mod.ReleaseRejected as exc:
        session.rollback()
        return _err(exc.status, exc.code, exc.message)
    except CatalogImpact as exc:
        session.rollback()
        return _err(409, "catalog_impact", "saving the thresholds would strand routers", impact=exc.impact)
    session.commit()
    return {**release_mod.out(row), **result}


@router.post("/agents/{agent_id}/releases/rollback")
def rollback_release(agent_id: int, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    from app.harness.improvement import release as release_mod

    agent = repo.get_agent(session, agent_id)
    cat, cat_row, models = _catalog(session, agent)
    provider = release_mod._provider_name(models.classifier) if models else None
    if cat is None or provider is None:
        return _err(422, "not_custom_classifier", f"'{agent.name}' does not route with a custom-kind classifier")
    try:
        result = release_mod.rollback(session, provider, cat, cat_row.name, actor=actor)
    except release_mod.ReleaseRejected as exc:
        session.rollback()
        return _err(exc.status, exc.code, exc.message)
    session.commit()
    return result
