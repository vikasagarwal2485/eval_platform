"""Human hand-offs (add-human-handoff-ledger; spec `human-handoff`).

An escalation of a turn from an agent to a person is a control-plane decision like a model, tool or route call
(design.md D2, D3): `decide_handoff` resolves the destination from the org baseline and the agent's `escalation`
block, scans the handover text for personal data, works out which types may be released unredacted (destination
allowance ∩ agent allowance, minus the org's `withhold`), applies the enforcement mode, and records two rows - a
`control_decision` of kind `handoff` and a `human_handoff` row that later carries delivery and outcome events.

Neither row, nor anything else the platform stores, holds the handover text or a personal-data value: only types,
counts and the redacted summary. The text exists in memory while it is scanned and in what is returned to the caller
for delivery (with every withheld type redacted).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from app.control.classification import RequestClassification, rank
from app.harness.policies.builtin import find_pii
from app.harness.spec import Escalation
from app.models import Agent, ControlDecision, HumanHandoff, utcnow

log = logging.getLogger(__name__)

ALL_PII_TYPES: tuple[str, ...] = ("email", "phone", "card", "ip", "national_id", "person", "address")

# Codes of a denied hand-off.
UNKNOWN_DESTINATION = "unknown_destination"
DESTINATION_NOT_ALLOWED = "destination_not_allowed"
ABOVE_DESTINATION = "classification_above_destination"
NO_PLATFORM_DELIVERY = "no_platform_delivery"
DETECTION_FAILED = "pii_detection_failed"
UNAVAILABLE = "control_plane_unavailable"
INACTIVE = "agent_paused"


@dataclass
class HandoffOutcome:
    """What the caller needs to deliver (or refuse) a hand-off."""

    id: str | None  # None only when the control plane could not record anything (fail closed)
    decision: str  # allow | redact | deny - what applies
    code: str | None
    reason: str
    mode: str  # enforce | monitor | harness
    would_decision: str | None = None  # monitor mode: what enforce would have decided
    destination: Any = None  # the org-baseline Destination, when known
    found: dict[str, int] = field(default_factory=dict)
    released: list[str] = field(default_factory=list)
    withheld: list[dict] = field(default_factory=list)  # [{type, by}]
    text: str | None = None  # the handover text to deliver, withheld types redacted; None when denied
    decision_id: int | None = None
    classification: str | None = None

    @property
    def denied(self) -> bool:
        return self.decision == "deny"

    def as_dict(self) -> dict[str, Any]:
        return {
            "handoff_id": self.id, "decision": self.decision, "would_decision": self.would_decision,
            "code": self.code, "reason": self.reason, "mode": self.mode,
            "destination": self.destination.id if self.destination is not None else None,
            "channel": self.destination.channel if self.destination is not None else None,
            "classification": self.classification, "found": self.found, "released": self.released,
            "withheld": self.withheld, "decision_id": self.decision_id,
            **({"text": self.text} if self.text is not None else {}),
        }


def redact_all(text: str) -> str:
    """`text` with every personal-data type redacted - what the platform may store (a summary, a reason, a note).
    Falls back to the pattern-based types when names and addresses cannot be detected."""
    from app.harness.policies.entities import DetectionFailed

    try:
        return find_pii(text or "", list(ALL_PII_TYPES))[0]
    except DetectionFailed:
        return find_pii(text or "", [t for t in ALL_PII_TYPES if t not in ("person", "address")])[0]


def _withheld_by(t: str, destination, escalation: Escalation | None, org_withhold: set[str]) -> str | None:
    """Who withholds type `t` - `org`, `destination` or `agent` - or None when it is released."""
    if t in org_withhold:
        return "org"
    if t not in destination.unredacted:
        return "destination"
    if escalation is None or t not in escalation.release:
        return "agent"
    return None


def decide_handoff(
    session: Session,
    agent: Agent,
    *,
    runtime: str,
    destination_id: str,
    reason: str,
    text: str,
    escalation: Escalation | None,
    classification: RequestClassification | None,
    mode: str,
    summary: str = "",
    trigger: str = "tool",
    turn: str | None = None,
    session_id: str | None = None,
    trace_id: str | None = None,
    run_id: str | None = None,
    traffic: str = "live",
    revision: int | None = None,
    resolved=None,
    org=None,
) -> HandoffOutcome:
    """Decides and records one hand-off. `mode` is `harness` for a hosted agent (always enforced), else the external
    agent's effective `enforce` / `monitor`. Never raises for a policy outcome; when the decision itself cannot be
    made (the baseline cannot be read) an enforced agent is refused (fail closed) and a monitored one proceeds."""
    enforced = mode != "monitor"
    try:
        if org is None:
            from app.harness.org_policy import current

            org, org_row = current(session)
            baseline_version = org_row.version
        else:
            baseline_version = None
    except Exception as exc:  # noqa: BLE001 - any failure to decide is a refusal for an enforced agent
        log.warning("hand-off for agent %s could not be decided: %s", agent.id, exc)
        if enforced:
            return HandoffOutcome(None, "deny", UNAVAILABLE, "the control plane could not decide this hand-off",
                                  mode)
        return HandoffOutcome(None, "allow", None, "monitor mode: the control plane could not decide this hand-off",
                              mode, text=text)

    level = classification.level if classification is not None else None
    dest = org.destination(destination_id)
    code: str | None = None
    why = ""
    found: dict[str, int] = {}
    if agent.status == "paused":
        code, why = INACTIVE, f"agent '{agent.name}' is inactive"
    elif dest is None:
        code, why = UNKNOWN_DESTINATION, f"no human hand-off destination '{destination_id}' is declared"
    elif escalation is None or destination_id not in escalation.destinations:
        code, why = DESTINATION_NOT_ALLOWED, f"agent '{agent.name}' may not hand off to '{destination_id}'"
    elif level is not None and rank(level) > rank(dest.max_classification):
        code, why = ABOVE_DESTINATION, (f"the request is classified '{level}', above '{dest.id}''s ceiling "
                                        f"'{dest.max_classification}'")
    elif runtime == "hosted" and dest.delivery_tool() is None:
        code, why = NO_PLATFORM_DELIVERY, f"destination '{dest.id}' is delivered by the agent, not the platform"

    from app.harness.policies.entities import DetectionFailed

    if code is None:
        try:
            found = find_pii(text, list(ALL_PII_TYPES))[1]
        except DetectionFailed:
            code, why = DETECTION_FAILED, "names and addresses could not be checked, so nothing is released"

    org_withhold = set(org.human_handoff.withhold) if org.human_handoff is not None else set()
    released: list[str] = []
    withheld: list[dict] = []
    if dest is not None and code not in (UNKNOWN_DESTINATION,):
        for t in sorted(found):
            by = _withheld_by(t, dest, escalation, org_withhold)
            if by is None:
                released.append(t)
            else:
                withheld.append({"type": t, "by": by})

    decided = "deny" if code is not None else ("redact" if withheld else "allow")
    if decided == "allow":
        why = f"released {', '.join(released)}" if released else "no personal data found"
    elif decided == "redact":
        why = (f"withheld {', '.join(w['type'] for w in withheld)}"
               + (f"; released {', '.join(released)}" if released else ""))

    applied, would = decided, None
    if not enforced and decided != "allow":
        applied, would = "allow", decided
        why = f"monitor mode: would {decided} ({why})"

    out_text: str | None = None
    if applied != "deny":
        if applied == "redact":
            out_text = find_pii(text, [w["type"] for w in withheld])[0]
        else:
            out_text = text

    policies = ([{"type": t, "released": True, "count": found.get(t, 0)} for t in released]
                + [{"type": w["type"], "released": False, "withheld_by": w["by"], "count": found.get(w["type"], 0)}
                   for w in withheld])
    row = ControlDecision(
        agent_id=agent.id, runtime=runtime, kind="handoff", turn_external_id=turn, session_external_id=session_id,
        group=destination_id, provider=dest.channel if dest is not None else None, decision=applied,
        would_decision=would, mode=mode, code=code if applied == "deny" or would == "deny" else None, reason=why,
        classification=level, reasons=classification.as_dict() if classification is not None else {},
        policies=policies, baseline_version=baseline_version,
        governance_revision=revision if runtime != "hosted" else None,
        test_grant=resolved.grant if resolved is not None else None, ts=utcnow())
    session.add(row)
    session.flush()
    handoff = HumanHandoff(
        id=uuid.uuid4().hex, decision_id=row.id, agent_id=agent.id, runtime=runtime, run_id=run_id,
        turn_external_id=turn, session_external_id=session_id, trace_id=trace_id, traffic=traffic,
        destination=destination_id, channel=dest.channel if dest is not None else "-",
        reason=redact_all(reason)[:2000], summary=redact_all(summary)[:4000], trigger=trigger, decision=applied,
        would_decision=would, mode=mode, code=row.code, classification=level, found=found, released=released,
        withheld=withheld, revision=revision, delivery="denied" if applied == "deny" else "pending",
        delivered_by="platform" if runtime == "hosted" else "agent", created_at=utcnow())
    session.add(handoff)
    session.flush()
    return HandoffOutcome(handoff.id, applied, row.code, why, mode, would, dest, found, released, withheld, out_text,
                          row.id, level)


# ------------------------------------------------------------------ external agents (design.md D3)
def external_classification(session: Session, agent: Agent, own: str, policies, text: str, turn: str | None):
    """An external hand-off's classification: the strictest the control plane recorded for the turn's calls, the
    agent's own level, and every `classify_as` policy (org first, then the agent's) matching the handover text."""
    from sqlalchemy import select

    from app.control.classification import classify_level, strictest

    found = classify_level(own, policies, text)
    if turn:
        recorded = [c for c in session.scalars(select(ControlDecision.classification).where(
            ControlDecision.agent_id == agent.id, ControlDecision.turn_external_id == turn,
            ControlDecision.kind != "handoff")) if c]
        level = strictest(found.level, *recorded)
        if level != found.level:
            found.reasons.append({"source": "turn", "level": level})
            found.level = level
    return found


def decide_external(session: Session, agent: Agent, *, destination: str, reason: str, text: str, summary: str,
                    turn: str | None, session_id: str | None, trace_id: str | None,
                    test_grant: str | None) -> HandoffOutcome:
    """An external agent's hand-off request (`POST /api/control/v1/handoff`), under the governance revision a
    call of the agent is decided by (a staged one under a valid test grant)."""
    from app.control import governance_spec
    from app.control.governance import mode_with_floor
    from app.harness.org_policy import current

    try:
        org, _row = current(session)
        resolved = governance_spec.resolve(session, agent, test_grant)
    except Exception as exc:  # noqa: BLE001 - cannot decide: an enforced agent is refused
        log.warning("external hand-off for agent %s could not be decided: %s", agent.id, exc)
        if (agent.enforcement_mode or "enforce") != "monitor":
            return HandoffOutcome(None, "deny", UNAVAILABLE, "the control plane could not decide this hand-off",
                                  "enforce")
        return HandoffOutcome(None, "allow", None, "monitor mode: the control plane could not decide this hand-off",
                              "monitor", text=text)
    gov = resolved.spec
    mode = mode_with_floor(gov.enforcement_mode, org)
    classification = external_classification(session, agent, gov.data_classification,
                                              [*org.policies, *gov.policies], text, turn)
    return decide_handoff(
        session, agent, runtime="external", destination_id=destination, reason=reason, text=text,
        escalation=gov.escalation, classification=classification, mode=mode, summary=summary, trigger="sdk",
        turn=turn, session_id=session_id, trace_id=trace_id, traffic="test" if resolved.test else "live",
        revision=resolved.revision, resolved=resolved)


def report_reference(session: Session, agent: Agent, handoff_id: str, ref: str) -> HumanHandoff:
    """An external agent reports the reference its own delivery produced (a ticket, a case, a thread)."""
    h = session.get(HumanHandoff, handoff_id)
    if h is None or h.agent_id != agent.id:
        raise LookupError(handoff_id)
    if h.decision == "deny":
        raise ValueError("a denied hand-off was never delivered")
    h.external_ref = ref[:200]
    h.delivery = "reported"
    session.flush()
    return h


# ------------------------------------------------------------------ destination tokens (design.md D6)
def rotate_token(session: Session, destination_id: str, *, actor: str) -> str:
    """Issues (or replaces) a destination's outcome-reporting token: returned once, stored as a hash, audited. The
    old token stops working at once."""
    from app.core.tokens import display_prefix, generate_token, hash_token
    from app.harness import audit
    from app.harness.org_policy import current_baseline
    from app.models import HandoffDestinationToken

    if current_baseline(session).destination(destination_id) is None:
        raise LookupError(destination_id)
    raw = generate_token()
    row = session.get(HandoffDestinationToken, destination_id)
    if row is None:
        row = HandoffDestinationToken(destination=destination_id, token_hash=hash_token(raw),
                                      token_prefix=display_prefix(raw))
        session.add(row)
    else:
        row.token_hash, row.token_prefix = hash_token(raw), display_prefix(raw)
    row.rotated_at, row.rotated_by = utcnow(), actor
    session.flush()
    audit.record(session, actor=actor, action="handoff_destination.rotate_token", target_type="handoff_destination",
                 target_id=destination_id, details={"destination": destination_id, "token_prefix": row.token_prefix})
    return raw


def destination_for_token(session: Session, raw: str | None) -> str | None:
    """The destination a reporting token belongs to (constant-time compare), or None."""
    from sqlalchemy import select

    from app.core.tokens import display_prefix, verify_token
    from app.models import HandoffDestinationToken

    if not raw:
        return None
    for row in session.scalars(select(HandoffDestinationToken).where(
            HandoffDestinationToken.token_prefix == display_prefix(raw))):
        if verify_token(raw, row.token_hash):
            return row.destination
    return None


def token_status(session: Session) -> dict[str, dict]:
    """Per destination: whether a token was issued, its display prefix and when it was last rotated."""
    from sqlalchemy import select

    from app.models import HandoffDestinationToken

    return {r.destination: {"token_prefix": r.token_prefix, "rotated_at": _iso(r.rotated_at),
                            "rotated_by": r.rotated_by}
            for r in session.scalars(select(HandoffDestinationToken))}


# ------------------------------------------------------------------ outcome events (spec: "Outcome events ...")
EVENT_TYPES = ("delivered", "picked_up", "info_requested", "reassigned", "resolved", "closed", "shared_onward",
               "replied")
RECIPIENT_CATEGORIES = ("internal_team", "processor", "third_party", "authority")
NOTE_MAX = 500
REPLY_MAX = 4000


class HandoffConflict(Exception):
    """The event cannot apply to this hand-off as it stands (a reply to a refused hand-off)."""


class RunMismatch(Exception):
    """An event named a run other than the one that raised the hand-off."""


def record_event(session: Session, handoff_id: str, destination: str, *, type: str,
                 recipient_category: str | None = None, types: list[str] | None = None,
                 external_ref: str | None = None, note: str | None = None, ts=None, message: str | None = None,
                 run_id: str | None = None, hub=None):
    """Appends an outcome a destination reported. Raises `LookupError` (unknown hand-off), `PermissionError`
    (another destination's hand-off), `ValueError` (a malformed event) or `HandoffConflict` (a reply to a refused
    hand-off). The note is scanned for personal data and every value found is redacted before it is stored.

    A `replied` event carries the person's `message` for the customer: it becomes a person-authored turn of the agent
    that raised the hand-off (`record_reply`), and the event keeps only that turn's id (design.md D10).

    `run_id` is the run the hand-off was delivered from, as the payload carried it: a reply to a hosted hand-off must
    send it back (else `ValueError`), and any event that sends one must match (else `RunMismatch`) - so a reply can
    only reach the run, agent and session that asked for it."""
    from app.models import HumanHandoffEvent

    h = session.get(HumanHandoff, handoff_id)
    if h is None:
        raise LookupError(handoff_id)
    if h.destination != destination:
        raise PermissionError(handoff_id)
    if type not in EVENT_TYPES:
        raise ValueError(f"unknown event type '{type}'")
    if run_id is not None and run_id != h.run_id:
        raise RunMismatch(f"hand-off {handoff_id} was not raised by run {run_id}")
    if type == "replied" and h.run_id and run_id is None:
        raise ValueError("a replied event to a hosted hand-off needs the run_id the hand-off was delivered with")
    if type == "shared_onward":
        if recipient_category not in RECIPIENT_CATEGORIES:
            raise ValueError(f"a shared_onward event needs a recipient_category ({', '.join(RECIPIENT_CATEGORIES)})")
        bad = [t for t in types or [] if t not in ALL_PII_TYPES]
        if bad:
            raise ValueError(f"unknown personal-data type(s): {', '.join(bad)}")
    elif recipient_category is not None or types:
        raise ValueError("recipient_category and types belong to a shared_onward event only")
    if note is not None and len(note) > NOTE_MAX:
        raise ValueError(f"a note may hold at most {NOTE_MAX} characters")
    if type == "replied":
        if not (message or "").strip():
            raise ValueError("a replied event needs a message")
        if len(message) > REPLY_MAX:
            raise ValueError(f"a reply may hold at most {REPLY_MAX} characters")
        if h.decision == "deny":
            raise HandoffConflict("this hand-off was refused, so nobody can reply to it")
    elif message is not None:
        raise ValueError("a message belongs to a replied event only")
    event = HumanHandoffEvent(handoff_id=handoff_id, type=type, recipient_category=recipient_category,
                              types=sorted(set(types or [])), external_ref=(external_ref or None),
                              note=redact_all(note) if note else None, ts=ts or utcnow(), received_at=utcnow())
    if type == "replied":
        event.turn_external_id = record_reply(session, h, message, hub=hub).external_id
    session.add(event)
    if external_ref and not h.external_ref:
        h.external_ref = external_ref[:200]
    if type == "delivered" and h.delivery in ("pending", "reported"):
        h.delivery = "delivered"
    session.flush()
    return event


def _output_engine(session: Session, agent: Agent):
    """The customer-facing agent's `output` policies: the org baseline's, then its own (a hosted agent's active
    spec, an external agent's governance spec)."""
    from app.harness.org_policy import current_baseline
    from app.harness.policies import PolicyEngine

    org = current_baseline(session)
    own: list = []
    if (agent.runtime or "external") == "hosted":
        from app.harness.runtime import active_revision
        from app.harness.spec import AgentSpec

        rev = active_revision(session, agent.id)
        if rev is not None:
            own = list(AgentSpec.model_validate(rev.spec).policies)
    else:
        from app.control import governance_spec

        own = list(governance_spec.resolve(session, agent).spec.policies)
    return PolicyEngine(org.policies, own)


def record_reply(session: Session, h: HumanHandoff, message: str, *, hub=None):
    """design.md D10: appends the person's reply to the conversation of the agent that raised the hand-off - its
    session, after the escalated turn - as a turn written by a person, stores it with that agent's `output` policies
    applied, and records a `handoff_reply` decision. A router that routed the request gets no copy: its next turn
    reads the reply through the run chain (`history.prior_exchanges`). The turn is never evaluated."""
    from app import repo
    from app.core.events import agent_channel

    session_external_id, traffic = h.session_external_id, h.traffic or "live"
    agent = session.get(Agent, h.agent_id)
    engine = _output_engine(session, agent)
    result = engine.run("output", message)
    found = [d for d in engine.decisions if d.hook == "output" and d.decision != "allow"]
    if result.denied is not None:
        stored, decided = f"[reply withheld: denied by policy '{result.denied.policy_id}']", "deny"
    else:
        stored, decided = result.text, ("redact" if result.text != message else "allow")
    now = utcnow()
    sess_row = repo.get_or_create_agent_session(session, agent, session_external_id)
    turn = repo.get_or_create_turn(session, agent, sess_row, f"reply-{uuid.uuid4().hex}")
    turn.author, turn.input, turn.output, turn.status = "person", "", stored, "ok"
    turn.started_at = turn.ended_at = now
    turn.latency_ms = 0.0
    if traffic != "live":
        turn.traffic = "test"
    turn.governance_detail = {**(turn.governance_detail or {}), "handoff_id": h.id, "replied_by": h.destination}
    policies = [{"policy_id": d.policy_id, "source": d.source, "decision": d.decision,
                 "types": list((d.meta or {}).get("types") or []), "counts": dict((d.meta or {}).get("counts") or {})}
                for d in found]
    session.add(ControlDecision(
        agent_id=agent.id, runtime=agent.runtime or "external", kind="handoff_reply",
        turn_external_id=turn.external_id, session_external_id=session_external_id, group=h.destination,
        provider=h.channel, decision=decided, mode="enforce", reason=f"reply to hand-off {h.id}",
        classification=h.classification, policies=policies, ts=now))
    session.flush()
    if hub is not None and turn.traffic != "test":
        channel = agent_channel(agent.id)
        hub.publish(channel, "turn_started", {"turn_id": turn.id, "input": "", "traffic": turn.traffic,
                                              "author": "person"})
        hub.publish(channel, "turn_finished", {"turn_id": turn.id, "status": "ok", "traffic": turn.traffic,
                                               "author": "person"})
    return turn


# ------------------------------------------------------------------ read models
def handoffs_for_turn(session: Session, turn) -> list[HumanHandoff]:
    from sqlalchemy import select

    return list(session.scalars(select(HumanHandoff).where(
        HumanHandoff.agent_id == turn.agent_id, HumanHandoff.turn_external_id == turn.external_id)
        .order_by(HumanHandoff.created_at)))


def descendant_runs(session: Session, roots: dict[str, Any]) -> dict[str, Any]:
    """Every run under the given runs (the runs themselves included), each mapped to its root's key - a router's
    run and the runs it routed to, however deep."""
    from sqlalchemy import select

    from app.models import HarnessRun

    out = dict(roots)
    frontier = list(roots)
    for _ in range(16):  # depth is bounded by the runtime's max hand-off depth; never loop forever on bad data
        if not frontier:
            break
        children = session.execute(select(HarnessRun.id, HarnessRun.parent_run_id)
                                   .where(HarnessRun.parent_run_id.in_(frontier))).all()
        frontier = [c for c, _ in children if c not in out]
        for child, parent in children:
            out.setdefault(child, out[parent])
    return out


def handoffs_by_turn(session: Session, agent_id: int, turn_external_ids: list[str]) -> dict[str, list[HumanHandoff]]:
    """The hand-offs to a person that each turn ended in: its own (raised by this agent on this turn) and, for a
    router, those raised by an agent it routed to while answering the turn. Keyed by the turn's external id."""
    from sqlalchemy import select

    from app.models import HarnessRun

    ids = list(dict.fromkeys(turn_external_ids))
    if not ids:
        return {}
    found: dict[str, dict[str, HumanHandoff]] = {}
    for h in session.scalars(select(HumanHandoff).where(HumanHandoff.agent_id == agent_id,
                                                        HumanHandoff.turn_external_id.in_(ids))):
        found.setdefault(h.turn_external_id, {})[h.id] = h
    roots = dict(session.execute(select(HarnessRun.id, HarnessRun.turn_external_id).where(
        HarnessRun.agent_id == agent_id, HarnessRun.turn_external_id.in_(ids))).all())
    if roots:
        runs = descendant_runs(session, roots)
        for h in session.scalars(select(HumanHandoff).where(HumanHandoff.run_id.in_(list(runs)))):
            found.setdefault(runs[h.run_id], {})[h.id] = h
    return {k: sorted(v.values(), key=lambda h: h.created_at) for k, v in found.items()}


def handoffs_by_run(session: Session, run_ids: list[str]) -> dict[str, list[HumanHandoff]]:
    """The hand-offs to a person raised by each run or by any run under it (a router's run: its targets')."""
    from sqlalchemy import select

    if not run_ids:
        return {}
    runs = descendant_runs(session, {r: r for r in run_ids})
    out: dict[str, list[HumanHandoff]] = {}
    for h in session.scalars(select(HumanHandoff).where(HumanHandoff.run_id.in_(list(runs)))
                             .order_by(HumanHandoff.created_at)):
        out.setdefault(runs[h.run_id], []).append(h)
    return out


def handoff_briefs(session: Session, hs: list[HumanHandoff]) -> dict[str, dict[str, Any]]:
    """A one-line view of each hand-off for lists - who raised it (agent, run, turn), where it went, its ticket, its
    latest state and the turns its replies became - with the turn ids a page links to. Keyed by hand-off id."""
    from sqlalchemy import select

    from app.models import AgentTurn

    if not hs:
        return {}
    names = dict(session.execute(select(Agent.id, Agent.name).where(
        Agent.id.in_({h.agent_id for h in hs}))).all())
    raised = {(a, e): i for i, a, e in session.execute(select(AgentTurn.id, AgentTurn.agent_id, AgentTurn.external_id)
                                                       .where(AgentTurn.external_id.in_(
                                                           {h.turn_external_id for h in hs if h.turn_external_id})))}
    reply_ext = {e.turn_external_id for h in hs for e in h.events if e.type == "replied" and e.turn_external_id}
    replies = {e: (i, a) for i, a, e in session.execute(
        select(AgentTurn.id, AgentTurn.agent_id, AgentTurn.external_id).where(AgentTurn.external_id.in_(reply_ext)))
    } if reply_ext else {}
    out: dict[str, dict[str, Any]] = {}
    for h in hs:
        events = sorted(h.events, key=lambda e: e.ts)
        out[h.id] = {
            "id": h.id, "agent_id": h.agent_id, "agent_name": names.get(h.agent_id), "run_id": h.run_id,
            "turn_id": raised.get((h.agent_id, h.turn_external_id)), "destination": h.destination,
            "channel": h.channel, "decision": h.decision, "delivery": h.delivery, "external_ref": h.external_ref,
            "state": events[-1].type if events else ("refused" if h.decision == "deny" else h.delivery),
            "replies": [{"turn_id": replies[e.turn_external_id][0], "agent_id": replies[e.turn_external_id][1]}
                        for e in events if e.type == "replied" and e.turn_external_id in replies],
            "created_at": _iso(h.created_at),
        }
    return out


def handoff_view(session: Session, h: HumanHandoff) -> dict[str, Any]:
    """`handoff_out` for a page: each `replied` event also carries the reply as stored (the customer-facing agent's
    output policies applied) and the turn it became, so the agent that raised the hand-off shows what the person
    said without the reply being copied into its own conversation."""
    from sqlalchemy import select

    from app.models import AgentTurn

    out = handoff_out(h)
    ids = [e["reply_turn_id"] for e in out["events"] if e["type"] == "replied" and e["reply_turn_id"]]
    if ids:
        turns = {t.external_id: t for t in session.scalars(select(AgentTurn).where(AgentTurn.external_id.in_(ids)))}
        for e in out["events"]:
            t = turns.get(e["reply_turn_id"] or "")
            if e["type"] == "replied" and t is not None:
                e["reply"] = {"turn_id": t.id, "agent_id": t.agent_id, "message": t.output}
    return out


def agent_handoffs(session: Session, agent_id: int, *, traffic: str = "live", limit: int = 50) -> list[dict[str, Any]]:
    """The hand-offs an agent raised, for its Quality tab: each one's brief, reason, whether a person still owes the
    customer a reply (`waiting`), and how long it has waited or took. Waiting ones first, longest-waiting first; then
    the rest, newest first."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    hs = list(session.scalars(select(HumanHandoff).where(HumanHandoff.agent_id == agent_id,
                                                         HumanHandoff.traffic == traffic)
                              .order_by(HumanHandoff.created_at.desc()).limit(max(1, min(limit, 200)))))
    briefs = handoff_briefs(session, hs)
    now = datetime.now(UTC)

    def aware(dt):
        return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)

    rows = []
    for h in hs:
        b = briefs[h.id]
        created = aware(h.created_at)
        first = {}
        for e in sorted(h.events, key=lambda e: e.ts):
            first.setdefault(e.type, aware(e.ts))
        waiting = h.decision != "deny" and h.delivery == "delivered" and not ({"replied", "resolved"} & set(first))
        rows.append({
            **b, "reason": h.reason, "waiting": waiting,
            "waiting_minutes": (now - created).total_seconds() / 60 if waiting and created else None,
            "pickup_minutes": (first["picked_up"] - created).total_seconds() / 60
            if "picked_up" in first and created else None,
            "reply_minutes": (first["replied"] - created).total_seconds() / 60
            if "replied" in first and created else None,
        })
    rows.sort(key=lambda r: (not r["waiting"], -(r["waiting_minutes"] or 0) if r["waiting"] else 0))
    return rows


def _iso(dt) -> str | None:
    """SQLite hands back naive datetimes; every one stored here is UTC, so say so."""
    from datetime import UTC

    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).isoformat()


def handoff_out(h: HumanHandoff, *, with_events: bool = True) -> dict[str, Any]:
    out = {
        "id": h.id, "decision_id": h.decision_id, "agent_id": h.agent_id, "runtime": h.runtime, "run_id": h.run_id,
        "turn_id": h.turn_external_id, "session_id": h.session_external_id, "trace_id": h.trace_id,
        "traffic": h.traffic, "destination": h.destination, "channel": h.channel, "reason": h.reason,
        "summary": h.summary, "trigger": h.trigger, "decision": h.decision, "would_decision": h.would_decision,
        "mode": h.mode, "code": h.code, "classification": h.classification, "found": h.found or {},
        "released": h.released or [], "withheld": h.withheld or [], "revision": h.revision, "delivery": h.delivery,
        "delivered_by": h.delivered_by, "delivery_error": h.delivery_error, "external_ref": h.external_ref,
        "created_at": _iso(h.created_at),
    }
    if with_events:
        out["events"] = [event_out(e) for e in h.events]
    return out


def replies_out(session: Session, h: HumanHandoff) -> list[dict[str, Any]]:
    """The person's replies to a hand-off, as stored (the customer-facing agent's output policies applied)."""
    from sqlalchemy import select

    from app.models import AgentTurn

    ids = [e.turn_external_id for e in h.events if e.type == "replied" and e.turn_external_id]
    if not ids:
        return []
    turns = {t.external_id: t for t in session.scalars(select(AgentTurn).where(AgentTurn.external_id.in_(ids)))}
    return [{"turn_id": i, "message": turns[i].output, "ts": _iso(turns[i].ended_at)} for i in ids if i in turns]


def event_out(e) -> dict[str, Any]:
    return {"id": e.id, "type": e.type, "recipient_category": e.recipient_category, "types": e.types or [],
            "external_ref": e.external_ref, "note": e.note, "ts": _iso(e.ts),
            "reply_turn_id": getattr(e, "turn_external_id", None)}
