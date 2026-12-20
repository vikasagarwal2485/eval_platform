"""The control plane's service API (add-shared-control-plane D1, D3, D8, D10).

- `POST /api/control/v1/decide` and `/usage` are called by the gateway's control guard, authenticated with the
  shared `EVAL_CONTROL_TOKEN`: one decision per external model call, and its usage afterwards.
- `POST /api/control/v1/admin/key-metadata` brings every agent's gateway key up to date with its identity.
- `GET /api/control/v1/connectors` and `POST .../connectors/{name}/tools/{tool}` (ingest token): the connector tools
  an external agent may call, and a call to one.
- `GET /api/agents/{id}/control/decisions` (in this module too) lists an agent's decisions for the UI.
"""

from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import repo
from app.api.deps import get_actor, get_session
from app.control import service
from app.core.gateway_sync import update_key_metadata
from app.models import ControlDecision

router = APIRouter()


def _err(status: int, code: str, message: str, **extra):
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message, **extra}})


def require_service(request: Request, authorization: str | None = Header(default=None)) -> None:
    """The gateway guard's shared secret. Unset on the platform = every service call is refused."""
    expected = request.app.state.settings.control_token
    given = (authorization or "").removeprefix("Bearer ").strip()
    if not expected or not given or not hmac.compare_digest(given, expected):
        raise _Unauthorized()


class _Unauthorized(Exception):
    pass


class DecideIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    group: str = Field(min_length=1, max_length=300)
    messages: list[dict] = []
    key_metadata: dict = {}
    key_alias: str | None = None
    headers: dict[str, str] = {}


class UsageIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision_id: int
    tokens: int | None = None
    cost: float | None = None
    model: str | None = None


def _header(h: dict[str, str], name: str) -> str | None:
    value = {k.lower(): v for k, v in h.items()}.get(name)
    return value.strip() if isinstance(value, str) and value.strip() else None


@router.post("/api/control/v1/decide", dependencies=[Depends(require_service)])
def decide(body: DecideIn, request: Request, session: Session = Depends(get_session)):
    meta = body.key_metadata or {}
    agent_id = meta.get("agent_id")
    declared = _header(body.headers, "x-eval-data-classification")
    if declared is not None and declared not in ("public", "internal", "confidential", "restricted"):
        declared = None
    ctx = service.CallContext(
        agent_id=int(agent_id) if isinstance(agent_id, int | str) and str(agent_id).isdigit() else None,
        runtime=meta.get("runtime"), group=body.group, messages=body.messages,
        turn=_header(body.headers, "x-eval-turn-id"), session=_header(body.headers, "x-eval-session-id"),
        declared=declared, route_id=_header(body.headers, "x-eval-route-id"), key_alias=body.key_alias,
        test_grant=_header(body.headers, "x-eval-test-grant"))
    answer = service.decide_external(session, ctx, unmanaged_keys=request.app.state.settings.control_unmanaged_keys)
    return answer.as_dict()


@router.post("/api/control/v1/usage", dependencies=[Depends(require_service)])
def usage(body: UsageIn, session: Session = Depends(get_session)):
    if not service.record_usage(session, body.decision_id, tokens=body.tokens, cost=body.cost, model=body.model):
        return _err(404, "not_found", f"decision {body.decision_id} not found")
    return {"ok": True}


class RouteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=100_000)
    turn_id: str | None = Field(default=None, max_length=200)
    session_id: str | None = Field(default=None, max_length=200)
    data_classification: Literal["public", "internal", "confidential", "restricted"] | None = None


def _agent_from_token(session: Session, authorization: str | None):
    token = (authorization or "").removeprefix("Bearer ").strip()
    return repo.verify_agent_token(session, token) if token else None


@router.post("/api/control/v1/route")
async def route(body: RouteIn, request: Request, authorization: str | None = Header(default=None),
                x_eval_test_grant: str | None = Header(default=None), session: Session = Depends(get_session)):
    """D8: an external router resolves a route from the shared task catalog (authenticated with its ingest token)."""
    from app.control.routing import RouteRejected, route_external

    agent = _agent_from_token(session, authorization)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")
    rt = request.app.state.harness
    try:
        result = await route_external(session, agent, body.text, settings=request.app.state.settings,
                                      turn=body.turn_id, session_id=body.session_id,
                                      declared=body.data_classification, gateway_transport=rt.gateway_transport,
                                      classifier_transport=rt.classifier_transport, test_grant=x_eval_test_grant)
    except RouteRejected as exc:
        return _err(exc.status, exc.code, str(exc))
    return result.as_dict()


class HandoffIn(BaseModel):
    """add-human-handoff-ledger: an external agent's request to hand a conversation to a person. `text` is scanned
    for personal data and discarded - it is never stored."""

    model_config = ConfigDict(extra="forbid")

    destination: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=2000)
    text: str = Field(max_length=200_000)
    summary: str = Field(default="", max_length=8000)
    turn_id: str | None = Field(default=None, max_length=200)
    session_id: str | None = Field(default=None, max_length=200)
    trace_id: str | None = Field(default=None, max_length=32)


