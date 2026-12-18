"""The external side of the control plane (add-shared-control-plane D1, D3-D5): deciding one model call the gateway
guard asks about, and recording its usage afterwards.

`decide_external` runs the design's D4 steps for an external agent's call - resolve the gateway group to the
agent's declared key, classify, check the provider (with the policy fallback), apply the org's policies, check the
turn's budget - then writes one `control_decision` row. In `monitor` mode the call is let through unchanged and the
decision it would have received is recorded as `would_decision`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.control import budgets
from app.control.classification import classify_level, tags_allowed
from app.control.decide import ControlDecision, decide
from app.core.gateway_sync import agent_slug, effective_declared_models
from app.harness.policies import PolicyEngine
from app.models import Agent, utcnow
from app.models import ControlDecision as LedgerRow
from app.schemas import declared_model_fallback_ref, declared_model_ref

POLICY_SUFFIX = "__policy"
FALLBACK_SUFFIX = "__fallback"


@dataclass
class CallContext:
    """What the gateway knows about one call: the key's metadata and the request's control headers."""

    agent_id: int | None
    runtime: str | None
    group: str
    messages: list[dict]
    turn: str | None = None
    session: str | None = None
    declared: str | None = None
    route_id: str | None = None
    key_alias: str | None = None
    test_grant: str | None = None  # add-external-agent-policy-specs D4: a Test console spawn's grant


@dataclass
class Answer:
    decision: str  # allow | substitute | redact | deny (what the guard applies)
    group: str | None
    messages: list[dict] | None
    code: str | None
    reason: str
    decision_id: int | None
    mode: str
    classification: str | None
    would_decision: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"decision": self.decision, "group": self.group, "messages": self.messages, "code": self.code,
                "reason": self.reason, "decision_id": self.decision_id, "mode": self.mode,
                "classification": self.classification, "would_decision": self.would_decision, **self.extra}


def _text(messages: list[dict]) -> str:
    """The user and tool content a classification scans (design.md D4 step 2)."""
    parts = []
    for m in messages:
        if m.get("role") not in ("user", "tool"):
            continue
        content = m.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):  # OpenAI content parts
            parts.extend(p.get("text", "") for p in content if isinstance(p, dict))
    return "\n".join(parts)


def _record(session: Session, *, agent: Agent | None, ctx: CallContext, kind: str = "model", decision: str,
            mode: str, code: str | None, reason: str, classification=None, model: str | None = None,
            provider: str | None = None, records=(), baseline_version: int | None = None,
            would_decision: str | None = None, group: str | None = None, resolved=None) -> LedgerRow:
    row = LedgerRow(
        agent_id=agent.id if agent else None, runtime=(agent.runtime or "external") if agent else "unknown",
        kind=kind, turn_external_id=ctx.turn, session_external_id=ctx.session, group=group or ctx.group,
        model=model, provider=provider, decision=decision, would_decision=would_decision, mode=mode, code=code,
        reason=reason, classification=classification.level if classification is not None else None,
        reasons=classification.as_dict() if classification is not None else {},
        policies=[r.as_dict() for r in records], baseline_version=baseline_version,
        governance_revision=resolved.revision if resolved is not None else None,
        test_grant=resolved.grant if resolved is not None else None, ts=utcnow())
    session.add(row)
    session.flush()
    return row


def _provider_name(tags: set[str] | None, ref: str | None) -> str | None:
    if not tags:
        return None
    named = sorted(t for t in tags if t not in ("local", "custom"))
    return named[0] if named else ("local" if "local" in tags else "custom")


def resolve_key(agent: Agent, group: str) -> tuple[str | None, str | None]:
    """`(declared key, model reference)` the gateway group addresses, or `(None, None)` when the group is not one of
    the agent's own. `<slug>__<key>__fallback` (the gateway's availability fallback) resolves to `<key>#fallback`."""
    prefix = f"{agent_slug(agent.name)}__"
    if not group.startswith(prefix):
        return None, None
    rest = group[len(prefix):]
    models = effective_declared_models(agent)
    if rest in models:
        return rest, declared_model_ref(models[rest])
    if rest.endswith(FALLBACK_SUFFIX) and rest[: -len(FALLBACK_SUFFIX)] in models:
        base = rest[: -len(FALLBACK_SUFFIX)]
        return f"{base}#fallback", declared_model_fallback_ref(models[base])
    return None, None


# An inactive (paused) agent: every call is refused, whatever the enforcement mode - deactivation is a switch, not a
# policy. The code is the one ingest and the hosted runtime already use for a paused agent.
INACTIVE_CODE = "agent_paused"


def inactive_reason(agent: Agent | None) -> str | None:
    """Why an agent may not be used now, or None when it is active."""
    if agent is not None and agent.status == "paused":
        return f"agent '{agent.name}' is inactive; activate it in its settings to use it again"
    return None


def decide_external(session: Session, ctx: CallContext, *, unmanaged_keys: str = "deny") -> Answer:
    from app.harness.org_policy import current
    from app.harness.validate import provider_tags

    agent = session.get(Agent, ctx.agent_id) if ctx.agent_id is not None else None
    if agent is None:
        reason = (f"the gateway key{f' {ctx.key_alias!r}' if ctx.key_alias else ''} identifies no registered agent")
        monitor = unmanaged_keys == "monitor"
        row = _record(session, agent=None, ctx=ctx, decision="allow" if monitor else "deny",
                      would_decision="deny" if monitor else None, mode="monitor" if monitor else "enforce",
                      code="unmanaged_key", reason=reason)
        return Answer("allow" if monitor else "deny", ctx.group if monitor else None,
                      ctx.messages if monitor else None, "unmanaged_key", reason, row.id,
                      row.mode, None, row.would_decision)

    if (reason := inactive_reason(agent)) is not None:
        row = _record(session, agent=agent, ctx=ctx, decision="deny", mode="enforce", code=INACTIVE_CODE,
                      reason=reason)
        return Answer("deny", None, None, INACTIVE_CODE, reason, row.id, "enforce", None)

    org, org_row = current(session)
    from app.control import governance_spec
    from app.control.governance import mode_with_floor

    # add-external-agent-policy-specs: the governance revision this call is decided under - the active one, or the
    # staged one under a valid test grant
    resolved = governance_spec.resolve(session, agent, ctx.test_grant)
    gov = resolved.spec
    mode = mode_with_floor(gov.enforcement_mode, org)
    level = gov.data_classification
    classification = classify_level(level, org.policies, _text(ctx.messages), declared=ctx.declared)

    key, ref = resolve_key(agent, ctx.group)
    if key is None:
        reason = f"model group '{ctx.group}' is not one of agent '{agent.name}''s own"
        return _answer(session, agent, ctx, mode, ControlDecision("deny", None, None, classification.level,
                                                                  "group_not_owned", reason),
                       classification, org_row.version, model=None, provider=None, resolved=resolved)

    models = effective_declared_models(agent)
    tag_cache: dict[str, set] = {}

    def ref_of(k: str) -> str | None:
        if k.endswith("#fallback"):
            entry = models.get(k[: -len("#fallback")])
            return declared_model_fallback_ref(entry) if entry is not None else None
        entry = models.get(k)
        return declared_model_ref(entry) if entry is not None else None

    def tags_of(k: str) -> set:
        if k not in tag_cache:
            r = ref_of(k)
            tag_cache[k] = provider_tags(session, r)[0] if r else set()
        return tag_cache[k]

    def allowed(k: str) -> bool:
        return tags_allowed(org, classification.level, tags_of(k))

    def fallback_key(k: str) -> str | None:
        base = k[: -len("#fallback")] if k.endswith("#fallback") else k
        if base not in gov.policy_fallbacks:
            return None
        return governance_spec.candidate_fallback_key(agent, base, resolved) or f"{base}{POLICY_SUFFIX}"

    engine = PolicyEngine(org.policies, list(gov.policies))
    d = decide(key, ctx.messages, classification=classification.level, allowed=allowed, fallback_key=fallback_key,
               model_of=ref_of, engine=engine, baseline_version=org_row.version, hooks=("input", "pre_model"))
    limits = budgets.effective(gov.budgets, org.budget_caps)
    if d.allowed:
        refusal = budgets.check(session, agent.id, ctx.turn, limits)
        if refusal is not None:
            d = ControlDecision("deny", None, None, classification.level, "budget_exceeded", refusal.reason,
                                records=d.records)
    target_ref = ref_of(d.key) if d.key else ref
    return _answer(session, agent, ctx, mode, d, classification, org_row.version, model=target_ref,
                   provider=_provider_name(tags_of(d.key or key), target_ref), budget_caps=limits, resolved=resolved)


def _answer(session: Session, agent: Agent, ctx: CallContext, mode: str, d: ControlDecision, classification,
            baseline_version: int, *, model: str | None, provider: str | None, budget_caps=None,
            resolved=None) -> Answer:
    slug = agent_slug(agent.name)
    monitor = mode == "monitor"
    applied = "allow" if monitor else d.decision
    group = ctx.group if monitor else (f"{slug}__{d.key}" if d.key and "#" not in d.key else
                                       ctx.group if d.key else None)
    messages = ctx.messages if monitor else d.messages
    if applied != "deny" and budget_caps is not None:
        budgets.check_and_reserve(session, agent.id, ctx.turn, budget_caps)
    row = _record(session, agent=agent, ctx=ctx, decision=applied, would_decision=d.decision if monitor else None,
                  mode=mode, code=d.code, reason=d.reason, classification=classification, model=model,
                  provider=provider, records=d.records, baseline_version=baseline_version, resolved=resolved)
    return Answer(applied, group if applied != "deny" else None, messages if applied != "deny" else None, d.code,
                  d.reason, row.id, mode, classification.level, row.would_decision,
                  extra={"substituted_from": d.substituted_from,
                         # add-external-agent-policy-specs D7: what the policies redacted - counts, never text
                         "redactions": redactions(d.records),
                         "redactions_header": redactions_header(redactions(d.records)),
                         "governance_revision": resolved.revision if resolved is not None else None,
                         "test_grant": resolved.grant if resolved is not None else None,
                         # why the call got its level, in the hosted traces' own format ("agent,policy:pii-confidential")
                         # - the guard returns it to the agent in a response header for its spans
                         "classification_reasons": ",".join(classification.reason_labels()),
                         "classification_caller": classification.declared,
                         # the personal-data types a `pii` policy found - names only, never values
                         "classification_pii_types": ",".join(classification.pii_types()) or None,
                         "classification_caller_ignored": any(i.get("source") == "caller"
                                                              for i in classification.ignored)})


def redactions(records) -> list[dict]:
    """`[{hook, policy_id, source, type, count}]` for every redaction in a decision's policy records - the counts a
    trace shows, never the matched or replaced text (add-external-agent-policy-specs D7)."""
    # a policy redacts each message separately: sum its counts per (hook, policy, source, type)
    totals: dict[tuple, int] = {}
    for r in records or ():
        d = r.as_dict() if hasattr(r, "as_dict") else dict(r)
        if d.get("decision") != "redact":
            continue
        meta = d.get("meta") or {}
        counts = (meta.get("counts") or {t: 1 for t in meta.get("types") or []}
                  or {"pattern": len(meta.get("patterns") or []) or 1})
        for typ, count in counts.items():
            key = (d.get("hook"), d.get("policy_id"), d.get("source"), typ)
            totals[key] = totals.get(key, 0) + int(count or 0)
    return [{"hook": h, "policy_id": p, "source": s, "type": t, "count": n}
            for (h, p, s, t), n in sorted(totals.items(), key=lambda kv: tuple(str(x) for x in kv[0]))]


def redactions_header(items: list[dict]) -> str | None:
    """The compact form for the `x-eval-policy-redactions` header and the `harness.policy.redactions` span attribute:
    `pre_model:request-pii:agent:email=1,person=1;...`."""
    groups: dict[tuple, list[str]] = {}
    for i in items or []:
        groups.setdefault((i["hook"], i["policy_id"], i["source"]), []).append(f"{i['type']}={i['count']}")
    return ";".join(f"{h}:{p}:{s}:{','.join(v)}" for (h, p, s), v in groups.items()) or None


def record_usage(session: Session, decision_id: int, *, tokens: int | None, cost: float | None,
                 model: str | None = None) -> bool:
    row = session.get(LedgerRow, decision_id)
    if row is None:
        return False
    row.tokens = (row.tokens or 0) + int(tokens or 0) if tokens is not None else row.tokens
    row.cost = (row.cost or 0.0) + float(cost or 0.0) if cost is not None else row.cost
    if model and not row.model:
        row.model = model
    if row.agent_id is not None:
        budgets.record_usage(session, row.agent_id, row.turn_external_id, tokens=tokens, cost=cost)
    session.flush()
    return True
