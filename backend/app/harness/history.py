"""System-prompt composition and conversation history for hosted turns.

`compose_system_prompt` is the scripts' own helper (skills' instructions in declared order, then the base system
prompt, joined by blank lines; `None` when there is nothing), and `prior_exchanges` derives a session's history from
what was actually recorded (design.md D14): the session's prior *successful* turns, oldest first, capped at
`max_turns` with the oldest dropped first - exactly what the chatbot script's REPL keeps, since it appends only
successful exchanges. Live sessions read `agent_turn`; test-mode sessions read the run ledger, so test traffic never
touches live turns.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AgentSession, AgentTurn, HarnessRun


def compose_system_prompt(base_prompt: str | None, skill_instructions: list[str]) -> str | None:
    parts = [*skill_instructions, base_prompt] if base_prompt else list(skill_instructions)
    parts = [p for p in parts if p]
    return "\n\n".join(parts) if parts else None


def prior_exchanges(
    session: Session, *, agent_id: int, session_external_id: str, max_turns: int, traffic: str = "live"
) -> list[dict]:
    """The user/assistant messages of the session's prior successful turns (at most `max_turns` turns)."""
    if traffic == "live":
        sess = session.scalar(
            select(AgentSession).where(
                AgentSession.agent_id == agent_id, AgentSession.external_id == session_external_id
            )
        )
        if sess is None:
            return []
        rows = list(
            session.execute(
                select(AgentTurn.input, AgentTurn.output)
                .where(AgentTurn.session_id == sess.id, AgentTurn.status == "ok")
                .order_by(AgentTurn.seq.desc(), AgentTurn.id.desc())
                .limit(max_turns)
            )
        )
    else:
        rows = list(
            session.execute(
                select(HarnessRun.input, HarnessRun.output)
                .where(
                    HarnessRun.agent_id == agent_id,
                    HarnessRun.session_external_id == session_external_id,
                    HarnessRun.traffic == traffic,
                    HarnessRun.status == "ok",
                    HarnessRun.parent_run_id.is_(None),
                )
                .order_by(HarnessRun.started_at.desc())
                .limit(max_turns)
            )
        )
    messages: list[dict] = []
    for user, assistant in reversed(rows):
        messages += [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]
    return messages
