"""One model call's control-plane decision (add-shared-control-plane D2, D4).

The same function decides a hosted agent's call (from `RunContext.chat` / `classify`) and an external agent's call
(from the gateway guard, through `/api/control/v1/decide`):

1. **provider** - is the model's provider allowed for the request's classification? If not, the key's policy
   fallback when that is allowed (`substitute`), else a refusal (`deny`, code `provider_not_allowed`);
2. **policies** - the policy engine's hooks over the outgoing messages: a `deny` refuses (code `policy`), a
   `redact` replaces the matched text (`redact` when nothing was substituted).

Decisions are recorded in the policy engine's `Decision` shape, so a hosted run's recorded events are exactly what
they were before the control plane existed (D14). Budgets and the ledger are applied by the callers: the hosted
`BudgetMeter` / the external per-turn store, and the hosted run ledger / the control ledger.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.harness.policies import Decision, PolicyDenied, PolicyEngine

PROVIDER_POLICY_ID = "org_allowed_providers"
# Roles whose content an `input` hook sees on an external call: what the user (or a tool) supplied, never what the
# agent or the model wrote (design.md D4).
INPUT_ROLES = ("user", "tool")


@dataclass
class ControlDecision:
    decision: str  # allow | substitute | redact | deny
    key: str | None  # the declared key to call (the original, or its policy fallback); None when denied
    messages: list[dict] | None  # the outgoing messages after the policies; None when denied
    classification: str
    code: str | None = None  # why a call was denied: provider_not_allowed | policy | ...
    reason: str = ""
    substituted_from: str | None = None  # the model the fallback replaced
    records: list[Decision] = field(default_factory=list)  # every non-allow decision, in the engine's shape

    @property
    def allowed(self) -> bool:
        return self.decision != "deny"

    @property
    def denial(self) -> Decision | None:
        return next((d for d in reversed(self.records) if d.decision == "deny"), None)


def provider_record(decision: str, reason: str, *, classification: str, baseline_version: int | None,
                    **meta) -> Decision:
    return Decision("pre_model", PROVIDER_POLICY_ID, "org", decision, reason,
                    meta={"classification": classification, "baseline_version": baseline_version,
                          **{k: v for k, v in meta.items() if v is not None}})


def resolve_provider(
    key: str,
    *,
    classification: str,
    allowed: Callable[[str], bool],
    fallback_key: Callable[[str], str | None],
    model_of: Callable[[str], str | None],
    baseline_version: int | None,
) -> tuple[str | None, str | None, Decision | None]:
    """`(key to call, model it replaced, record)`: the key itself when allowed; its policy fallback when that is
    allowed (`substitute`); else `(None, None, deny)` - nothing may be sent."""
    if allowed(key):
        return key, None, None
    original = model_of(key)
    target = fallback_key(key)
    if target is not None and allowed(target):
        record = provider_record(
            "substitute",
            f"'{original or key}' is not allowed for {classification} data; using its policy fallback "
            f"'{model_of(target) or target}'",
            classification=classification, baseline_version=baseline_version,
            from_slot=key, from_model=original, to_slot=target, to_model=model_of(target))
        return target, original or key, record
    record = provider_record(
        "deny", f"no model of slot '{key}' is allowed for {classification} data by the org baseline"
        + (" (its policy fallback is not allowed either)" if target else " and it has no policy fallback"),
        classification=classification, baseline_version=baseline_version,
        from_slot=key, from_model=original, to_slot=target)
    return None, None, record


def apply_policies(engine: PolicyEngine, messages: list[dict], hooks: tuple[str, ...]) -> list[dict]:
    """The engine's `hooks` over the outgoing messages, in order (raises `PolicyDenied`). `pre_model` sees every
    message (as the hosted runtime always has); `input` only the user and tool messages."""
    out = messages
    for hook in hooks:
        if not engine.has(hook):
            continue
        if hook == "input":
            out = [{**m, "content": engine.check(hook, m.get("content") or "")}
                   if m.get("role") in INPUT_ROLES and isinstance(m.get("content"), str) else m for m in out]
        else:
            out = engine.check_messages(hook, out)
    return out


def decide(
    key: str,
    messages: list[dict],
    *,
    classification: str,
    allowed: Callable[[str], bool],
    fallback_key: Callable[[str], str | None],
    model_of: Callable[[str], str | None],
    engine: PolicyEngine,
    baseline_version: int | None,
    hooks: tuple[str, ...] = ("pre_model",),
    between: Callable[[], None] | None = None,
) -> ControlDecision:
    """Decides one model call (D4 steps 3-4). `between` runs after the provider step and before the policies - the
    hosted runtime's call-budget check, kept in its original place so a hosted turn's outcome never changes."""
    target, substituted_from, record = resolve_provider(
        key, classification=classification, allowed=allowed, fallback_key=fallback_key, model_of=model_of,
        baseline_version=baseline_version)
    records = [record] if record is not None else []
    for r in records:
        engine.record(r)
    if target is None:
        return ControlDecision("deny", None, None, classification, "provider_not_allowed", record.reason,
                               records=records)
    if between is not None:
        between()
    before = len(engine.decisions)
    try:
        outgoing = apply_policies(engine, messages, hooks)
    except PolicyDenied as exc:
        return ControlDecision("deny", None, None, classification, "policy", exc.decision.reason,
                               substituted_from=substituted_from, records=[*records, exc.decision])
    policy_records = engine.decisions[before:]
    redacted = any(d.decision == "redact" for d in policy_records)
    kind = "substitute" if substituted_from is not None else "redact" if redacted else "allow"
    reason = record.reason if record is not None else "; ".join(d.reason for d in policy_records if d.reason)
    return ControlDecision(kind, target, outgoing, classification, None, reason, substituted_from,
                           [*records, *policy_records])
