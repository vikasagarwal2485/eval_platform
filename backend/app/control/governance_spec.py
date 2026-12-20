"""An external agent's versioned governance spec (openspec change `add-external-agent-policy-specs`; spec
`external-agent-governance-specs`, design.md D1, D2, D5, D10).

    parse / validate   an `ExternalAgentSpec` document, checked against the org baseline and the agent
    from_agent         the spec equivalent to an agent's governance columns (registration, migration)
    lifecycle          create, stage, unstage, promote, rollback - stored in `agent_spec_revision` like a hosted
                       spec, audited with the same actions
    resolve            the revision a call is decided under: the active one, or the staged one under a valid test
                       grant (`test_grants`), cached per (agent, revision)

The four governance columns of `agent` (data classification, enforcement mode, policy fallbacks, connector
allowlist) become a cache of the active revision (D2): they are written only on promote, rollback, registration and
migration, so every existing reader keeps working.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import repo
from app.harness import audit
from app.harness.hashing import content_hash
from app.harness.spec import (
    API_VERSION,
    EXTERNAL_SPEC_KIND,
    EXTERNAL_UNENFORCED_HOOKS,
    POLICY_HOOKS,
    ExternalAgentSpec,
)
from app.harness.validate import Issue, SpecInvalid, _schema_issues, parse_document
from app.models import Agent, AgentSpecRevision, utcnow
from app.providers.refs import parse_ref

MODE_RANK = {"monitor": 0, "enforce": 1}
_BUDGETS = ("max_llm_calls", "max_tool_calls", "max_total_tokens", "max_cost_usd")


class ExternalGovernanceError(Exception):
    def __init__(self, code: str, message: str, *, http_status: int = 409):
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, http_status


def is_external(agent: Agent) -> bool:
    return (agent.runtime or "external") != "hosted"


# ------------------------------------------------------------------ parse + validate
def from_agent(agent: Agent) -> dict[str, Any]:
    """The governance spec equal to the agent's governance columns, with no agent policies and no budgets."""
    return {
        "apiVersion": API_VERSION, "kind": EXTERNAL_SPEC_KIND,
        "data_classification": agent.data_classification or "internal",
        "enforcement_mode": agent.enforcement_mode or "enforce",
        "policy_fallbacks": dict(agent.policy_fallbacks or {}),
        "connectors": list(agent.connector_allowlist or []),
        "policies": [], "budgets": {},
    }


def from_values(values: dict[str, Any]) -> dict[str, Any]:
    """The governance spec for registration's governance fields (`app.control.governance.FIELDS`)."""
    return {
        "apiVersion": API_VERSION, "kind": EXTERNAL_SPEC_KIND,
        "data_classification": values.get("data_classification") or "internal",
        "enforcement_mode": values.get("enforcement_mode") or "enforce",
        "policy_fallbacks": dict(values.get("policy_fallbacks") or {}),
        "connectors": list(values.get("connector_allowlist") or []),
        "policies": [], "budgets": {},
    }


