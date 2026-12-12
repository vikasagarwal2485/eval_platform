"""Hosted-agent governance (specs `agent-harness-governance`, `agent-registry` and `gateway-model-sync` deltas;
design.md D5, D6, D13).

- **Registration** from a spec: name, kind, declared models and hand-off targets all derive from the spec; it is
  stored as revision 1 and activated (or staged and gated first, when a gate is required).
- **Revisions** are immutable and numbered; an unchanged save is a no-op; the profile and name never change.
- **Stage / unstage**: candidate gateway groups for the slots whose model differs from the active revision's, and
  the scoped key re-minted to include them, so a draft is testable on its own models.
- **Promote / rollback** (`activate`): the active revision flips, the agent's declared models and hand-off targets
  follow it (so the existing gateway sync, key minting, self-judging checks and `whoami` keep working unchanged),
  candidate groups are cleaned up, and the key is re-minted. A required evaluation gate runs first (`gate.py`).
- **Deletion** of a hosted agent is blocked while another hosted router hands off to it, and removes its gateway
  groups; the database cascade removes its revisions and runs.

Every change is audited. Gateway sync and key minting never block the change they belong to - their outcomes are
reported in the response, exactly like the registry's existing sync reporting.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import repo
from app.config import Settings
from app.core.gateway_sync import (
    delete_all_agent_groups,
    mint_virtual_key,
    staged_candidate_models,
    sync_agent_model_groups,
    sync_candidate_groups,
)
from app.core.secrets import encrypt
from app.harness import audit
from app.harness.org_policy import OrgBaseline, current_baseline
from app.harness.spec import AgentSpec, RouterDriver
from app.harness.validate import Issue, SpecInvalid, require_valid, validate_document
from app.models import Agent, AgentSpecRevision, utcnow
from app.schemas import EvalConfigIn, declared_model_fallback_ref, declared_model_ref


class GovernanceError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int = 409, issues: list[Issue] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.issues = issues or []


# ------------------------------------------------------------------ reads
def revisions(session: Session, agent_id: int) -> list[AgentSpecRevision]:
    return list(
        session.scalars(
            select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent_id).order_by(AgentSpecRevision.number)
        )
    )


def get_revision(session: Session, agent_id: int, number: int) -> AgentSpecRevision:
    rev = session.scalar(
        select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent_id, AgentSpecRevision.number == number)
    )
    if rev is None:
        raise repo.NotFound(f"revision {number} not found for agent {agent_id}")
    return rev


def _by_status(session: Session, agent_id: int, status: str) -> AgentSpecRevision | None:
    return session.scalar(
        select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent_id, AgentSpecRevision.status == status)
    )


def get_hosted_agent(session: Session, agent_id: int) -> Agent:
    agent = repo.get_agent(session, agent_id)
    if (agent.runtime or "external") != "hosted":
        raise GovernanceError("not_hosted", f"'{agent.name}' is an external agent, not a hosted one", http_status=422)
    return agent


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


def revision_out(rev: AgentSpecRevision, *, with_spec: bool = True) -> dict:
    out = {
        "id": rev.id,
        "agent_id": rev.agent_id,
        "number": rev.number,
        "status": rev.status,
        "spec_hash": rev.spec_hash,
        "created_at": _iso(rev.created_at),
        "created_by": rev.created_by,
        "note": rev.note,
        "gate_result": rev.gate_result,
        "staged_at": _iso(rev.staged_at),
        "activated_at": _iso(rev.activated_at),
        "retired_at": _iso(rev.retired_at),
    }
    if with_spec:
        out["spec"] = rev.spec
        out["spec_yaml"] = spec_yaml(rev.spec)
    return out


def spec_yaml(spec: dict) -> str:
    """The stored (normalised) spec as YAML, keys in the document's own order, for display and editing."""
    import yaml

    return yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, width=110)


def handoff_users(session: Session, agent_name: str, *, exclude_agent_id: int | None = None) -> list[str]:
    """Hosted routers whose active or staged revision names `agent_name` as a hand-off target."""
    users: set[str] = set()
    rows = session.execute(
        select(Agent.id, Agent.name, AgentSpecRevision.spec)
        .join(AgentSpecRevision, AgentSpecRevision.agent_id == Agent.id)
        .where(AgentSpecRevision.status.in_(("active", "staged")))
    )
    for agent_id, name, spec in rows:
        if agent_id == exclude_agent_id:
            continue
        driver = (spec or {}).get("driver") or {}
        if driver.get("type") == "router" and agent_name in (driver.get("handoff_targets") or []):
            users.add(name)
    return sorted(users)


