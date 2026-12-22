"""`/api/agents/**` - registry, turns, evaluation and monitoring (specs `agent-registry`, `agent-monitoring`,
`live-evaluation`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app import repo
from app.api.deps import get_actor, get_session
from app.control import governance as control_governance
from app.control import governance_spec
from app.control.keys import ensure_control_key, needs_control_key
from app.core import agent_catalog
from app.core.agent_export import export_rows, to_csv
from app.core.agent_summary import build_agent_summary, list_needs_attention
from app.core.events import agent_channel
from app.core.gateway_sync import effective_declared_models, mint_virtual_key, sync_agent_model_groups
from app.core.playground_spawn import AgentBusy, SpawnError, spawn_agent
from app.core.secrets import encrypt
from app.harness import audit as harness_audit
from app.harness import governance
from app.harness.improvement import turn_view
from app.models import Agent, AgentSpan, AgentTurn, TurnEvaluation, TurnJudgement, utcnow
from app.schemas import (
    AgentCreate,
    AgentSettingsUpdate,
    BulkReevaluateRequest,
    EvaluateTurnRequest,
    PlaygroundEnableIn,
    PlaygroundSpawnIn,
)

router = APIRouter(prefix="/api/agents")


def _err(status: int, code: str, message: str, **extra):
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message, **extra}})


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)


def _iso(dt: datetime | None) -> str | None:
    dt = _aware(dt)
    return dt.isoformat() if dt else None


def _liveness(agent: Agent) -> str:
    if agent.status == "paused":
        return "paused"
    seen = _aware(agent.last_seen_at)
    if seen is None:
        return "offline"
    idle_s = (utcnow() - seen).total_seconds()
    if idle_s < 60:
        return "live"
    if idle_s < 900:
        return "idle"
    return "offline"


def _agent_out(agent: Agent) -> dict:
    return {
        "id": agent.id,
        "name": agent.name,
        "kind": agent.kind,
        "declared_models": agent.declared_models,
        "status": agent.status,
        "liveness": _liveness(agent),
        "token_prefix": agent.token_prefix,
        "eval_config": agent.eval_config,
        "rubric": agent.rubric,
        "provider_acks": sorted((agent.provider_acks or {}).keys()),
        "last_seen_at": _iso(agent.last_seen_at),
        "created_at": _iso(agent.created_at),
        # add-agent-playground: never the encrypted bytes themselves - only whether each credential
        # is configured, mirroring token_prefix's own "enough to confirm, never enough to use" shape.
        "playground_eligible": agent.playground_eligible,
        "flavor": agent.flavor,
        "playground_gateway_key_configured": agent.playground_gateway_key_enc is not None,
        "handoff_agent_names": agent.handoff_agent_names,
        # add-config-first-agent-harness: `external` (run by the user, reporting through ingest) or `hosted` (run by
        # the platform from its active spec revision).
        "runtime": agent.runtime or "external",
        "active_revision_id": agent.active_revision_id,
        # add-shared-control-plane: an external agent's governance settings (None for a hosted agent), and its
        # governance status over the last 7 days (design.md D7)
        "governance": control_governance.out(agent),
        "governance_status": _governance_status(agent),
        # add-external-agent-policy-specs: an external agent's active and staged governance revision numbers
        "governance_revisions": _governance_revisions(agent),
    }


def _governance_revisions(agent: Agent) -> dict | None:
    if (agent.runtime or "external") == "hosted":
        return None
    revs = {r.status: r.number for r in agent.spec_revisions if r.status in ("active", "staged")}
    return {"active": revs.get("active"), "staged": revs.get("staged")}


def _governance_status(agent: Agent) -> dict | None:
    from sqlalchemy.orm import object_session

    from app.control.reconcile import agent_status

    session = object_session(agent)
    return agent_status(session, agent) if session is not None and agent.id is not None else None


def _span_out(s: AgentSpan) -> dict:
    return {
        "id": s.id,
        "kind": s.kind,
        "model": s.model,
        "name": s.name,
        "input": s.input,
        "output": s.output,
        "thinking": s.thinking,
        "error": s.error,
        "started_at": _iso(s.started_at),
        "ended_at": _iso(s.ended_at),
        "latency_ms": s.latency_ms,
        "ttft_ms": s.ttft_ms,
        "prompt_tokens": s.prompt_tokens,
        "completion_tokens": s.completion_tokens,
    }


def _judgement_out(j: TurnJudgement) -> dict:
    return {"judge_model": j.judge_model, "value": j.value, "outcome": j.outcome, "detail": j.detail}


def _evaluation_out(session: Session, ev: TurnEvaluation) -> dict:
    out = {
        "id": ev.id,
        "attempt_no": ev.attempt_no,
        "status": ev.status,
        "skip_reason": ev.skip_reason,
        "evaluators": ev.evaluators,
        "rubric": ev.rubric,
        "value": ev.value,
        "detail": ev.detail,
        "reference_result": ev.reference_result,
        "judgements": [_judgement_out(j) for j in repo.list_turn_judgements(session, ev.id)],
        "created_at": _iso(ev.created_at),
        "finished_at": _iso(ev.finished_at),
    }
    if ev.skip_reason == "no_eligible_evaluator":
        # which model of the turn - and whose step - each evaluator is, so the page can say why
        out["excluded"] = turn_view.evaluator_exclusions(session, ev.turn, ev.evaluators or [])
    return out


def _turn_out(session: Session, turn: AgentTurn, *, detail: bool = False) -> dict:
    out = {
        "id": turn.id,
        "external_id": turn.external_id,
        "session_id": turn.session.external_id if turn.session else None,
        "seq": turn.seq,
        "status": turn.status,
        "author": turn.author or "agent",  # add-human-handoff-ledger D10: `person` for a reply to a hand-off
        "governance": turn.governance,  # add-shared-control-plane D7
        "governance_detail": turn.governance_detail,
        # add-external-agent-policy-specs: test traffic and the governance revision the turn ran under
        "traffic": turn.traffic or "live",
        "governance_revision": turn.governance_revision,
        "input": turn.input,
        "output": turn.output,
        "thinking": turn.thinking,
        "reference": turn.reference,
        "system_prompt": turn.system_prompt,
        "error": turn.error,
        "models": turn.models,
        "models_unknown": turn.models_unknown,
        "truncated": turn.truncated,
        "latency_ms": turn.latency_ms,
        "prompt_tokens": turn.prompt_tokens,
        "completion_tokens": turn.completion_tokens,
        "cost": turn.cost,
        "trace_id": turn.trace_id,
        "started_at": _iso(turn.started_at),
        "ended_at": _iso(turn.ended_at),
    }
    if detail:
        out["spans"] = [_span_out(s) for s in turn.spans]
        evals = repo.list_turn_evaluations(session, turn.id)
        out["evaluations"] = [_evaluation_out(session, e) for e in evals]
        out["latest_evaluation"] = out["evaluations"][-1] if out["evaluations"] else None
        # add-classifier-improvement-loop: a router turn's routing decision, as the loop's labeller checked it
        out["routing_check"] = turn_view.routing_check(session, turn)
        # add-human-handoff-ledger: the turn's hand-offs to a person (types and ids, never values), their outcome
        # events, and their own evaluations - kept apart from the answer's
        from app.control.handoff import handoff_briefs, handoff_view, handoffs_by_turn, handoffs_for_turn

        own = handoffs_for_turn(session, turn)
        out["handoffs"] = [handoff_view(session, h) for h in own]
        # a router's turn: the hand-offs raised by an agent it routed to - stored against that agent's turn, shown
        # here too so the customer's conversation says where it went
        routed = [h for h in handoffs_by_turn(session, turn.agent_id, [turn.external_id]).get(turn.external_id, [])
                  if h.id not in {o.id for o in own}]
        briefs = handoff_briefs(session, own + routed)
        out["routed_handoffs"] = [{**handoff_view(session, h), "raised_by": briefs[h.id]} for h in routed]
        out["handoffs_to_person"] = [briefs[h.id] for h in own + routed]
        out["handoff_evaluations"] = [_evaluation_out(session, e)
                                      for e in repo.list_turn_evaluations(session, turn.id, "handoff")]
    else:
        latest = repo.latest_turn_evaluation(session, turn.id)
        out["latest_evaluation"] = {"status": latest.status, "value": latest.value} if latest else None
    return out


def _get_owned_turn(session: Session, agent_id: int, turn_id: int) -> AgentTurn:
    turn = repo.get_turn(session, turn_id)
    if turn.agent_id != agent_id:
        raise repo.NotFound(f"turn {turn_id} not found for agent {agent_id}")
    return turn


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"'{value}' is not a valid ISO-8601 timestamp") from None


# ------------------------------------------------------------------ registry (spec agent-registry)
@router.post("", status_code=201)
def create_agent(body: AgentCreate, request: Request, actor: str = Depends(get_actor),
                 session: Session = Depends(get_session)):
    governance = {f: getattr(body, f) for f in control_governance.FIELDS}
    try:
        # validated before anything is written, so a refusal leaves no half-registered agent behind
        control_governance.validate(session, governance, declared_models=body.declared_models)
        repo.check_provider_acks(session, control_governance.fallback_refs(governance),
                                 repo.merge_acks({}, body.provider_acks))
    except control_governance.GovernanceInvalid as exc:
        return _err(422, exc.code, str(exc))
    except repo.AckRequired as exc:
        return _err(422, "ack_required", str(exc), provider=exc.provider)
    try:
        agent, token = repo.create_agent(
            session,
            name=body.name,
            kind=body.kind,
            declared_models=body.declared_models,
            eval_config=body.eval_config,
            rubric=[c.model_dump() for c in body.rubric] if body.rubric else None,
            provider_acks=body.provider_acks,
            handoff_agent_names=body.handoff_agent_names,
        )
    except repo.Conflict as exc:
        raise HTTPException(409, str(exc)) from None
    except repo.AckRequired as exc:
        return _err(422, "ack_required", str(exc), provider=exc.provider)
    except ValueError as exc:
        return _err(422, "invalid_settings", str(exc))
    control_governance.apply(session, agent, governance, actor=actor, created=True)
    # add-external-agent-policy-specs: registration's governance becomes the agent's active governance revision 1
    governance_spec.create_active(session, agent, governance_spec.from_values(governance), actor=actor,
                                  note="registration")
    out = _agent_out(agent)
    out["token"] = token  # shown once
    # Keeps the gateway's per-agent model groups matching the registry (add-gateway-model-sync) - never raises,
    # never blocks the agent from being created even when the gateway is unreachable or unconfigured.
    out["gateway_sync"] = sync_agent_model_groups(session, agent, request.app.state.settings)
    if needs_control_key(agent):  # add-shared-control-plane D8: catalog routing on the router's behalf
        out["control_key_mint"] = ensure_control_key(session, agent, request.app.state.settings)
    return out


@router.get("")
def list_agents(response: Response, limit: int = 50, offset: int = 0, session: Session = Depends(get_session)):
    # `X-Total-Count` (add-uplift-frontend-ux) - see runs.list_runs for the rationale.
    response.headers["X-Total-Count"] = str(repo.count_agents(session))
    return [_agent_out(a) for a in repo.list_agents(session, limit=limit, offset=offset)]


# ------------------------------------------------------------------ agent flavor catalog (add-agent-playground)
# Registered before "/{agent_id}" so "/catalog" is matched as this literal route, not as an agent_id value.
@router.get("/catalog")
def list_agent_catalog():
    return [
        {
            "id": f.id,
            "kind": f.kind,
            "description": f.description,
            "task_slots": f.task_slots,
            "accepts": f.accepts,
        }
        for f in agent_catalog.load_catalog().values()
    ]


@router.get("/{agent_id}")
def get_agent(agent_id: int, session: Session = Depends(get_session)):
    return _agent_out(repo.get_agent(session, agent_id))


@router.patch("/{agent_id}")
def update_agent(agent_id: int, body: AgentSettingsUpdate, request: Request, actor: str = Depends(get_actor),
                 session: Session = Depends(get_session)):
    current = repo.get_agent(session, agent_id)
    governance = {f: getattr(body, f) for f in control_governance.FIELDS if getattr(body, f) is not None}
    if governance and (current.runtime or "external") == "hosted":
        return _err(422, "managed_by_spec", f"{', '.join(governance)} of a hosted agent come from its active spec "
                    "revision (governance and models); create, stage and promote a new revision instead")
    if governance:
        # add-external-agent-policy-specs: an external agent's governance is its versioned governance spec
        return _err(409, "governance_in_spec", f"{', '.join(governance)} of an external agent are changed through its "
                    f"governance spec: create, stage and promote a revision (POST /api/harness/agents/{agent_id}/"
                    "revisions)")
    if (current.runtime or "external") == "hosted":
        # add-config-first-agent-harness (design.md D5): a hosted agent's declared models, hand-off targets and kind
        # come from its active spec revision; they change only by promoting or rolling back a revision.
        # An unchanged value (a settings form re-sending what it was given) is not a change: it is dropped from the
        # update rather than rejected, so evaluation settings can be saved from the same form.
        sent = body.model_dump(mode="json", include={"declared_models", "handoff_agent_names"}, exclude_none=True)
        managed = []
        for f, value in sent.items():
            if value == (getattr(current, f) or type(value)()):
                setattr(body, f, None)
            else:
                managed.append(f)
        if body.kind is not None and body.kind != current.kind:
            managed.append("kind")
        if managed:
            return _err(
                422,
                "managed_by_spec",
                f"{', '.join(managed)} of a hosted agent come from its active spec revision; create, stage and "
                "promote a new revision instead",
            )
    previous_declared_models = effective_declared_models(current)  # incl. external policy fallbacks
    try:
        agent = repo.update_agent_settings(session, agent_id, body)
    except repo.AckRequired as exc:
        return _err(422, "ack_required", str(exc), provider=exc.provider)
    except ValueError as exc:
        return _err(422, "invalid_settings", str(exc))
    out = _agent_out(agent)
    if body.declared_models is not None:
        # Only re-sync when this update actually touched declared_models (or the policy fallbacks) - every other settings field (sample
        # rate, rubric, ...) has nothing for the gateway to know about.
        settings = request.app.state.settings
        out["gateway_sync"] = sync_agent_model_groups(
            session, agent, settings, previous_declared_models=previous_declared_models
        )
        if agent.playground_eligible and settings.playground_secret_key:
            # A declared-model change can change which gateway groups this agent has (add/remove/rename a
            # task) - re-mint the stored virtual key so it always matches the agent's *current* groups,
            # never a stale scope from before this change (spec gateway-model-sync: "A changed declared
            # model re-mints the key before the next spawn is accepted").
            mint_result = mint_virtual_key(session, agent, settings)
            if mint_result.key:
                repo.set_playground_credentials(
                    session, agent_id, gateway_key_enc=encrypt(mint_result.key, secret_key=settings.playground_secret_key)
                )
            out["gateway_key_mint"] = mint_result.as_dict()
        if needs_control_key(agent):  # its groups changed, so the control key's scope must follow
            out["control_key_mint"] = ensure_control_key(session, agent, settings)
    return out


def _audit_hosted(session: Session, agent: Agent, action: str, actor: str) -> None:
    """Hosted agents' lifecycle changes are audited (spec `agent-harness-governance`); external agents' are not."""
    if (agent.runtime or "external") == "hosted":
        harness_audit.record(session, actor=actor, action=action, target_type="agent", target_id=agent.id,
                             details={"name": agent.name})


def _inactive(agent: Agent):
    """An inactive (paused) agent runs nothing - no Test console run and no spawn - until it is activated again."""
    from app.control.service import INACTIVE_CODE, inactive_reason

    reason = inactive_reason(agent)
    return _err(409, INACTIVE_CODE, reason) if reason is not None else None


@router.post("/{agent_id}/pause")
def pause_agent(agent_id: int, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    # For a hosted agent this is its kill switch: further invocations and hand-offs to it are rejected.
    agent = repo.set_agent_status(session, agent_id, "paused")
    _audit_hosted(session, agent, "agent.pause", actor)
    return _agent_out(agent)


@router.post("/{agent_id}/resume")
def resume_agent(agent_id: int, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    agent = repo.set_agent_status(session, agent_id, "active")
    _audit_hosted(session, agent, "agent.resume", actor)
    return _agent_out(agent)


@router.post("/{agent_id}/rotate-token")
def rotate_token(agent_id: int, session: Session = Depends(get_session)):
    agent, token = repo.rotate_agent_token(session, agent_id)
    out = _agent_out(agent)
    out["token"] = token
    return out


@router.delete("/{agent_id}", status_code=204)
def delete_agent(agent_id: int, request: Request, actor: str = Depends(get_actor), session: Session = Depends(get_session)):
    agent = repo.get_agent(session, agent_id)
    if (agent.runtime or "external") == "hosted":
        # add-config-first-agent-harness: blocked while another hosted router hands off to it; removes its gateway
        # groups (primary and candidate); the cascade removes its revisions and runs.
        try:
            governance.delete_hosted(session, agent, actor=actor, settings=request.app.state.settings)
        except governance.GovernanceError as exc:
            return _err(exc.http_status, exc.code, exc.message)
        return Response(status_code=204)
    repo.delete_agent(session, agent_id)
    return Response(status_code=204)


# ------------------------------------------------------------------ playground eligibility (spec agent-playground)
def _mint_and_store_playground_credentials(
    session: Session, agent: Agent, raw_token: str, settings
) -> dict:
    """Encrypts `raw_token`, mints a gateway virtual key scoped to `agent`'s current groups, encrypts
    it too when minting succeeded, and persists whatever was obtained - shared by enable/rotate
    below. Returns the mint attempt's own result (as a dict) for the caller's response; a mint
    failure never blocks the enable/rotate request itself (spec: 'a minting failure is reported, not
    silently swallowed' - reported, not fatal, mirroring `sync_agent_model_groups`'s own
    never-blocks convention)."""
    token_enc = encrypt(raw_token, secret_key=settings.playground_secret_key)
    mint_result = mint_virtual_key(session, agent, settings)
    key_enc = encrypt(mint_result.key, secret_key=settings.playground_secret_key) if mint_result.key else None
    repo.set_playground_credentials(session, agent.id, ingest_token_enc=token_enc, gateway_key_enc=key_enc)
    return mint_result.as_dict()


@router.post("/{agent_id}/playground/enable")
def enable_playground(
    agent_id: int, body: PlaygroundEnableIn, request: Request, session: Session = Depends(get_session)
):
    settings = request.app.state.settings
    agent = repo.get_agent(session, agent_id)
    if (agent.runtime or "external") == "hosted":
        return _err(
            422,
            "hosted_agent",
            "A hosted agent has no script to spawn; use its Harness test console (POST /api/harness/agents/"
            f"{agent_id}/invoke) instead.",
        )
    flavor = agent_catalog.get_flavor(body.flavor)
    if flavor is None:
        return _err(422, "unknown_flavor", f"No catalog flavor named '{body.flavor}' exists.")
    if flavor.kind != agent.kind:
        return _err(
            422,
            "flavor_kind_mismatch",
            f"Flavor '{body.flavor}' is kind '{flavor.kind}', but this agent is kind '{agent.kind}'.",
        )
    if not settings.playground_secret_key:
        return _err(
            422,
            "playground_secrets_disabled",
            "EVAL_SECRET_KEY is not configured; playground credential storage is off.",
        )

    agent, raw_token = repo.enable_agent_playground(session, agent_id, flavor=body.flavor)
    mint_status = _mint_and_store_playground_credentials(session, agent, raw_token, settings)
    out = _agent_out(repo.get_agent(session, agent_id))
    out["token"] = raw_token  # shown once, exactly like registration/rotation
    out["gateway_key_mint"] = mint_status
    return out


@router.post("/{agent_id}/playground/disable")
def disable_playground(agent_id: int, session: Session = Depends(get_session)):
    return _agent_out(repo.disable_agent_playground(session, agent_id))


@router.post("/{agent_id}/playground/rotate")
def rotate_playground_credentials(agent_id: int, request: Request, session: Session = Depends(get_session)):
    settings = request.app.state.settings
    agent = repo.get_agent(session, agent_id)
    if not agent.playground_eligible:
        return _err(409, "not_playground_eligible", "This agent is not playground-eligible.")
    if not settings.playground_secret_key:
        return _err(
            422,
            "playground_secrets_disabled",
            "EVAL_SECRET_KEY is not configured; playground credential storage is off.",
        )

    agent, raw_token = repo.enable_agent_playground(session, agent_id, flavor=agent.flavor)
    mint_status = _mint_and_store_playground_credentials(session, agent, raw_token, settings)
    out = _agent_out(repo.get_agent(session, agent_id))
    out["token"] = raw_token
    out["gateway_key_mint"] = mint_status
    return out


class TestRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: str = Field(min_length=1, max_length=20_000)
    revision: Literal["live", "staged"] = "live"
    # passed to the script as `--system-prompt` / `--skill` (the flags the Playground used to send)
    system_prompt: str | None = Field(default=None, max_length=20_000)
    skills: list[str] = []


@router.post("/{agent_id}/test-runs")
async def create_test_run(agent_id: int, body: TestRunIn, request: Request, actor: str = Depends(get_actor),
                          session: Session = Depends(get_session)):
    """add-external-agent-policy-specs (D4, D9): the Test console for an external agent - spawns its real script with
    `input` under a platform-issued grant, against its active revision (`live`) or its staged one. The grant expires
    with the spawn and is revoked when it returns; the turn is test traffic, never evaluated.

    add-external-test-run-ledger: the run is recorded (`running`) before the spawn and completed when it returns; a
    router's run also issues one grant per hand-off target, so its children's turns are test traffic in the same
    run. Its turns are the turns reported under its grants."""
    from app.core import agent_catalog, test_runs
    from app.core.playground_spawn import handoff_targets, is_busy, spawn_timeout
    from app.models import AgentSpecRevision

    settings = request.app.state.settings
    agent = repo.get_agent(session, agent_id)
    if (agent.runtime or "external") == "hosted":
        return _err(422, "not_external", "a hosted agent is tested through POST /api/harness/agents/{id}/invoke")
    if (inactive := _inactive(agent)) is not None:
        return inactive
    if not agent.playground_eligible:
        return _err(422, "not_playground_eligible", f"agent '{agent.name}' cannot be spawned: enable its Playground "
                    "first (the Test console runs its real script)")
    revision_id, number = None, None
    if body.revision == "staged":
        staged = session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id,
                                                                AgentSpecRevision.status == "staged"))
        if staged is None:
            return _err(409, "no_staged_revision", f"agent '{agent.name}' has no staged governance revision")
        revision_id, number = staged.id, staged.number
    else:
        number = governance_spec.resolve(session, agent).revision
    unknown = [n for n in body.skills if repo.get_skill_by_name(session, n) is None]
    if unknown:
        return _err(422, "unknown_skill", f"no skill named {', '.join(repr(n) for n in unknown)} exists")
    if is_busy(agent.id):
        return _err(409, "agent_busy", f"agent '{agent.name}' already has a spawn in progress")
    targets: dict = {}
    flavor = agent_catalog.get_flavor(agent.flavor or "")
    if flavor is not None and flavor.kind == "router":
        try:
            targets = handoff_targets(session, agent, flavor)
        except SpawnError as exc:
            return _err(422, "spawn_failed", str(exc))
    system_prompt = (body.system_prompt or "").strip() or None
    # D9: like a hosted agent's console, a run of the live revision as the agent itself would run is a real live turn
    # (live feed, evaluated, counted); a staged run or one with its own system prompt or skills is test traffic
    traffic = "live" if body.revision == "live" and system_prompt is None and not body.skills else "test"
    started = test_runs.start(session, agent, actor=actor, requested_revision=body.revision, revision_id=revision_id,
                              governance_revision=number, input=body.input, system_prompt=system_prompt,
                              skills=body.skills, ttl_s=spawn_timeout(agent) + 30, handoff_targets=targets,
                              traffic=traffic)
    run_id = started.run.id
    session.commit()  # the spawned process checks its grants through its own requests
    outcome: dict = {"status": "error", "stderr": "the test run was interrupted"}
    try:
        result = await spawn_agent(session, agent, settings, system_prompt=system_prompt, skills=body.skills,
                                   task=body.input, extra_env=started.env)
        outcome = {"status": result.status, "returncode": result.returncode, "stderr": result.stderr}
    except AgentBusy as exc:  # lost a race with another spawn: nothing ran, so nothing is kept
        session.rollback()
        test_runs.discard(session, run_id)
        session.commit()
        outcome = {}
        return _err(409, "agent_busy", str(exc))
    except SpawnError as exc:
        outcome = {"status": "spawn_failed", "stderr": str(exc)}
        return _err(422, "spawn_failed", str(exc), run_id=run_id)
    finally:
        if outcome:
            session.rollback()
            test_runs.finish(session, run_id, **outcome)
            session.commit()
    out = {"status": result.status, "revision": body.revision, "governance_revision": number, "run_id": run_id,
           "traffic": traffic,
           "turn_ids": test_runs.own_turn_ids(session, run_id, agent.id)}
    if result.returncode is not None:
        out["returncode"] = result.returncode
    if result.stderr:
        out["stderr"] = result.stderr
    return out


@router.get("/{agent_id}/test-runs")
def list_test_runs(agent_id: int, response: Response, status: str | None = None, traffic: str | None = None,
                   limit: int = 50, offset: int = 0, session: Session = Depends(get_session)):
    """add-external-test-run-ledger (D4, D6): an external agent's Test console runs, newest first, each with a summary
    over its turns (model and tool calls, tokens, decision counts by outcome)."""
    from app.core import test_runs
    from app.models import ExternalTestRun

    repo.get_agent(session, agent_id)
    limit = max(1, min(limit, 100))
    # its own runs, and runs another agent started that routed to it - as a hosted agent's ledger lists the runs
    # routed to it
    routed_in = _routed_in_runs(agent_id)
    q = select(ExternalTestRun).where(or_(ExternalTestRun.agent_id == agent_id, ExternalTestRun.id.in_(routed_in)))
    if status:
        q = q.where(ExternalTestRun.status == status)
    if traffic:
        q = q.where(ExternalTestRun.traffic == traffic)
    total = session.scalar(select(func.count()).select_from(q.subquery()))
    rows = list(session.scalars(q.order_by(ExternalTestRun.started_at.desc(), ExternalTestRun.id)
                                .limit(limit).offset(max(0, offset))))
    response.headers["X-Total-Count"] = str(total or 0)
    return test_runs.summaries(session, rows, viewer=agent_id)


def _routed_in_runs(agent_id: int):
    """The ids of the Test console runs another agent started in which this agent answered a turn: a router grants
    every target it might route to, so a grant alone does not mean the run came here - a turn under it does."""
    from app.models import AgentTurn, ControlTestGrant

    return (select(ControlTestGrant.test_run_id)
            .join(AgentTurn, AgentTurn.test_grant_id == ControlTestGrant.id)
            .where(ControlTestGrant.agent_id == agent_id, AgentTurn.agent_id == agent_id,
                   ControlTestGrant.test_run_id.is_not(None)))


@router.get("/{agent_id}/test-runs/{run_id}")
def get_test_run(agent_id: int, run_id: str, session: Session = Depends(get_session)):
    """One Test console run with each of its turns - the agent's own and its hand-off children's."""
    from app.core import test_runs
    from app.models import ControlTestGrant, ExternalTestRun

    repo.get_agent(session, agent_id)
    run = session.get(ExternalTestRun, run_id)
    routed_here = run is not None and run.agent_id != agent_id and session.scalar(
        _routed_in_runs(agent_id).where(ControlTestGrant.test_run_id == run.id).limit(1)) is not None
    if run is None or (run.agent_id != agent_id and not routed_here):
        return _err(404, "not_found", f"test run '{run_id}' not found for agent {agent_id}")
    return {**test_runs.detail(session, run, viewer=agent_id),
            "routed_from": test_runs.routed_from(session, run, agent_id)}


@router.post("/{agent_id}/playground/spawn")
async def spawn_playground_agent(
    agent_id: int, body: PlaygroundSpawnIn, request: Request, session: Session = Depends(get_session)
):
    """Launches this agent's real catalog script as a one-shot subprocess (spec `agent-playground`:
    'Spawning runs the agent's actual catalog script as a one-shot process'). The resulting turn
    reaches the platform through the ordinary ingest path, exactly like a terminal-run instance -
    this response describes only whether the *process* itself ran, not that turn's content; watch
    this agent's existing live-event feed or conversation history for that."""
    settings = request.app.state.settings
    agent = repo.get_agent(session, agent_id)
    if (inactive := _inactive(agent)) is not None:
        return inactive
    try:
        result = await spawn_agent(
            session, agent, settings, system_prompt=body.system_prompt, skills=body.skills, task=body.task
        )
    except AgentBusy as exc:
        return _err(409, "agent_busy", str(exc))
    except SpawnError as exc:
        return _err(422, "spawn_failed", str(exc))
    out = {"status": result.status}
    if result.returncode is not None:
        out["returncode"] = result.returncode
    if result.stderr:
        out["stderr"] = result.stderr
    return out