@router.post("/api/control/v1/handoff")
def request_handoff(body: HandoffIn, authorization: str | None = Header(default=None),
                    x_eval_test_grant: str | None = Header(default=None), session: Session = Depends(get_session)):
    """The control plane decides an external agent's hand-off to a person (ingest token); the agent delivers it."""
    from app.control.handoff import decide_external

    agent = _agent_from_token(session, authorization)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")
    out = decide_external(session, agent, destination=body.destination, reason=body.reason, text=body.text,
                          summary=body.summary, turn=body.turn_id, session_id=body.session_id,
                          trace_id=body.trace_id, test_grant=x_eval_test_grant)
    session.commit()
    if out.denied:
        detail = {k: v for k, v in out.as_dict().items() if k not in ("text", "code", "reason")}
        return _err(403, out.code or "denied", out.reason, **detail)
    return out.as_dict()


class ReferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_ref: str = Field(min_length=1, max_length=200)


@router.post("/api/control/v1/handoffs/{handoff_id}/reference")
def report_handoff_reference(handoff_id: str, body: ReferenceIn, authorization: str | None = Header(default=None),
                             session: Session = Depends(get_session)):
    """An external agent reports the ticket, case or thread its own delivery produced (only for its own hand-offs)."""
    from app.control.handoff import handoff_out, report_reference

    agent = _agent_from_token(session, authorization)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")
    try:
        h = report_reference(session, agent, handoff_id, body.external_ref)
    except LookupError:
        return _err(404, "not_found", f"hand-off {handoff_id} not found for this agent")
    except ValueError as exc:
        return _err(409, "handoff_denied", str(exc))
    session.commit()
    return handoff_out(h)


@router.get("/api/control/v1/handoffs/{handoff_id}")
def read_handoff_status(handoff_id: str, authorization: str | None = Header(default=None),
                        session: Session = Depends(get_session)):
    """add-human-handoff-ledger (design.md D10): an external agent reads one of its own hand-offs - delivery, events
    and the person's replies - so it can relay a reply through its own channel."""
    from app.control.handoff import handoff_out, replies_out
    from app.models import HumanHandoff

    agent = _agent_from_token(session, authorization)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")
    h = session.get(HumanHandoff, handoff_id)
    if h is None or h.agent_id != agent.id:
        return _err(404, "not_found", f"hand-off {handoff_id} not found for this agent")
    return {**handoff_out(h), "replies": replies_out(session, h)}


class HandoffEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str = Field(min_length=1, max_length=20)
    recipient_category: str | None = None
    types: list[str] = []
    external_ref: str | None = Field(default=None, max_length=200)
    note: str | None = None
    ts: datetime | None = None
    message: str | None = None  # a `replied` event's message for the customer (design.md D10)
    # the run the hand-off was delivered from, as its payload carried it - required on a reply to a hosted hand-off
    run_id: str | None = Field(default=None, max_length=32)


@router.post("/api/control/v1/handoffs/{handoff_id}/events", status_code=201)
def report_handoff_event(handoff_id: str, body: HandoffEventIn, request: Request,
                         authorization: str | None = Header(default=None), session: Session = Depends(get_session)):
    """add-human-handoff-ledger: a destination reports what happened to a hand-off (its own token only). Events are
    append-only - no API edits or deletes one - and carry no conversation content."""
    from app.control.handoff import HandoffConflict, RunMismatch, destination_for_token, event_out, record_event

    destination = destination_for_token(session, (authorization or "").removeprefix("Bearer ").strip())
    if destination is None:
        return _err(401, "unauthorized", "Unknown or missing destination token.")
    try:
        event = record_event(session, handoff_id, destination, type=body.type,
                             recipient_category=body.recipient_category, types=body.types,
                             external_ref=body.external_ref, note=body.note, ts=body.ts, message=body.message,
                             run_id=body.run_id, hub=getattr(request.app.state, "hub", None))
    except HandoffConflict as exc:
        return _err(409, "handoff_denied", str(exc))
    except RunMismatch as exc:
        return _err(409, "run_mismatch", str(exc))
    except LookupError:
        return _err(404, "not_found", f"hand-off {handoff_id} not found")
    except PermissionError:
        return _err(403, "wrong_destination", "this token reports for another destination's hand-offs")
    except ValueError as exc:
        return _err(422, "invalid_event", str(exc))
    session.commit()
    return event_out(event)


class ToolIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arguments: dict = {}
    turn_id: str | None = Field(default=None, max_length=200)


@router.post("/api/control/v1/connectors/{name}/tools/{tool}")
async def call_tool(name: str, tool: str, body: ToolIn, authorization: str | None = Header(default=None),
                    x_eval_test_grant: str | None = Header(default=None),
                    session: Session = Depends(get_session)):
    """D10: an external agent calls a registered connector's tool (authenticated with its ingest token)."""
    from app.control.tools import call_external_tool

    agent = _agent_from_token(session, authorization)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")
    outcome = await call_external_tool(session, agent, name, tool, body.arguments, turn=body.turn_id,
                                       test_grant=x_eval_test_grant)
    if not outcome.ok:
        status = 502 if outcome.code == "tool_error" else 403
        return _err(status, outcome.code or "denied", outcome.reason, decision_id=outcome.decision_id,
                    redactions=outcome.redactions or [])
    return {"result": outcome.result, "decision_id": outcome.decision_id, "decision": outcome.decision,
            "redactions": outcome.redactions or []}


