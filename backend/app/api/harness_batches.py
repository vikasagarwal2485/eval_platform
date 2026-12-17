"""Suite batches under `/api/harness/agents/{id}/batches`: run selected test suites through a hosted agent, one suite
after another (`app.harness.suite_batch`)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import repo
from app.api.deps import get_actor, get_session
from app.harness import audit
from app.harness import suite_batch as batch_mod
from app.models import HarnessSuiteBatch

router = APIRouter(prefix="/api/harness/agents/{agent_id}/batches")


def _err(status: int, code: str, message: str):
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message}})


class BatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite_ids: list[int]
    mode: Literal["live", "test"] = "live"
    # append the same answer-format instruction a model evaluation run adds, so answers can be scored exactly
    format_prompts: bool = True


@router.post("", status_code=202)
def start_batch(agent_id: int, body: BatchIn, request: Request, actor: str = Depends(get_actor),
                session: Session = Depends(get_session)):
    rt = request.app.state.harness
    try:
        suites = batch_mod.plan_batch(session, rt, agent_id, body.suite_ids, body.mode)
    except batch_mod.BatchRejected as exc:
        return _err(exc.status, exc.code, exc.message)
    cases = batch_mod.snapshot(suites, body.format_prompts)
    row = HarnessSuiteBatch(agent_id=agent_id, mode=body.mode, suite_ids=list(body.suite_ids),
                            format_prompts=body.format_prompts, status="pending", total=len(cases), created_by=actor)
    session.add(row)
    session.flush()
    audit.record(session, actor=actor, action="batch.start", target_type="agent", target_id=agent_id,
                 details={"batch": row.id, "mode": body.mode, "suites": [s.name for s in suites],
                          "cases": len(cases)})
    session.commit()
    rt.spawn(batch_mod.run_batch(rt, row.id, agent_id, body.mode, cases))
    return batch_mod.batch_out(session, row)


@router.get("")
def list_batches(agent_id: int, limit: int = 20, session: Session = Depends(get_session)):
    repo.get_agent(session, agent_id)
    rows = session.scalars(select(HarnessSuiteBatch).where(HarnessSuiteBatch.agent_id == agent_id)
                           .order_by(HarnessSuiteBatch.id.desc()).limit(limit))
    return [batch_mod.batch_out(session, r) for r in rows]


def _get(session: Session, agent_id: int, batch_id: int) -> HarnessSuiteBatch | None:
    row = session.get(HarnessSuiteBatch, batch_id)
    return row if row is not None and row.agent_id == agent_id else None


@router.get("/{batch_id}")
def get_batch(agent_id: int, batch_id: int, session: Session = Depends(get_session)):
    row = _get(session, agent_id, batch_id)
    if row is None:
        return _err(404, "not_found", f"batch {batch_id} not found")
    return batch_mod.batch_out(session, row, with_cases=True)


@router.post("/{batch_id}/cancel")
def cancel_batch(agent_id: int, batch_id: int, actor: str = Depends(get_actor),
                 session: Session = Depends(get_session)):
    """Stops the batch before its next case; the case in flight finishes."""
    row = _get(session, agent_id, batch_id)
    if row is None:
        return _err(404, "not_found", f"batch {batch_id} not found")
    if row.status not in batch_mod.ACTIVE:
        return _err(409, "not_running", f"batch {batch_id} is {row.status}")
    row.cancel_requested = True
    audit.record(session, actor=actor, action="batch.cancel", target_type="agent", target_id=agent_id,
                 details={"batch": row.id})
    session.commit()
    return batch_mod.batch_out(session, row)
