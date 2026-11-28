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


def apply_ingest_events(session: Session, hub: EventHub, agent: Agent, events: list) -> IngestOutcome:
    """Validates and applies one batch of `turn.start`/`turn.end` events for `agent`. Raises
    `UnsupportedSchemaVersion` (whole batch) or `ValueError` (batch too large) exactly as `validate_batch` does;
    a malformed single event is reported in `rejected`. Does not commit - the caller owns the transaction."""
    result = validate_batch(events)
    outcome = IngestOutcome(rejected=[r.model_dump() for r in result.rejected])
    channel = agent_channel(agent.id)
    for event, was_truncated in zip(result.accepted, result.was_truncated, strict=True):
        sess_row = repo.get_or_create_agent_session(session, agent, event.session_id)
        turn = repo.get_or_create_turn(session, agent, sess_row, event.turn_id)
        outcome.turns.append(turn)
        if isinstance(event, TurnStartEvent):
            dup = repo.apply_turn_start(session, turn, event, was_truncated=was_truncated)
            if not dup:
                hub.publish(channel, "turn_started", {"turn_id": turn.id, "input": turn.input})
        elif isinstance(event, TurnEndEvent):
            dup = repo.apply_turn_end(session, turn, event, was_truncated=was_truncated)
            if not dup:
                hub.publish(channel, "turn_finished", {"turn_id": turn.id, "status": turn.status})
                if turn.status == "ok":
                    repo.maybe_queue_evaluation(session, agent, turn)
        else:  # pragma: no cover - validate_batch only yields the two known types
            dup = True
        if dup:
            outcome.duplicates += 1
        else:
            outcome.accepted += 1
    repo.touch_agent_liveness(session, agent)
    return outcome