@router.get("/api/control/v1/connectors")
async def list_tools(authorization: str | None = Header(default=None),
                     x_eval_test_grant: str | None = Header(default=None), session: Session = Depends(get_session)):
    """D10: the connector tools an external agent may call, with input schemas (authenticated with its ingest
    token) - what an agent offers its model as function tools."""
    from app.control.tools import list_external_tools

    agent = _agent_from_token(session, authorization)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")
    if (reason := service.inactive_reason(agent)) is not None:
        return _err(403, service.INACTIVE_CODE, reason)
    return {"tools": await list_external_tools(session, agent, test_grant=x_eval_test_grant)}


@router.post("/api/agents/{agent_id}/control/rotate-key")
def rotate_control_key(agent_id: int, request: Request, session: Session = Depends(get_session)):
    """Mints (or re-mints) an external router's platform-held control key (D8)."""
    from app.control.keys import ensure_control_key

    return ensure_control_key(session, repo.get_agent(session, agent_id), request.app.state.settings)


@router.post("/api/control/v1/admin/key-metadata")
def sync_key_metadata(request: Request, session: Session = Depends(get_session)):
    return update_key_metadata(session, request.app.state.settings)


@router.post("/api/control/v1/admin/rotate-evaluator-key")
def rotate_evaluator_key(request: Request, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    """route-live-evaluation-through-gateway D3: replaces the platform evaluator's gateway key (audited; the key itself
    is never returned)."""
    from app.control import evaluator

    try:
        return evaluator.rotate(session, request.app.state.settings, actor=actor)
    except evaluator.EvaluatorUnavailable as exc:
        return _err(409, "gateway_not_configured", str(exc))


def decision_out(row: ControlDecision, handoff=None) -> dict:
    out = {
        "id": row.id, "agent_id": row.agent_id, "runtime": row.runtime, "kind": row.kind,
        "turn_id": row.turn_external_id, "session_id": row.session_external_id, "group": row.group,
        "model": row.model, "provider": row.provider, "decision": row.decision,
        "would_decision": row.would_decision, "mode": row.mode, "code": row.code, "reason": row.reason,
        "classification": row.classification, "reasons": row.reasons, "policies": row.policies,
        "baseline_version": row.baseline_version, "tokens": row.tokens, "cost": row.cost,
        # add-external-agent-policy-specs: the governance revision, and the test grant's outcome
        "governance_revision": row.governance_revision, "test_grant": row.test_grant,
        "ts": row.ts.isoformat() if row.ts else None,
    }
    if row.kind == "handoff":
        # add-human-handoff-ledger: which personal data went where - types and their basis, never values
        out["handoff"] = {
            "id": handoff.id if handoff is not None else None, "destination": row.group, "channel": row.provider,
            "released": [p["type"] for p in row.policies or [] if p.get("released")],
            "withheld": [{"type": p["type"], "by": p.get("withheld_by")} for p in row.policies or []
                         if not p.get("released")],
            "delivery": handoff.delivery if handoff is not None else None,
            "external_ref": handoff.external_ref if handoff is not None else None,
        }
    return out


@router.get("/api/agents/{agent_id}/control/decisions")
def list_decisions(agent_id: int, response: Response, decision: str | None = None,
                   classification: str | None = None, kind: str | None = None, since_days: int | None = None,
                   turn_id: str | None = None, limit: int = 100, offset: int = 0,
                   session: Session = Depends(get_session)):
    repo.get_agent(session, agent_id)
    q = select(ControlDecision).where(ControlDecision.agent_id == agent_id)
    if decision:
        q = q.where((ControlDecision.decision == decision) | (ControlDecision.would_decision == decision))
    if classification:
        q = q.where(ControlDecision.classification == classification)
    if kind:
        q = q.where(ControlDecision.kind == kind)
    if turn_id:
        q = q.where(ControlDecision.turn_external_id == turn_id)
    if since_days:
        q = q.where(ControlDecision.ts >= datetime.now(UTC) - timedelta(days=since_days))
    response.headers["X-Total-Count"] = str(session.scalar(select(func.count()).select_from(q.subquery())) or 0)
    rows = list(session.scalars(
        q.order_by(ControlDecision.ts.desc(), ControlDecision.id.desc()).offset(offset).limit(limit)))
    from app.models import HumanHandoff

    ids = [r.id for r in rows if r.kind == "handoff"]
    handoffs = ({h.decision_id: h for h in session.scalars(select(HumanHandoff).where(HumanHandoff.decision_id.in_(ids)))}
                if ids else {})
    return [decision_out(r, handoffs.get(r.id)) for r in rows]


def install(app) -> None:
    @app.exception_handler(_Unauthorized)
    async def _unauthorized(_request, _exc):
        return _err(401, "unauthorized", "a valid control-plane service token is required")

    app.include_router(router)