# ------------------------------------------------------------------ gateway helpers
def mint_hosted_key(session: Session, agent: Agent, settings: Settings) -> dict:
    """Mints the hosted agent's scoped key over its current groups (primary, fallback and staged candidates) and
    stores it encrypted; reports the outcome, never raises (a failure leaves the previous key in place)."""
    if not settings.playground_secret_key:
        return {"status": "skipped", "detail": "EVAL_SECRET_KEY is not configured; the scoped key cannot be stored"}
    result = mint_virtual_key(session, agent, settings)
    if result.key:
        repo.set_playground_credentials(
            session, agent.id, gateway_key_enc=encrypt(result.key, secret_key=settings.playground_secret_key)
        )
    return result.as_dict()


def resync_and_mint(session: Session, agent: Agent, settings: Settings) -> dict:
    """Credential rotation: re-creates the agent's primary and candidate gateway groups (idempotent upserts), then
    mints a fresh scoped key. Re-syncing first repairs an agent registered while the gateway or its admin key was
    not configured - its groups were never created, so a key alone would still fail at the first model call."""
    sync = sync_agent_model_groups(session, agent, settings)
    candidates = staged_candidate_models(session, agent)
    sync = {**sync, **sync_candidate_groups(session, agent, settings, previous=candidates)}
    return {"gateway_sync": sync, "gateway_key_mint": mint_hosted_key(session, agent, settings)}


def gate_required(spec: AgentSpec, org: OrgBaseline, *, for_rollback: bool = False) -> bool:
    if for_rollback:
        return org.require_gate_on_rollback
    return spec.governance.eval_gate is not None or org.require_gate_on_promote


# ------------------------------------------------------------------ registration
def register_hosted(
    session: Session,
    source,
    *,
    actor: str,
    settings: Settings,
    eval_config: EvalConfigIn | None = None,
    provider_acks: list[str] | None = None,
) -> dict:
    """Registers a hosted agent from a spec. Raises `SpecInvalid` (nothing created) for an invalid spec, and the
    registry's own `Conflict` / `AckRequired` / `ValueError` exactly as `POST /api/agents` would."""
    doc_report = validate_document(session, source)
    if doc_report.spec is not None and repo.get_agent_by_name(session, doc_report.spec.name) is not None:
        raise repo.Conflict(f"An agent named '{doc_report.spec.name}' already exists")
    if not doc_report.ok:
        raise SpecInvalid(doc_report.issues)
    spec, spec_hash = doc_report.spec, doc_report.spec_hash
    handoff = list(spec.driver.handoff_targets) if isinstance(spec.driver, RouterDriver) else []
    agent, token = repo.create_agent(
        session,
        name=spec.name,
        kind=spec.profile,
        declared_models=spec.declared_models(),
        eval_config=eval_config or EvalConfigIn(),
        rubric=None,
        provider_acks=provider_acks,
        handoff_agent_names=handoff,
    )
    agent.runtime = "hosted"
    org = current_baseline(session)
    needs_gate = gate_required(spec, org)
    now = utcnow()
    rev = AgentSpecRevision(
        agent_id=agent.id, number=1, spec=spec.normalized(), spec_hash=spec_hash,
        status="staged" if needs_gate else "active", created_by=actor, note="registration",
        staged_at=now if needs_gate else None, activated_at=None if needs_gate else now,
    )
    session.add(rev)
    session.flush()
    if not needs_gate:
        agent.active_revision_id = rev.id
    session.flush()
    gateway_sync = sync_agent_model_groups(session, agent, settings)
    mint = mint_hosted_key(session, agent, settings)
    audit.record(
        session, actor=actor, action="agent.register_hosted", target_type="agent", target_id=agent.id,
        details={"name": agent.name, "kind": agent.kind, "revision": 1, "spec_hash": spec_hash,
                 "gate_required": needs_gate},
    )
    return {"agent": agent, "token": token, "revision": rev, "gateway_sync": gateway_sync,
            "gateway_key_mint": mint, "gate_required": needs_gate}


# ------------------------------------------------------------------ revisions
def create_revision(session: Session, agent: Agent, source, *, actor: str, note: str | None = None
                    ) -> tuple[AgentSpecRevision, bool]:
    spec, spec_hash = require_valid(session, source, agent_name=agent.name)
    if spec.profile != agent.kind:
        raise SpecInvalid([Issue("profile", f"an agent's kind is fixed at registration ('{agent.kind}'); "
                                            f"a revision cannot change its profile to '{spec.profile}'", "profile_fixed")])
    if spec.name != agent.name:
        raise SpecInvalid([Issue("name", f"a revision cannot rename the agent (it is '{agent.name}')", "name_fixed")])
    latest = session.scalar(
        select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id)
        .order_by(AgentSpecRevision.number.desc()).limit(1)
    )
    if latest is not None and latest.spec_hash == spec_hash:
        return latest, False
    number = (session.scalar(select(func.max(AgentSpecRevision.number)).where(
        AgentSpecRevision.agent_id == agent.id)) or 0) + 1
    rev = AgentSpecRevision(agent_id=agent.id, number=number, spec=spec.normalized(), spec_hash=spec_hash,
                            status="draft", created_by=actor, note=note)
    session.add(rev)
    session.flush()
    audit.record(session, actor=actor, action="revision.create", target_type="agent", target_id=agent.id,
                 details={"revision": number, "spec_hash": spec_hash, "note": note})
    return rev, True