def normalized(spec: ExternalAgentSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json")


def validate(session: Session, source, *, declared_models: dict,
             agent_kind: str | None = None) -> tuple[ExternalAgentSpec | None, list[Issue]]:
    """Every problem at once: schema, org floor, connectors, fallbacks, budget caps and policy hooks."""
    from app.harness import connectors as connector_mod
    from app.harness.org_policy import current_baseline
    from app.harness.policies.entities import unavailable_policies

    doc, issues = parse_document(source)
    if doc is None:
        return None, issues
    try:
        spec = ExternalAgentSpec.model_validate(doc)
    except ValidationError as exc:
        return None, _schema_issues(exc)
    org = current_baseline(session)
    if MODE_RANK[spec.enforcement_mode] < MODE_RANK[org.min_external_enforcement]:
        issues.append(Issue("enforcement_mode", f"enforcement mode '{spec.enforcement_mode}' is below the org minimum "
                                                f"'{org.min_external_enforcement}' for external agents",
                            "below_org_minimum"))
    for i, name in enumerate(spec.connectors):
        if connector_mod.get_by_name(session, name) is None:
            issues.append(Issue(f"connectors[{i}]", f"no connector named '{name}' is registered", "unknown_connector"))
        elif not org.connector_allowed(name):
            issues.append(Issue(f"connectors[{i}]", f"the org baseline does not allow connector '{name}'",
                                "connector_not_allowed"))
    for key, ref in spec.policy_fallbacks.items():
        if key not in (declared_models or {}):
            issues.append(Issue(f"policy_fallbacks.{key}", f"'{key}' is not one of the agent's declared models",
                                "unknown_declared_key"))
            continue
        try:
            parse_ref(ref)
        except ValueError as exc:
            issues.append(Issue(f"policy_fallbacks.{key}", str(exc), "invalid_model"))
    caps = org.budget_caps
    for name in _BUDGETS:
        value, cap = getattr(spec.budgets, name), getattr(caps, name, None)
        if value is not None and cap is not None and value > cap:
            issues.append(Issue(f"budgets.{name}", f"{name} {value:g} exceeds the org baseline's cap of {cap:g}",
                                "budget_above_cap"))
    seen: set[str] = set()
    for i, policy in enumerate(spec.policies):
        if policy.id in seen:
            issues.append(Issue(f"policies[{i}].id", f"duplicate policy id '{policy.id}'", "duplicate_policy_id"))
        seen.add(policy.id)
        supported = POLICY_HOOKS[policy.type]
        for hook in policy.hooks:
            if hook in EXTERNAL_UNENFORCED_HOOKS:
                issues.append(Issue(f"policies[{i}].hooks", f"hook '{hook}' is not enforced for external agents: the "
                                    "control plane never sees a model's reply before the agent does",
                                    "hook_not_enforced"))
            elif hook not in supported:
                issues.append(Issue(f"policies[{i}].hooks", f"policy type '{policy.type}' does not support hook "
                                    f"'{hook}' (supported: {', '.join(supported)})", "unsupported_hook"))
    for i, message in unavailable_policies(spec.policies):
        issues.append(Issue(f"policies[{i}].config.types", message, "pii_detector_unavailable"))
    from app.harness.validate import escalation_issues

    issues.extend(escalation_issues(spec.escalation, org, router=agent_kind == "router"))
    return (spec if not issues else None), issues


def require_valid(session: Session, source, *, declared_models: dict,
                  agent_kind: str | None = None) -> tuple[ExternalAgentSpec, str]:
    spec, issues = validate(session, source, declared_models=declared_models, agent_kind=agent_kind)
    if spec is None:
        raise SpecInvalid(issues)
    return spec, content_hash(normalized(spec))


def report(spec: ExternalAgentSpec) -> dict[str, Any]:
    """What a client shows next to a valid spec: the audit-only policies."""
    return {"audit_only_policies": spec.audit_only_policies()}


# ------------------------------------------------------------------ revisions
def _latest(session: Session, agent_id: int) -> AgentSpecRevision | None:
    return session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent_id)
                          .order_by(AgentSpecRevision.number.desc()).limit(1))


def _by_status(session: Session, agent_id: int, status: str) -> AgentSpecRevision | None:
    return session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent_id,
                                                          AgentSpecRevision.status == status))


def get_revision(session: Session, agent_id: int, number: int) -> AgentSpecRevision:
    rev = session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent_id,
                                                         AgentSpecRevision.number == number))
    if rev is None:
        raise repo.NotFound(f"revision {number} not found for agent {agent_id}")
    return rev


