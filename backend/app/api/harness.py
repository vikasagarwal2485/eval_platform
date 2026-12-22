"""`/api/harness/**` - the config-first agent harness (`add-config-first-agent-harness`, design.md D16).

Specs and validation, hosted-agent registration, revisions and their lifecycle (stage, unstage, promote, rollback,
gates), invocation, the run ledger, connectors, the org baseline and its compliance report, and the audit log.
Control-plane writes record the caller from `X-Actor` (or `unknown`) in the audit log.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import repo
from app.api.deps import get_actor, get_session
from app.control import governance_spec
from app.harness import audit, connectors, gate, governance, org_policy
from app.harness.connectors import ConnectorConflict, ConnectorError, ConnectorIn, ConnectorTarget
from app.harness.governance import GovernanceError
from app.harness.runtime import InvokeRejected
from app.harness.schema_gen import agent_spec_schema
from app.harness.validate import SpecInvalid, validate_document
from app.models import Agent, AgentSpecRevision, AgentTurn, HarnessRun
from app.schemas import EvalConfigIn

router = APIRouter(prefix="/api/harness")


def _err(status: int, code: str, message: str, **extra):
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message, **extra}})


def _invalid(exc: SpecInvalid):
    return _err(422, "invalid_spec", "the spec is not valid", errors=[i.as_dict() for i in exc.issues])


def _gov(exc: GovernanceError):
    extra = {"errors": [i.as_dict() for i in exc.issues]} if exc.issues else {}
    return _err(exc.http_status, exc.code, exc.message, **extra)


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"'{value}' is not a valid ISO-8601 timestamp") from None


# ------------------------------------------------------------------ bodies
class SpecBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec: dict[str, Any] | str = Field(description="The spec, as an object or as YAML/JSON text.")


class RegisterBody(SpecBody):
    eval_config: EvalConfigIn = EvalConfigIn()
    provider_acks: list[str] = []


class RevisionBody(SpecBody):
    note: str | None = Field(default=None, max_length=2000)


class AckBody(BaseModel):
    """Optional body of stage / promote / rollback: providers whose data sharing the caller acknowledges for this
    agent along with the action, exactly like registration's `provider_acks`."""

    model_config = ConfigDict(extra="forbid")

    provider_acks: list[str] = []


class PromoteBody(AckBody):
    gate: bool = False


class InvokeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: str = Field(min_length=1)
    session_id: str | None = Field(default=None, min_length=1, max_length=200)
    reference: str | None = None
    mode: Literal["live", "test"] = "live"
    # add-tiered-model-routing (spec "Test-mode replays can force a tier"): rejected for live invocations.
    force_tier: Literal["low", "medium", "high"] | None = None
    force_difficulty: float | None = Field(default=None, ge=0, le=1)
    # add-classification-aware-model-routing: a caller can make a request stricter, never looser than the agent's own.
    data_classification: Literal["public", "internal", "confidential", "restricted"] | None = None
    # Test console: try another system prompt / skills on the chosen revision. The run is then test traffic (recorded
    # in the run ledger only, never evaluated), even on the active revision.
    system_prompt: str | None = Field(default=None, max_length=20_000)
    skills: list[str] | None = None


class OrgPolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy: dict[str, Any] | str
    accept_impact: bool = False  # add-shared-control-plane D5: raise the external floor despite would-denies


# ------------------------------------------------------------------ shapes
def _hosted_out(session: Session, agent: Agent) -> dict:
    from app.api.agents import _agent_out

    out = _agent_out(agent)
    active = governance._by_status(session, agent.id, "active")
    staged = governance._by_status(session, agent.id, "staged")
    out["active_revision"] = governance.revision_out(active, with_spec=False) if active else None
    out["staged_revision"] = governance.revision_out(staged, with_spec=False) if staged else None
    out["revision_count"] = session.scalar(
        select(func.count()).select_from(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id)
    )
    return out