# ------------------------------------------------------------------ turns and conversations (spec agent-monitoring)
@router.get("/{agent_id}/turns")
def list_turns(
    agent_id: int,
    session_id: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    traffic: Literal["live", "test"] = "live",
    session: Session = Depends(get_session),
):
    repo.get_agent(session, agent_id)
    # add-external-agent-policy-specs: Test console turns are listed only with `traffic=test`
    turns = repo.list_turns(
        session, agent_id, session_external_id=session_id, status=status, limit=limit, offset=offset, traffic=traffic
    )
    # add-classifier-improvement-loop: whether each routed turn's routing decision was checked, so the list can tell
    # a turn judged only on its routing ("partially evaluated") from one not judged at all
    routing = turn_view.routing_summaries(session, agent_id, [t.external_id for t in turns])
    # add-human-handoff-ledger: which turns ended with a person - raised by this agent or by one it routed to
    from app.control.handoff import handoff_briefs, handoffs_by_turn

    by_turn = handoffs_by_turn(session, agent_id, [t.external_id for t in turns])
    briefs = handoff_briefs(session, [h for hs in by_turn.values() for h in hs])
    return [{**_turn_out(session, t), "routing": routing.get(t.external_id),
             "handoffs_to_person": [briefs[h.id] for h in by_turn.get(t.external_id, [])]} for t in turns]