def create_revision(session: Session, agent: Agent, source, *, actor: str, note: str | None = None
                    ) -> tuple[AgentSpecRevision, bool]:
    spec, spec_hash = require_valid(session, source, declared_models=agent.declared_models or {},
                                    agent_kind=agent.kind)
    latest = _latest(session, agent.id)
    if latest is not None and latest.spec_hash == spec_hash:
        return latest, False
    number = (session.scalar(select(func.max(AgentSpecRevision.number))
                             .where(AgentSpecRevision.agent_id == agent.id)) or 0) + 1
    rev = AgentSpecRevision(agent_id=agent.id, number=number, spec=normalized(spec), spec_hash=spec_hash,
                            status="draft", created_by=actor, note=note)
    session.add(rev)
    session.flush()
    audit.record(session, actor=actor, action="revision.create", target_type="agent", target_id=agent.id,
                 details={"revision": number, "spec_hash": spec_hash, "note": note, "runtime": "external"})
    return rev, True


def create_active(session: Session, agent: Agent, doc: dict, *, actor: str, note: str) -> AgentSpecRevision:
    """Revision 1 of a newly registered (or migrated) agent, active at once - its values are already the agent's."""
    spec = ExternalAgentSpec.model_validate(doc)
    now = utcnow()
    rev = AgentSpecRevision(agent_id=agent.id, number=1, spec=normalized(spec),
                            spec_hash=content_hash(normalized(spec)), status="active", created_by=actor, note=note,
                            activated_at=now)
    session.add(rev)
    session.flush()
    agent.active_revision_id = rev.id
    write_columns(agent, spec)
    audit.record(session, actor=actor, action="revision.create", target_type="agent", target_id=agent.id,
                 details={"revision": 1, "spec_hash": rev.spec_hash, "note": note, "runtime": "external",
                          "activated": True})
    invalidate(agent.id)
    return rev


def write_columns(agent: Agent, spec: ExternalAgentSpec) -> None:
    """The agent's governance columns follow its active revision (D2)."""
    agent.data_classification = spec.data_classification
    agent.enforcement_mode = spec.enforcement_mode
    agent.policy_fallbacks = dict(spec.policy_fallbacks)
    agent.connector_allowlist = list(spec.connectors)


def _staged_candidates(session: Session, agent: Agent) -> dict[str, Any] | None:
    """`{"revision": n, "fallbacks": {key: ref}}` for the staged revision's policy fallbacks that differ from the
    agent's live ones - each gets a candidate gateway group `<slug>__<key>__policy__r<n>` (D5)."""
    staged = _by_status(session, agent.id, "staged")
    if staged is None:
        return None
    live = dict(agent.policy_fallbacks or {})
    diff = {k: v for k, v in (staged.spec.get("policy_fallbacks") or {}).items() if live.get(k) != v}
    return {"revision": staged.number, "fallbacks": diff} if diff else None


def _sync_gateway(session: Session, agent: Agent, settings, previous_models: dict) -> dict:
    """Re-syncs the agent's gateway groups (declared models, live and candidate fallbacks) and re-mints its stored
    playground key so it covers exactly those groups. Never raises: outcomes are reported."""
    from app.core.gateway_sync import mint_virtual_key, sync_agent_model_groups
    from app.core.secrets import encrypt

    if settings is None:
        return {}
    out: dict[str, Any] = {"gateway_sync": sync_agent_model_groups(session, agent, settings,
                                                                   previous_declared_models=previous_models)}
    if agent.playground_eligible and getattr(settings, "playground_secret_key", None):
        mint = mint_virtual_key(session, agent, settings)
        if mint.key:
            repo.set_playground_credentials(session, agent.id, gateway_key_enc=encrypt(
                mint.key, secret_key=settings.playground_secret_key))
        out["gateway_key_mint"] = mint.as_dict()
    return out


def _require_acks(session: Session, agent: Agent, rev: AgentSpecRevision, *, actor: str,
                  provider_acks: list[str] | None) -> None:
    """A revision's fallback models may only be put in front of traffic once data sharing with each hosted
    provider they name is acknowledged, as for a hosted revision. Raises `repo.AckRequired`."""
    refs = list((rev.spec.get("policy_fallbacks") or {}).values())
    acks = repo._merge_acks(agent.provider_acks or {}, provider_acks or [])
    repo._check_provider_acks(session, refs, acks)
    added = sorted(set(acks) - set(agent.provider_acks or {}))
    if added:
        agent.provider_acks = acks
        audit.record(session, actor=actor, action="agent.provider_ack", target_type="agent", target_id=agent.id,
                     details={"providers": added, "revision": rev.number})
        session.flush()


