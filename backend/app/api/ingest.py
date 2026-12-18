"""POST /api/ingest/v1/events - the versioned event batch endpoint agents stream into (spec `trace-ingestion`).

Never calls a model: it validates, stores, optionally queues an evaluation row (sampling only - the actual
evaluation runs later in the `EvaluationWorker`), and returns. See design D1/D2.

Also GET /api/ingest/v1/whoami (spec `agent-registry`, "An agent can discover its own registration",
`add-agent-self-discovery`) - lets an agent read back its own registration using the same ingest token, so it
can derive its own gateway model group names without an operator passing them by hand.

Also GET /api/ingest/v1/skills/{name} (spec `skills-registry`, "A skill is attachable to a single live
agent invocation", `add-agent-playground`) - lets an agent fetch one skill's current instructions by name,
using the same ingest token, for a script's `--skill` flag to prepend to its system prompt. Creates or
modifies no run/suite/case record - this is a read of the same stored skill content a benchmark run would
attach, not a run of any kind.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import repo
from app.api.deps import get_session
from app.core.gateway_sync import agent_slug, custom_kind_endpoint, model_group_name
from app.core.ingest_apply import apply_ingest_events
from app.schemas import declared_model_ref
from app.traces.schemas import UnsupportedSchemaVersion

router = APIRouter(prefix="/api/ingest")


def _err(status: int, code: str, message: str, **extra):
    return JSONResponse(status_code=status, content={"detail": {"code": code, "message": message, **extra}})


def _bearer_token(authorization: str | None) -> str | None:
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    return authorization[7:].strip() or None


@router.get("/v1/whoami")
async def whoami(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
):
    """Lets a registered agent read back its own name, kind, declared models, and the gateway model group name
    computed for each declared task type - authenticated by the same ingest token `POST /v1/events` uses.
    Unlike that endpoint, a paused agent is NOT rejected here (spec `agent-registry`, "A paused agent can still
    discover itself" - pausing blocks sending live traffic, not asking "what groups do you think you're using?").
    The response never includes the ingest token, a gateway credential, or any provider secret - only what's
    needed to derive gateway group names (`add-agent-self-discovery`)."""
    token = _bearer_token(authorization)
    agent = repo.verify_agent_token(session, token)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")

    slug = agent_slug(agent.name)
    declared_models = agent.declared_models or {}
    gateway_model_groups: dict[str, str] = {}
    custom_model_endpoints: dict[str, dict] = {}
    for task_type, entry in declared_models.items():
        # A task whose declared model resolves to a `custom`-kind provider (`add-custom-model-provider-kind`)
        # has no gateway group - there is nothing for the gateway to route to - so its connection info is
        # exposed directly instead, rather than a group name that would never actually exist for it.
        endpoint = custom_kind_endpoint(session, declared_model_ref(entry))
        if endpoint is not None:
            custom_model_endpoints[task_type] = endpoint
        else:
            gateway_model_groups[task_type] = model_group_name(slug, task_type)
    return {
        "name": agent.name,
        "kind": agent.kind,
        "declared_models": declared_models,
        "gateway_model_groups": gateway_model_groups,
        "custom_model_endpoints": custom_model_endpoints,
    }


@router.get("/v1/skills/{name}")
async def get_skill_for_agent(
    name: str,
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
):
    """A single skill's current instructions, by name, for an agent to prepend to its system prompt
    (spec `skills-registry`). Authenticated like `whoami` - a paused agent may still fetch a skill,
    since this is not sending live traffic. 404 names the missing skill, matching how a deleted
    skill is rejected elsewhere (spec: "A deleted skill cannot be newly attached")."""
    token = _bearer_token(authorization)
    agent = repo.verify_agent_token(session, token)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")
    skill = repo.get_skill_by_name(session, name)
    if skill is None:
        return _err(404, "skill_not_found", f"No skill named '{name}' exists.")
    return {"name": skill.name, "description": skill.description, "instructions": skill.instructions}


@router.post("/v1/events")
async def ingest_events(
    request: Request,
    events: list[dict] = Body(...),
    authorization: str | None = Header(default=None),
    x_eval_test_grant: str | None = Header(default=None),
    session: Session = Depends(get_session),
):
    token = _bearer_token(authorization)
    agent = repo.verify_agent_token(session, token)
    if agent is None:
        return _err(401, "unauthorized", "Unknown or missing ingest token.")
    if agent.status == "paused":
        return _err(403, "agent_paused", "This agent is inactive; stop sending events until it is activated.")

    try:
        # add-config-first-agent-harness (design.md D2): the per-event loop is shared with the hosted-agent
        # recorder, so both kinds of agent are stored, sampled and evaluated by exactly the same code.
        outcome = apply_ingest_events(session, request.app.state.hub, agent, events, test_grant=x_eval_test_grant)
    except UnsupportedSchemaVersion as exc:
        return _err(400, "unsupported_version", str(exc), version=exc.version)
    except ValueError as exc:
        return _err(400, "batch_too_large", str(exc))
    session.commit()
    return outcome.response()