@router.get("/{agent_id}/turns/{turn_id}")
def get_turn(agent_id: int, turn_id: int, session: Session = Depends(get_session)):
    turn = _get_owned_turn(session, agent_id, turn_id)
    return _turn_out(session, turn, detail=True)


@router.get("/{agent_id}/turns/{turn_id}/control")
def get_turn_control(agent_id: int, turn_id: int, session: Session = Depends(get_session)):
    """An external turn's governance: revision, traffic, Test console run, usage and every control-plane decision."""
    from app.core import test_runs

    turn = _get_owned_turn(session, agent_id, turn_id)
    return test_runs.turn_control(session, turn)


# ------------------------------------------------------------------ evaluation (spec live-evaluation)
@router.post("/{agent_id}/turns/{turn_id}/evaluate", status_code=202)
def evaluate_turn(agent_id: int, turn_id: int, body: EvaluateTurnRequest, session: Session = Depends(get_session)):
    turn = _get_owned_turn(session, agent_id, turn_id)
    if turn.status != "ok":
        return _err(422, "turn_not_evaluable", "Only a successfully finished turn can be evaluated.")
    if turn.author == "person":  # add-human-handoff-ledger D10
        return _err(422, "turn_not_evaluable", "A person's reply to a hand-off is not an agent answer.")
    ev = repo.reevaluate_turn(
        session, turn, evaluators=body.evaluators, rubric=[c.model_dump() for c in body.rubric] if body.rubric else None
    )
    return _evaluation_out(session, ev)