def stage(session: Session, agent: Agent, number: int, *, actor: str, settings=None,
          provider_acks: list[str] | None = None) -> tuple[AgentSpecRevision, dict]:
    from app.core.gateway_sync import effective_declared_models

    rev = get_revision(session, agent.id, number)
    if rev.status == "staged":
        return rev, {}
    if rev.status != "draft":
        raise ExternalGovernanceError("invalid_state", f"revision {number} is {rev.status}; only a draft can be staged")
    _require_acks(session, agent, rev, actor=actor, provider_acks=provider_acks)
    previous = effective_declared_models(agent)
    replaced = _by_status(session, agent.id, "staged")
    if replaced is not None:
        replaced.status, replaced.staged_at = "draft", None
    rev.status, rev.staged_at = "staged", utcnow()
    session.flush()
    agent.staged_policy_fallbacks = _staged_candidates(session, agent)
    session.flush()
    extra = _sync_gateway(session, agent, settings, previous)
    audit.record(session, actor=actor, action="revision.stage", target_type="agent", target_id=agent.id,
                 details={"revision": number, "replaced": replaced.number if replaced else None,
                          "runtime": "external"})
    invalidate(agent.id)
    return rev, extra


def unstage(session: Session, agent: Agent, number: int, *, actor: str, settings=None
            ) -> tuple[AgentSpecRevision, dict]:
    from app.core.gateway_sync import effective_declared_models

    rev = get_revision(session, agent.id, number)
    if rev.status != "staged":
        raise ExternalGovernanceError("invalid_state", f"revision {number} is {rev.status}, not staged")
    previous = effective_declared_models(agent)
    rev.status = "draft" if rev.activated_at is None else "retired"
    rev.staged_at = None
    agent.staged_policy_fallbacks = None
    session.flush()
    extra = _sync_gateway(session, agent, settings, previous)
    audit.record(session, actor=actor, action="revision.unstage", target_type="agent", target_id=agent.id,
                 details={"revision": number, "runtime": "external"})
    invalidate(agent.id)
    return rev, extra


def activate(session: Session, agent: Agent, rev: AgentSpecRevision, *, actor: str, settings=None,
             action: str = "promote", provider_acks: list[str] | None = None) -> dict:
    """Makes `rev` active (promotion or rollback): retires the previous one, writes the agent's governance columns,
    re-points the fallback groups and re-mints the key. Takes effect for the agent's next call."""
    from app.core.gateway_sync import effective_declared_models

    _require_acks(session, agent, rev, actor=actor, provider_acks=provider_acks)
    previous_models = effective_declared_models(agent)
    previous = _by_status(session, agent.id, "active")
    now = utcnow()
    if previous is not None and previous.id != rev.id:
        previous.status, previous.retired_at = "retired", now
    rev.status, rev.activated_at, rev.retired_at, rev.staged_at = "active", now, None, None
    agent.active_revision_id = rev.id
    write_columns(agent, ExternalAgentSpec.model_validate(rev.spec))
    session.flush()
    agent.staged_policy_fallbacks = _staged_candidates(session, agent)
    session.flush()
    extra = _sync_gateway(session, agent, settings, previous_models)
    audit.record(session, actor=actor, action=f"revision.{action}", target_type="agent", target_id=agent.id,
                 details={"revision": rev.number, "previous": previous.number if previous else None,
                          "spec_hash": rev.spec_hash, "runtime": "external"})
    invalidate(agent.id)
    return {"revision": rev, "previous": previous, **extra}


