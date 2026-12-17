"""The per-event ingest loop shared by `POST /api/ingest/v1/events` and the hosted-agent recorder
(`add-config-first-agent-harness`, design.md D2).

Extracted unchanged from the HTTP route so a hosted turn goes through exactly the same storage, idempotency,
truncation, SSE publication, sampling/evaluation queueing and liveness update an externally run agent's events do -
there is one code path, so the two can never drift. Authentication, the paused check and HTTP error mapping stay in
the route; this function only applies an already-authorised batch for one agent.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app import repo
from app.core.events import EventHub, agent_channel
from app.models import Agent, AgentTurn
from app.traces.schemas import TurnEndEvent, TurnStartEvent, validate_batch


@dataclass
class IngestOutcome:
    accepted: int = 0
    duplicates: int = 0
    rejected: list[dict] = field(default_factory=list)
    # Every turn row this batch touched, in event order (duplicates included) - the hosted recorder reads the
    # turn id it just wrote from here; the HTTP route ignores it.
    turns: list[AgentTurn] = field(default_factory=list)

    def response(self) -> dict:
        return {"accepted": self.accepted, "duplicates": self.duplicates, "rejected": self.rejected}


def _traffic(session: Session, agent: Agent, test_grant: str | None) -> tuple[str, int | None, int | None]:
    """add-external-agent-policy-specs D6: `("test", staged-or-active revision)` for a batch carrying a valid test
    grant (or live-mode marker) for `agent`, otherwise `("live", active revision)`. A hosted agent's turns carry no
    governance revision (its runs record their spec revision); an invalid grant is simply live traffic. The third value
    is the valid grant's id, which links the turn to its external test run (add-external-test-run-ledger D2)."""
    if (agent.runtime or "external") == "hosted":
        return "live", None, None
    from app.control import governance_spec

    resolved = governance_spec.resolve(session, agent, test_grant)
    return ("test" if resolved.test else "live"), resolved.revision, resolved.grant_id


def apply_ingest_events(session: Session, hub: EventHub, agent: Agent, events: list, *,
                        test_grant: str | None = None) -> IngestOutcome:
    """Validates and applies one batch of `turn.start`/`turn.end` events for `agent`. Raises
    `UnsupportedSchemaVersion` (whole batch) or `ValueError` (batch too large) exactly as `validate_batch` does;
    a malformed single event is reported in `rejected`. Does not commit - the caller owns the transaction.

    `test_grant` (add-external-agent-policy-specs): a Test console spawn's grant. Its turns are test traffic - stored
    with the revision they ran under, never queued for evaluation and published as `test_turn_*` events, which the
    live feed does not show."""
    result = validate_batch(events)
    outcome = IngestOutcome(rejected=[r.model_dump() for r in result.rejected])
    channel = agent_channel(agent.id)
    traffic, revision, grant_id = _traffic(session, agent, test_grant) if result.accepted else ("live", None, None)
    prefix = "test_" if traffic == "test" else ""
    for event, was_truncated in zip(result.accepted, result.was_truncated, strict=True):
        sess_row = repo.get_or_create_agent_session(session, agent, event.session_id)
        turn = repo.get_or_create_turn(session, agent, sess_row, event.turn_id)
        if traffic == "test":
            turn.traffic = "test"  # a turn once reported under a grant stays test traffic
        if turn.test_grant_id is None and grant_id is not None:
            # its Test console run - a live-revision run's turns too, which stay live traffic (D9)
            turn.test_grant_id = grant_id
        if turn.governance_revision is None and revision is not None:
            turn.governance_revision = revision
        outcome.turns.append(turn)
        if isinstance(event, TurnStartEvent):
            dup = repo.apply_turn_start(session, turn, event, was_truncated=was_truncated)
            if not dup:
                hub.publish(channel, f"{prefix}turn_started", {"turn_id": turn.id, "input": turn.input,
                                                               "traffic": turn.traffic})
        elif isinstance(event, TurnEndEvent):
            dup = repo.apply_turn_end(session, turn, event, was_truncated=was_truncated)
            if not dup:
                # D8: the audit-only `output` check - never rejects or delays the event
                from app.control.output_audit import audit_output

                audit_output(session, agent, turn)
                hub.publish(channel, f"{prefix}turn_finished", {"turn_id": turn.id, "status": turn.status,
                                                                "traffic": turn.traffic})
                if turn.status == "ok" and turn.traffic != "test":
                    repo.maybe_queue_evaluation(session, agent, turn)
        else:  # pragma: no cover - validate_batch only yields the two known types
            dup = True
        if dup:
            outcome.duplicates += 1
        else:
            outcome.accepted += 1
    repo.touch_agent_liveness(session, agent)
    return outcome