@router.post("/{agent_id}/reevaluate", status_code=202)
def reevaluate_bulk(agent_id: int, body: BulkReevaluateRequest, session: Session = Depends(get_session)):
    agent = repo.get_agent(session, agent_id)
    queued = repo.reevaluate_agent_turns(
        session,
        agent,
        below_score=body.below_score,
        since=_parse_dt(body.since),
        until=_parse_dt(body.until),
        evaluators=body.evaluators,
    )
    return {"queued": len(queued)}


# ------------------------------------------------------------------ monitoring (spec agent-monitoring)
@router.get("/{agent_id}/handoffs")
def list_agent_handoffs(agent_id: int, traffic: Literal["live", "test"] = "live", limit: int = 50,
                        session: Session = Depends(get_session)):
    """add-human-handoff-ledger: the hand-offs this agent raised - waiting for a person first."""
    from app.control.handoff import agent_handoffs

    repo.get_agent(session, agent_id)
    return agent_handoffs(session, agent_id, traffic=traffic, limit=limit)


@router.get("/{agent_id}/summary")
def agent_summary(agent_id: int, window: str = "24h", tier: Literal["low", "medium", "high"] | None = None,
                  session: Session = Depends(get_session)):
    agent = repo.get_agent(session, agent_id)
    # add-tiered-model-routing (task 8.4): `tier` narrows a hosted agent's figures to turns that used that tier.
    return build_agent_summary(session, agent, window=window, tier=tier)