def promote(session: Session, agent: Agent, number: int, *, actor: str, settings=None,
            provider_acks: list[str] | None = None) -> dict:
    rev = get_revision(session, agent.id, number)
    if rev.status != "staged":
        raise ExternalGovernanceError("invalid_state", f"revision {number} is {rev.status}; only a staged revision "
                                      "can be promoted (no evaluation gate is required for an external agent)")
    return activate(session, agent, rev, actor=actor, settings=settings, provider_acks=provider_acks)


def rollback(session: Session, agent: Agent, number: int, *, actor: str, settings=None,
             provider_acks: list[str] | None = None) -> dict:
    rev = get_revision(session, agent.id, number)
    if rev.status != "retired" or rev.activated_at is None:
        raise ExternalGovernanceError("invalid_state", f"revision {number} is {rev.status}; only a retired revision "
                                      "that was active can be rolled back to")
    return activate(session, agent, rev, actor=actor, settings=settings, action="rollback",
                    provider_acks=provider_acks)


# ------------------------------------------------------------------ resolving the revision a call runs under
@dataclass(frozen=True)
class Resolved:
    spec: ExternalAgentSpec
    revision: int | None  # None: no revision stored (an agent the migration has not reached), its columns stand
    revision_id: int | None
    grant: str | None = None  # valid | rejected | None (no grant presented)
    test: bool = False  # test traffic (a valid test grant, or a valid live-mode marker; never a live grant)
    extra: dict = field(default_factory=dict)
    grant_id: int | None = None  # the valid grant's id (add-external-test-run-ledger D2)


_cache: dict[tuple[int, int], ExternalAgentSpec] = {}
_cache_lock = threading.Lock()


def invalidate(agent_id: int) -> None:
    with _cache_lock:
        for key in [k for k in _cache if k[0] == agent_id]:
            _cache.pop(key, None)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _spec_of(rev: AgentSpecRevision) -> ExternalAgentSpec:
    key = (rev.agent_id, rev.id)
    with _cache_lock:
        hit = _cache.get(key)
    if hit is not None:
        return hit
    spec = ExternalAgentSpec.model_validate(rev.spec)
    with _cache_lock:
        _cache[key] = spec
    return spec


def resolve(session: Session, agent: Agent, grant_token: str | None = None) -> Resolved:
    """The governance a call of `agent` is decided under (D2, D4): the staged revision under a valid test grant for
    it, otherwise the active revision. An invalid grant is recorded as `rejected` and never an error."""
    from app.control import test_grants

    grant = test_grants.check(session, agent, grant_token) if grant_token else None
    if grant is not None and grant.valid and grant.revision_id is not None:
        rev = session.get(AgentSpecRevision, grant.revision_id)
        if rev is not None and rev.agent_id == agent.id:
            return Resolved(_spec_of(rev), rev.number, rev.id, grant="valid", test=grant.traffic != "live",
                            grant_id=grant.grant_id)
    status = None if grant is None else ("valid" if grant.valid else "rejected")
    grant_id = grant.grant_id if grant is not None and grant.valid else None
    is_test = bool(grant is not None and grant.valid and grant.traffic != "live")
    active = (session.get(AgentSpecRevision, agent.active_revision_id) if agent.active_revision_id else None)
    if active is None or active.agent_id != agent.id or active.spec.get("kind") != EXTERNAL_SPEC_KIND:
        active = _by_status(session, agent.id, "active")
    if active is not None and active.spec.get("kind") == EXTERNAL_SPEC_KIND:
        return Resolved(_spec_of(active), active.number, active.id, grant=status, test=is_test,
                        grant_id=grant_id)
    return Resolved(ExternalAgentSpec.model_validate(from_agent(agent)), None, None, grant=status,
                    test=is_test, grant_id=grant_id)


def candidate_fallback_key(agent: Agent, base: str, resolved: Resolved) -> str | None:
    """Under a staged revision, the candidate key of `base`'s policy fallback when it differs from the live one."""
    cand = agent.staged_policy_fallbacks or {}
    if resolved.revision is not None and cand.get("revision") == resolved.revision and base in (cand.get("fallbacks")
                                                                                              or {}):
        return f"{base}__policy__r{resolved.revision}"
    return None