def _run_out(session: Session, run: HarnessRun, *, detail: bool = False) -> dict:
    out = {
        "id": run.id,
        "agent_id": run.agent_id,
        "revision": run.revision_number,
        "spec_hash": run.spec_hash,
        "traffic": run.traffic,
        "turn_external_id": run.turn_external_id,
        "session_id": run.session_external_id,
        "parent_run_id": run.parent_run_id,
        "depth": run.depth,
        "status": run.status,
        "error": run.error,
        "usage": run.usage,
        "decision_count": len(run.decisions or []),
        "difficulty": run.difficulty,
        "difficulty_source": run.difficulty_source,
        "data_classification": run.data_classification,
        "classification_reasons": run.classification_reasons,
        "tier_choices": run.tier_choices or [],
        "started_at": _iso(run.started_at),
        "ended_at": _iso(run.ended_at),
    }
    if detail:
        turn = session.scalar(
            select(AgentTurn).where(AgentTurn.agent_id == run.agent_id, AgentTurn.external_id == run.turn_external_id)
        )
        children = list(session.scalars(select(HarnessRun).where(HarnessRun.parent_run_id == run.id)))
        agent_names = {i: n for i, n in session.execute(select(Agent.id, Agent.name)).all()}
        out.update(
            input=run.input, reference=run.reference, output=run.output, decisions=run.decisions, spans=run.spans,
            routing_signal=run.routing_signal, route_intent=run.route_intent, route_domain=run.route_domain,
            agent_name=agent_names.get(run.agent_id),
            turn_id=turn.id if turn else None,
            children=[{"id": c.id, "agent_id": c.agent_id, "agent_name": agent_names.get(c.agent_id),
                       "status": c.status} for c in children],
        )
        # add-human-handoff-ledger: the run's hand-offs to a person, with their outcome events
        from app.control.handoff import handoff_view
        from app.models import HumanHandoff

        out["handoffs"] = [handoff_view(session, h) for h in session.scalars(
            select(HumanHandoff).where(HumanHandoff.run_id == run.id).order_by(HumanHandoff.created_at))]
        # a router's run: what the agents it routed to raised, with who raised it and the turns replies became
        from app.control.handoff import handoff_briefs, handoffs_by_run

        out["handoffs_to_person"] = list(handoff_briefs(
            session, handoffs_by_run(session, [run.id]).get(run.id, [])).values())
        # the turns of the run - its own and those of the runs it routed to - shaped as an external run's turns, so
        # the Runs tab shows one card per turn for both runtimes
        from app.core.run_view import hosted_turns

        out["turns"] = hosted_turns(session, run)
        if run.parent_run_id:
            parent = session.get(HarnessRun, run.parent_run_id)
            out["parent"] = (
                {"id": parent.id, "agent_id": parent.agent_id, "agent_name": agent_names.get(parent.agent_id),
                 "status": parent.status} if parent else None
            )
    return out


# ------------------------------------------------------------------ schema and validation
@router.get("/schema/agent-spec.v1.json")
def get_schema():
    return agent_spec_schema()


@router.post("/validate")
def validate(body: SpecBody, session: Session = Depends(get_session)):
    report = validate_document(session, body.spec)
    return report.as_dict()


# ------------------------------------------------------------------ hosted agents
@router.post("/agents", status_code=201)
def register_agent(body: RegisterBody, request: Request, actor: str = Depends(get_actor),
                   session: Session = Depends(get_session)):
    settings = request.app.state.settings
    try:
        result = governance.register_hosted(
            session, body.spec, actor=actor, settings=settings, eval_config=body.eval_config,
            provider_acks=body.provider_acks,
        )
    except SpecInvalid as exc:
        return _invalid(exc)
    except repo.Conflict as exc:
        return _err(409, "conflict", str(exc))
    except repo.AckRequired as exc:
        return _err(422, "ack_required", str(exc), provider=exc.provider)
    except ValueError as exc:
        return _err(422, "invalid_settings", str(exc))
    agent = result["agent"]
    session.commit()
    out = _hosted_out(session, agent)
    out.update(token=result["token"], gateway_sync=result["gateway_sync"],
               gateway_key_mint=result["gateway_key_mint"])
    if result["gate_required"]:
        rt = request.app.state.harness
        rt.spawn(gate.run_gate(rt, agent.id, 1, actor=actor, promote_on_pass=True))
        out["gate"] = {"status": "waiting"}
    return out


@router.get("/agents")
def list_hosted(response: Response, session: Session = Depends(get_session)):
    agents = list(session.scalars(select(Agent).where(Agent.runtime == "hosted").order_by(Agent.name)))
    response.headers["X-Total-Count"] = str(len(agents))
    return [_hosted_out(session, a) for a in agents]


@router.get("/agents/{agent_id}")
def get_hosted(agent_id: int, session: Session = Depends(get_session)):
    try:
        agent = governance.get_hosted_agent(session, agent_id)
    except GovernanceError as exc:
        return _gov(exc)
    return _hosted_out(session, agent)