def require_provider_acks(session: Session, agent: Agent, rev: AgentSpecRevision, *, actor: str,
                          provider_acks: list[str] | None = None) -> None:
    """A revision's models may only be put in front of traffic (staged for test runs, promoted or rolled back to)
    once data sharing with each hosted provider they name - primary, fallback and every tier - is acknowledged for
    this agent, exactly as registration requires (spec `agent-harness-governance`, "Activating a revision's models
    requires the agent's data-sharing acknowledgments"). `provider_acks` are recorded first (audited) and count.
    Raises `repo.AckRequired` naming the first unacknowledged provider; nothing is changed then."""
    spec = AgentSpec.model_validate(rev.spec)
    refs: list[str] = []
    for entry in spec.declared_models().values():
        refs.append(declared_model_ref(entry))
        fallback = declared_model_fallback_ref(entry)
        if fallback is not None:
            refs.append(fallback)
    acks = repo._merge_acks(agent.provider_acks or {}, provider_acks or [])
    repo._check_provider_acks(session, refs, acks)
    added = sorted(set(acks) - set(agent.provider_acks or {}))
    if added:
        agent.provider_acks = acks
        audit.record(session, actor=actor, action="agent.provider_ack", target_type="agent", target_id=agent.id,
                     details={"providers": added, "revision": rev.number})
        session.flush()


def stage(session: Session, agent: Agent, number: int, *, actor: str, settings: Settings,
          allow_retired: bool = False, provider_acks: list[str] | None = None) -> tuple[AgentSpecRevision, dict]:
    rev = get_revision(session, agent.id, number)
    if rev.status == "staged":
        return rev, {"gateway_sync": {}, "gateway_key_mint": {"status": "unchanged"}}
    allowed = ("draft", "retired") if allow_retired else ("draft",)
    if rev.status not in allowed:
        raise GovernanceError("invalid_state", f"revision {number} is {rev.status}; only a draft can be staged")
    require_provider_acks(session, agent, rev, actor=actor, provider_acks=provider_acks)
    previous_candidates = staged_candidate_models(session, agent)
    current = _by_status(session, agent.id, "staged")
    if current is not None:
        current.status = "draft"  # staging another draft replaces the staged revision
        current.staged_at = None
    rev.status = "staged"
    rev.staged_at = utcnow()
    session.flush()
    sync = sync_candidate_groups(session, agent, settings, previous=previous_candidates)
    mint = mint_hosted_key(session, agent, settings)
    audit.record(session, actor=actor, action="revision.stage", target_type="agent", target_id=agent.id,
                 details={"revision": number, "replaced": current.number if current else None,
                          "candidate_slots": sorted(staged_candidate_models(session, agent))})
    return rev, {"gateway_sync": sync, "gateway_key_mint": mint}


def unstage(session: Session, agent: Agent, number: int, *, actor: str, settings: Settings
            ) -> tuple[AgentSpecRevision, dict]:
    rev = get_revision(session, agent.id, number)
    if rev.status != "staged":
        raise GovernanceError("invalid_state", f"revision {number} is {rev.status}, not staged")
    previous_candidates = staged_candidate_models(session, agent)
    rev.status = "draft" if rev.activated_at is None else "retired"
    rev.staged_at = None
    session.flush()
    sync = sync_candidate_groups(session, agent, settings, previous=previous_candidates)
    mint = mint_hosted_key(session, agent, settings)
    audit.record(session, actor=actor, action="revision.unstage", target_type="agent", target_id=agent.id,
                 details={"revision": number})
    return rev, {"gateway_sync": sync, "gateway_key_mint": mint}