@router.get("/{agent_id}/attention")
def agent_attention(agent_id: int, window: str = "24h", limit: int = 20, session: Session = Depends(get_session)):
    agent = repo.get_agent(session, agent_id)
    return list_needs_attention(session, agent, window=window, limit=limit)


@router.get("/{agent_id}/events")
async def agent_events(agent_id: int, request: Request, after: int = 0):
    """Server-Sent Events, open-ended (no terminal event - see EventHub.subscribe_open)."""
    hub = request.app.state.hub
    with request.app.state.session_factory() as session:
        agent = repo.get_agent(session, agent_id)
        state = {"status": agent.status, "liveness": _liveness(agent)}
    try:
        after = max(after, int(request.headers.get("last-event-id", 0)))
    except ValueError:
        pass

    async def stream():
        yield f"event: state\ndata: {json.dumps(state)}\n\n"
        async for ev in hub.subscribe_open(agent_channel(agent_id), after):
            yield f"id: {ev.id}\nevent: {ev.type}\ndata: {json.dumps(ev.data)}\n\n"

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@router.get("/{agent_id}/export")
def export_agent(
    agent_id: int,
    format: str = "csv",
    since: str | None = None,
    until: str | None = None,
    session: Session = Depends(get_session),
):
    if format not in ("csv", "json"):
        raise HTTPException(422, "format must be csv or json")
    agent = repo.get_agent(session, agent_id)
    rows = export_rows(session, agent, since=_parse_dt(since), until=_parse_dt(until))
    fname = f"agent-{agent.id}.{format}"
    headers = {"Content-Disposition": f'attachment; filename="{fname}"'}
    if format == "csv":
        return Response(to_csv(rows), media_type="text/csv", headers=headers)
    return Response(
        json.dumps({"agent": agent.name, "turns": rows}, indent=2), media_type="application/json", headers=headers
    )