@router.post("/agents/{agent_id}/rotate-key")
def rotate_key(agent_id: int, request: Request, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    """Explicit credential rotation (spec `gateway-model-sync`): the agent's groups re-synced, then a new scoped key
    with the previous value discarded."""
    try:
        agent = governance.get_hosted_agent(session, agent_id)
    except GovernanceError as exc:
        return _gov(exc)
    out = governance.resync_and_mint(session, agent, request.app.state.settings)
    audit.record(session, actor=actor, action="agent.rotate_key", target_type="agent", target_id=agent.id,
                 details={"status": out["gateway_key_mint"].get("status")})
    return {**out, "agent": _hosted_out(session, agent)}


# ------------------------------------------------------------------ revisions
@router.get("/agents/{agent_id}/revisions")
def list_revisions(agent_id: int, session: Session = Depends(get_session)):
    repo.get_agent(session, agent_id)
    return [governance.revision_out(r, with_spec=False) for r in governance.revisions(session, agent_id)]


@router.get("/agents/{agent_id}/revisions/{number}")
def get_revision(agent_id: int, number: int, session: Session = Depends(get_session)):
    return governance.revision_out(governance.get_revision(session, agent_id, number))


@router.post("/agents/{agent_id}/revisions")
def create_revision(agent_id: int, body: RevisionBody, response: Response, actor: str = Depends(get_actor),
                    session: Session = Depends(get_session)):
    try:
        agent = repo.get_agent(session, agent_id)
        if governance_spec.is_external(agent):  # add-external-agent-policy-specs: a governance spec revision
            rev, created = governance_spec.create_revision(session, agent, body.spec, actor=actor, note=body.note)
        else:
            rev, created = governance.create_revision(session, agent, body.spec, actor=actor, note=body.note)
    except GovernanceError as exc:
        return _gov(exc)
    except SpecInvalid as exc:
        return _invalid(exc)
    response.status_code = 201 if created else 200
    return {**governance.revision_out(rev), "created": created}


def _external_lifecycle(agent, number: int, settings, actor: str, session: Session, op: str,
                        provider_acks: list[str] | None):
    """add-external-agent-policy-specs: an external agent's governance revisions - no evaluation gate."""
    try:
        if op in ("stage", "unstage"):
            fn = governance_spec.stage if op == "stage" else governance_spec.unstage
            kwargs = {"provider_acks": provider_acks} if op == "stage" else {}
            rev, extra = fn(session, agent, number, actor=actor, settings=settings, **kwargs)
            return {**governance.revision_out(rev, with_spec=False), **extra}
        fn = governance_spec.promote if op == "promote" else governance_spec.rollback
        result = fn(session, agent, number, actor=actor, settings=settings, provider_acks=provider_acks)
    except governance_spec.ExternalGovernanceError as exc:
        return _err(exc.http_status, exc.code, exc.message)
    except repo.AckRequired as exc:
        session.rollback()
        return _err(422, "ack_required", str(exc), provider=exc.provider)
    return {"status": "promoted" if op == "promote" else "rolled_back",
            "revision": governance.revision_out(result["revision"], with_spec=False),
            "gateway_sync": result.get("gateway_sync"), "gateway_key_mint": result.get("gateway_key_mint")}


def _lifecycle(agent_id: int, number: int, request: Request, actor: str, session: Session, op: str,
               gate_requested: bool = False, provider_acks: list[str] | None = None):
    settings = request.app.state.settings
    target = repo.get_agent(session, agent_id)
    if governance_spec.is_external(target):
        if gate_requested:
            return _err(422, "gate_not_supported", "an external agent's governance revision is promoted without an "
                        "evaluation gate")
        return _external_lifecycle(target, number, settings, actor, session, op, provider_acks)
    try:
        agent = governance.get_hosted_agent(session, agent_id)
        if op == "stage":
            rev, extra = governance.stage(session, agent, number, actor=actor, settings=settings,
                                          provider_acks=provider_acks)
            return {**governance.revision_out(rev, with_spec=False), **extra}
        if op == "unstage":
            rev, extra = governance.unstage(session, agent, number, actor=actor, settings=settings)
            return {**governance.revision_out(rev, with_spec=False), **extra}
        if op == "promote":
            result = governance.prepare_promotion(session, agent, number, actor=actor, settings=settings,
                                                  gate_requested=gate_requested, provider_acks=provider_acks)
        else:
            result = governance.prepare_rollback(session, agent, number, actor=actor, settings=settings,
                                                 provider_acks=provider_acks)
    except GovernanceError as exc:
        return _gov(exc)
    except repo.AckRequired as exc:
        session.rollback()
        return _err(422, "ack_required", str(exc), provider=exc.provider)
    rev = result["revision"]
    out = {"status": result["status"], "revision": governance.revision_out(rev, with_spec=False),
           "gateway_sync": result.get("gateway_sync"), "gateway_key_mint": result.get("gateway_key_mint")}
    if result["status"] == "gating":
        session.commit()
        rt = request.app.state.harness
        rev.gate_result = {"status": "waiting"}
        session.commit()
        rt.spawn(gate.run_gate(rt, agent_id, number, actor=actor, promote_on_pass=True,
                               action="rollback" if op == "rollback" else "promote"))
        return JSONResponse(status_code=202, content={**out, "revision": governance.revision_out(rev, with_spec=False)})
    return out


@router.post("/agents/{agent_id}/revisions/{number}/stage")
def stage_revision(agent_id: int, number: int, request: Request, body: AckBody | None = None,
                   actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    return _lifecycle(agent_id, number, request, actor, session, "stage",
                      provider_acks=body.provider_acks if body else None)


@router.post("/agents/{agent_id}/revisions/{number}/unstage")
def unstage_revision(agent_id: int, number: int, request: Request, actor: str = Depends(get_actor),
                     session: Session = Depends(get_session)):
    return _lifecycle(agent_id, number, request, actor, session, "unstage")


@router.post("/agents/{agent_id}/revisions/{number}/promote")
def promote_revision(agent_id: int, number: int, request: Request, body: PromoteBody | None = None,
                     actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    return _lifecycle(agent_id, number, request, actor, session, "promote", gate_requested=bool(body and body.gate),
                      provider_acks=body.provider_acks if body else None)


@router.post("/agents/{agent_id}/revisions/{number}/rollback")
def rollback_revision(agent_id: int, number: int, request: Request, body: AckBody | None = None,
                      actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    return _lifecycle(agent_id, number, request, actor, session, "rollback",
                      provider_acks=body.provider_acks if body else None)


class GovernanceSpecBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec: str | dict


@router.post("/agents/{agent_id}/governance-spec/validate")
def validate_governance_spec(agent_id: int, body: GovernanceSpecBody, session: Session = Depends(get_session)):
    """add-external-agent-policy-specs: checks an external agent's governance spec without saving it - every problem,
    and which policies are audit only."""
    agent = repo.get_agent(session, agent_id)
    if not governance_spec.is_external(agent):
        return _err(422, "not_external", f"'{agent.name}' is a hosted agent; its governance is part of its agent spec")
    spec, issues = governance_spec.validate(session, body.spec, declared_models=agent.declared_models or {},
                                            agent_kind=agent.kind)
    return {"ok": spec is not None, "errors": [i.as_dict() for i in issues],
            **(governance_spec.report(spec) if spec is not None else {"audit_only_policies": []})}


@router.get("/agents/{agent_id}/revisions/{number}/gate")
def get_gate(agent_id: int, number: int, session: Session = Depends(get_session)):
    rev = governance.get_revision(session, agent_id, number)
    return {"revision": number, "status": rev.status, "gate": rev.gate_result}


# ------------------------------------------------------------------ invocation
@router.post("/agents/{agent_id}/invoke")
async def invoke(agent_id: int, body: InvokeBody, request: Request):
    rt = request.app.state.harness
    instructions = {k: v for k, v in (("system_prompt", body.system_prompt), ("skills", body.skills)) if v is not None}
    try:
        result = await rt.invoke(agent_id, body.input, session_id=body.session_id, reference=body.reference,
                                 mode=body.mode, force_tier=body.force_tier, force_difficulty=body.force_difficulty,
                                 data_classification=body.data_classification,
                                 traffic="test" if instructions else None, instructions=instructions or None)
    except InvokeRejected as exc:
        return _err(exc.http_status, exc.code, exc.message)
    return result.as_dict()


# ------------------------------------------------------------------ run ledger
@router.get("/agents/{agent_id}/runs")
def list_runs(agent_id: int, response: Response, traffic: str | None = None, status: str | None = None,
              limit: int = 50, offset: int = 0, session: Session = Depends(get_session)):
    repo.get_agent(session, agent_id)
    q = select(HarnessRun).where(HarnessRun.agent_id == agent_id)
    if traffic:
        q = q.where(HarnessRun.traffic == traffic)
    if status:
        q = q.where(HarnessRun.status == status)
    total = session.scalar(select(func.count()).select_from(q.subquery()))
    response.headers["X-Total-Count"] = str(total or 0)
    runs = list(session.scalars(q.order_by(HarnessRun.started_at.desc()).offset(offset).limit(limit)))
    # each row says which turn it answered, where it routed, and whether it ended with a person
    from app.control.handoff import handoff_briefs, handoffs_by_run

    turn_ids = dict(session.execute(select(AgentTurn.external_id, AgentTurn.id).where(
        AgentTurn.agent_id == agent_id, AgentTurn.external_id.in_([r.turn_external_id for r in runs])))
        .all()) if runs else {}
    names = {i: n for i, n in session.execute(select(Agent.id, Agent.name)).all()}
    routed: dict[str, list[str]] = {}
    if runs:
        for parent, child_agent in session.execute(select(HarnessRun.parent_run_id, HarnessRun.agent_id).where(
                HarnessRun.parent_run_id.in_([r.id for r in runs]))):
            routed.setdefault(parent, []).append(names.get(child_agent) or f"agent {child_agent}")
    by_run = handoffs_by_run(session, [r.id for r in runs])
    briefs = handoff_briefs(session, [h for hs in by_run.values() for h in hs])
    from app.core.run_view import hosted_decision_counts

    counts = hosted_decision_counts(session, runs)
    return [{**_run_out(session, r), "turn_id": turn_ids.get(r.turn_external_id), "routed_to": routed.get(r.id, []),
             "handoffs_to_person": [briefs[h.id] for h in by_run.get(r.id, [])],
             "decision_counts": counts.get(r.id, {})} for r in runs]


@router.get("/agents/{agent_id}/runs/{run_id}")
def get_run(agent_id: int, run_id: str, session: Session = Depends(get_session)):
    run = session.get(HarnessRun, run_id)
    if run is None or run.agent_id != agent_id:
        raise repo.NotFound(f"run {run_id} not found for agent {agent_id}")
    return _run_out(session, run, detail=True)


@router.get("/agents/{agent_id}/turns/{turn_id}/run")
def run_for_turn(agent_id: int, turn_id: int, session: Session = Depends(get_session)):
    """The run (and so the revision and spec hash) that produced a hosted agent's turn."""
    turn = repo.get_turn(session, turn_id)
    if turn.agent_id != agent_id:
        raise repo.NotFound(f"turn {turn_id} not found for agent {agent_id}")
    run = session.scalar(
        select(HarnessRun).where(HarnessRun.agent_id == agent_id, HarnessRun.turn_external_id == turn.external_id)
    )
    if run is None:
        raise repo.NotFound(f"turn {turn_id} was not produced by a hosted run")
    return _run_out(session, run, detail=True)


# ------------------------------------------------------------------ connectors
@router.get("/connectors")
def list_connectors(session: Session = Depends(get_session)):
    return [connectors.connector_out(c) for c in connectors.list_all(session)]


@router.post("/connectors", status_code=201)
def create_connector(body: ConnectorIn, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    try:
        return connectors.connector_out(connectors.create(session, body, actor=actor))
    except repo.Conflict as exc:
        return _err(409, "conflict", str(exc))


@router.get("/connectors/{name}")
def get_connector(name: str, session: Session = Depends(get_session)):
    out = connectors.connector_out(connectors.get_or_404(session, name))
    out["used_by"] = connectors.users_of(session, name)
    return out


@router.put("/connectors/{name}")
def update_connector(name: str, body: ConnectorIn, actor: str = Depends(get_actor),
                     session: Session = Depends(get_session)):
    try:
        return connectors.connector_out(connectors.update(session, name, body, actor=actor))
    except ConnectorConflict as exc:
        return _err(409, "conflict", str(exc))


@router.post("/connectors/{name}/enable")
def enable_connector(name: str, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    return connectors.connector_out(connectors.set_enabled(session, name, True, actor=actor))


@router.post("/connectors/{name}/disable")
def disable_connector(name: str, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    return connectors.connector_out(connectors.set_enabled(session, name, False, actor=actor))


@router.delete("/connectors/{name}", status_code=204)
def delete_connector(name: str, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    try:
        connectors.delete(session, name, actor=actor)
    except ConnectorConflict as exc:
        return _err(409, "connector_in_use", str(exc))
    return Response(status_code=204)


@router.get("/connectors/{name}/tools")
async def connector_tools(name: str, request: Request):
    with request.app.state.session_factory() as session:
        target = ConnectorTarget.from_row(connectors.get_or_404(session, name))
    try:
        return {"connector": name, "tools": await connectors.list_tools(target)}
    except ConnectorError as exc:
        return _err(502, "connector_unavailable", str(exc))


# ------------------------------------------------------------------ org baseline
@router.get("/org-policy")
def get_org_policy(session: Session = Depends(get_session)):
    _, row = org_policy.current(session)
    return org_policy.row_out(row)


@router.put("/org-policy")
def put_org_policy(body: OrgPolicyBody, request: Request, actor: str = Depends(get_actor),
                   session: Session = Depends(get_session)):
    import yaml

    doc = body.policy
    if isinstance(doc, str):
        try:
            doc = yaml.safe_load(doc) or {}
        except yaml.YAMLError as exc:
            return _err(422, "invalid_policy", f"not valid YAML or JSON: {exc}")
    # add-shared-control-plane (design.md D5): raising the external-agent floor to `enforce` shows what it would
    # start refusing first - every monitored agent's would-deny decisions this week - unless the impact is accepted
    from app.control.governance import floor_impact
    from app.harness.org_policy import OrgBaseline

    try:
        new_floor = OrgBaseline.model_validate(doc).min_external_enforcement if isinstance(doc, dict) else None
    except ValidationError:
        new_floor = None
    if new_floor is not None:
        impact = floor_impact(session, new_floor, org_policy.current_baseline(session).min_external_enforcement)
        if impact and not body.accept_impact:
            return _err(409, "enforcement_impact",
                        "raising the external-agent floor to 'enforce' would start refusing calls monitored agents "
                        "made this week; review them, or pass accept_impact", impact=impact)
    # add-pii-entity-detection: a `pii` policy naming `person` / `address` is refused when they cannot be detected
    from app.harness.policies.entities import unavailable_policies

    try:
        unavailable = unavailable_policies(OrgBaseline.model_validate(doc).policies) if isinstance(doc, dict) else []
    except ValidationError:
        unavailable = []  # reported by update() below, with every error
    if unavailable:
        return _err(422, "pii_detector_unavailable", unavailable[0][1],
                    errors=[{"path": f"policies.{i}.config.types", "message": m} for i, m in unavailable])
    try:
        row = org_policy.update(session, doc, actor=actor)
    except ValidationError as exc:
        errors = [{"path": ".".join(str(p) for p in e["loc"]), "message": e["msg"]} for e in exc.errors()]
        return _err(422, "invalid_policy", "the org baseline is not valid", errors=errors)
    except org_policy.BaselineInvalid as exc:
        return _err(422, "invalid_policy", "the org baseline is not valid", errors=exc.errors)
    session.flush()
    return {**org_policy.row_out(row),
            "compliance": org_policy.compliance_report(session, request.app.state.settings)}


@router.get("/org-policy/destinations")
def list_destinations(session: Session = Depends(get_session)):
    """add-human-handoff-ledger: the baseline's human hand-off destinations, with each one's token status."""
    from app.control.handoff import token_status

    baseline = org_policy.current_baseline(session)
    tokens = token_status(session)
    dests = baseline.human_handoff.destinations if baseline.human_handoff else []
    return [{**d.model_dump(mode="json"), "token": tokens.get(d.id)} for d in dests]


@router.post("/org-policy/destinations/{destination_id}/rotate-token")
def rotate_destination_token(destination_id: str, actor: str = Depends(get_actor),
                             session: Session = Depends(get_session)):
    """Issues or rotates a destination's outcome-reporting token. Shown once; only its hash is kept."""
    from app.control.handoff import rotate_token

    try:
        raw = rotate_token(session, destination_id, actor=actor)
    except LookupError:
        return _err(404, "not_found", f"no human hand-off destination '{destination_id}' is declared")
    session.commit()
    return {"destination": destination_id, "token": raw, "token_prefix": raw[:8]}


@router.get("/org-policy/compliance")
def get_compliance(request: Request, session: Session = Depends(get_session)):
    return org_policy.compliance_report(session, request.app.state.settings)


# ------------------------------------------------------------------ audit (read-only: no update or delete route exists)
@router.get("/audit")
def list_audit(response: Response, target_type: str | None = None, target_id: str | None = None,
               action: str | None = None, since: str | None = None, until: str | None = None, limit: int = 200,
               offset: int = 0, session: Session = Depends(get_session)):
    events = audit.list_events(session, target_type=target_type, target_id=target_id, action=action,
                               since=_parse_dt(since),
                               until=_parse_dt(until), limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(len(events))
    return [audit.event_out(e) for e in events]