def activate(session: Session, agent: Agent, rev: AgentSpecRevision, *, actor: str, settings: Settings,
             action: str = "promote", gate: dict | None = None) -> dict:
    """Makes `rev` the active revision (promotion or rollback): retires the previous one, points the agent's
    declared models and hand-off targets at it, re-syncs primary and candidate groups and re-mints the key."""
    require_provider_acks(session, agent, rev, actor=actor)  # also guards a gate's deferred promotion
    previous = _by_status(session, agent.id, "active")
    previous_declared = dict(agent.declared_models or {})
    previous_candidates = staged_candidate_models(session, agent)
    now = utcnow()
    if previous is not None and previous.id != rev.id:
        previous.status = "retired"
        previous.retired_at = now
    rev.status = "active"
    rev.activated_at = now
    rev.retired_at = None
    rev.staged_at = None
    spec = AgentSpec.model_validate(rev.spec)
    agent.declared_models = spec.declared_models()
    agent.handoff_agent_names = list(spec.driver.handoff_targets) if isinstance(spec.driver, RouterDriver) else []
    agent.active_revision_id = rev.id
    session.flush()
    sync = sync_agent_model_groups(session, agent, settings, previous_declared_models=previous_declared)
    candidates = sync_candidate_groups(session, agent, settings, previous=previous_candidates)
    mint = mint_hosted_key(session, agent, settings)
    audit.record(
        session, actor=actor, action=f"revision.{action}", target_type="agent", target_id=agent.id,
        details={"revision": rev.number, "previous": previous.number if previous else None,
                 "spec_hash": rev.spec_hash, "gate": (gate or {}).get("status")},
    )
    return {"revision": rev, "previous": previous, "gateway_sync": {**sync, **candidates}, "gateway_key_mint": mint}


def prepare_promotion(session: Session, agent: Agent, number: int, *, actor: str, settings: Settings,
                      gate_requested: bool = False, provider_acks: list[str] | None = None) -> dict:
    """Either promotes `number` now (`{"status": "promoted", ...}`) or - when a gate is required or requested -
    stages it and returns `{"status": "gating"}` for the caller to start the gate (which promotes on a pass)."""
    rev = get_revision(session, agent.id, number)
    if rev.status == "active":
        raise GovernanceError("invalid_state", f"revision {number} is already active")
    if rev.status == "retired":
        raise GovernanceError("invalid_state", f"revision {number} is retired; use rollback to reactivate it")
    report = validate_document(session, rev.spec, agent_name=agent.name)
    if not report.ok:
        raise GovernanceError("revision_invalid", "the revision no longer validates against platform state",
                              http_status=422, issues=report.issues)
    require_provider_acks(session, agent, rev, actor=actor, provider_acks=provider_acks)
    spec = AgentSpec.model_validate(rev.spec)
    org = current_baseline(session)
    if gate_required(spec, org) or gate_requested:
        if spec.governance.eval_gate is None:
            raise GovernanceError("no_gate_defined", "a gate was requested but the revision defines no eval_gate",
                                  http_status=422)
        staged = stage(session, agent, number, actor=actor, settings=settings)[1] if rev.status == "draft" else {}
        return {"status": "gating", "revision": rev, **staged}
    out = activate(session, agent, rev, actor=actor, settings=settings, action="promote")
    return {"status": "promoted", **out}


def prepare_rollback(session: Session, agent: Agent, number: int, *, actor: str, settings: Settings,
                     provider_acks: list[str] | None = None) -> dict:
    rev = get_revision(session, agent.id, number)
    if rev.status != "retired" or rev.activated_at is None:
        raise GovernanceError("invalid_state",
                              f"revision {number} is {rev.status}; only a previously active, retired revision can be "
                              "rolled back to")
    # a revision written before a format change (e.g. a router on classic rules) no longer parses: refuse it clearly
    report = validate_document(session, rev.spec, agent_name=agent.name)
    if not report.ok:
        raise GovernanceError("revision_invalid", "the revision no longer validates against the current spec format "
                              "and platform state", http_status=422, issues=report.issues)
    require_provider_acks(session, agent, rev, actor=actor, provider_acks=provider_acks)
    spec = AgentSpec.model_validate(rev.spec)
    if gate_required(spec, current_baseline(session), for_rollback=True):
        if spec.governance.eval_gate is None:
            raise GovernanceError("no_gate_defined",
                                  "the org baseline requires a gate on rollback, but this revision defines no eval_gate",
                                  http_status=422)
        staged = stage(session, agent, number, actor=actor, settings=settings, allow_retired=True)[1]
        return {"status": "gating", "revision": rev, **staged}
    out = activate(session, agent, rev, actor=actor, settings=settings, action="rollback")
    return {"status": "rolled_back", **out}


# ------------------------------------------------------------------ lifecycle of the agent itself
def delete_hosted(session: Session, agent: Agent, *, actor: str, settings: Settings) -> dict:
    users = handoff_users(session, agent.name, exclude_agent_id=agent.id)
    if users:
        raise GovernanceError(
            "handoff_target_in_use",
            f"'{agent.name}' is a hand-off target of the active or staged revision of: {', '.join(users)}",
        )
    groups = delete_all_agent_groups(session, agent, settings)
    agent_id, name = agent.id, agent.name
    repo.delete_agent(session, agent_id)
    audit.record(session, actor=actor, action="agent.delete", target_type="agent", target_id=agent_id,
                 details={"name": name, "runtime": "hosted"})
    return {"gateway_sync": groups}
