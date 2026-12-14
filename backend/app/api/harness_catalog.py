"""Task catalog and catalog-routing routes (`add-harness-task-catalog`, design.md D11)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app import repo
from app.api.deps import get_actor, get_session
from app.harness.catalog import report, store
from app.harness.catalog.model import validate_catalog
from app.harness.validate import SpecInvalid

router = APIRouter(prefix="/api/harness")


def _err(status: int, code: str, message: str, **extra):
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message, **extra}})


class CatalogIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    catalog: str | dict[str, Any]
    accept_impact: bool = False


def _current(session: Session, name: str):
    try:
        return store.current(session, name)
    except store.CatalogNotFound as exc:
        return _err(404, "not_found", str(exc))


@router.get("/catalog/{name}")
def get_catalog(name: str, session: Session = Depends(get_session)):
    cur = _current(session, name)
    if isinstance(cur, JSONResponse):
        return cur
    session.commit()  # may have just been seeded
    return store.row_out(cur[1])


@router.get("/catalog/{name}/versions")
def list_versions(name: str, session: Session = Depends(get_session)):
    cur = _current(session, name)
    if isinstance(cur, JSONResponse):
        return cur
    session.commit()
    return [store.row_out(r, with_document=False) for r in store.versions(session, name)]


@router.post("/catalog/{name}/validate")
def validate(name: str, body: CatalogIn, session: Session = Depends(get_session)):
    rep = validate_catalog(body.catalog)
    out = rep.as_dict()
    out["impact"] = store.impact_report(session, rep.catalog) if rep.ok else []
    if rep.ok and rep.catalog.name != name:
        out["ok"] = False
        out["errors"] = [{"path": "name", "message": f"the document is catalog '{rep.catalog.name}', not '{name}'",
                          "rule": "name_fixed"}]
    return out


@router.put("/catalog/{name}")
def save(name: str, body: CatalogIn, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    try:
        row, created, impact = store.save(session, name, body.catalog, actor=actor, accept_impact=body.accept_impact)
    except SpecInvalid as exc:
        return _err(422, "invalid_catalog", "the catalog is not valid", errors=[i.as_dict() for i in exc.issues])
    except store.CatalogImpact as exc:
        return _err(409, "catalog_impact", "the change would leave catalog routers unable to hand off; pass "
                    "accept_impact to save anyway", impact=exc.impact)
    session.commit()
    return {**store.row_out(row), "created": created, "impact": impact}


Window = Literal["1h", "24h", "7d", "30d", "90d", "all"]


@router.get("/agents/{agent_id}/routing/agreement")
def agreement(agent_id: int, window: Window = "7d", session: Session = Depends(get_session)):
    from app.harness.runtime import active_revision

    repo.get_agent(session, agent_id)
    rev = active_revision(session, agent_id)
    driver = ((rev.spec or {}).get("driver") or {}) if rev is not None else {}
    # add-classifier-improvement-loop: a router checked by the loop has no shadow; the page shows agreement only for a
    # router whose active revision still runs one
    return {**report.agreement(session, agent_id, window=window),
            "shadow_configured": bool(driver.get("shadow_classifier"))}


Method = Literal["any", "classifier_head", "llm_classification", "llm_estimate", "heuristic"]


@router.get("/agents/{agent_id}/routing/export")
def export(agent_id: int, window: Window = "30d", method: Method = "any", model: str | None = None,
           session: Session = Depends(get_session)):
    agent = repo.get_agent(session, agent_id)
    body = report.to_jsonl(report.export_lines(session, agent_id, window=window, method=method, model=model))
    return Response(content=body, media_type="application/x-ndjson",
                    headers={"Content-Disposition": f'attachment; filename="{agent.name}-routing-{window}.jsonl"'})
