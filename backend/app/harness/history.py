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
                select(AgentTurn.id, AgentTurn.input, AgentTurn.output, AgentTurn.author, AgentTurn.governance_detail)
                .where(AgentTurn.session_id == sess.id, AgentTurn.status == "ok")
                .order_by(AgentTurn.seq.desc(), AgentTurn.id.desc())
                .limit(max_turns)
            )
        )
        # a router's conversation also holds the replies to hand-offs raised by the agents it routed to: recorded
        # under those agents, read here so the customer's next message sees them (add-human-handoff-ledger D10)
        rows = sorted([*rows, *_routed_replies(session, agent_id, session_external_id, max_turns)],
                      key=lambda r: r[0], reverse=True)[:max_turns]
        rows = [tuple(r[1:]) for r in rows]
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
        rows = [(user, assistant, None, None) for user, assistant in rows]  # the run ledger has no replies
    messages: list[dict] = []
    for user, assistant, author, detail in reversed(rows):
        if author == "person":
            # add-human-handoff-ledger (D10): a person's reply to a hand-off - one message, said by whom
            who = (detail or {}).get("replied_by") or "a person"
            messages.append({"role": "assistant", "content": f"[Reply from {who}] {assistant}"})
            continue
        messages += [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]
    return messages


def _routed_replies(session: Session, agent_id: int, session_external_id: str, limit: int) -> list[tuple]:
    """`(id, input, output, author, governance_detail)` of the person replies to hand-offs raised below this
    session's live runs - by an agent this one routed to."""
    from app.control.handoff import descendant_runs
    from app.models import HumanHandoff, HumanHandoffEvent

    roots = list(session.scalars(select(HarnessRun.id).where(
        HarnessRun.agent_id == agent_id, HarnessRun.session_external_id == session_external_id,
        HarnessRun.traffic == "live", HarnessRun.parent_run_id.is_(None))))
    if not roots:
        return []
    below = [r for r in descendant_runs(session, {r: r for r in roots}) if r not in set(roots)]
    if not below:
        return []
    ids = list(session.scalars(select(HumanHandoffEvent.turn_external_id)
                               .join(HumanHandoff, HumanHandoff.id == HumanHandoffEvent.handoff_id)
                               .where(HumanHandoff.run_id.in_(below), HumanHandoffEvent.type == "replied",
                                      HumanHandoffEvent.turn_external_id.is_not(None))))
    if not ids:
        return []
    return list(session.execute(
        select(AgentTurn.id, AgentTurn.input, AgentTurn.output, AgentTurn.author, AgentTurn.governance_detail)
        .where(AgentTurn.external_id.in_(ids), AgentTurn.author == "person", AgentTurn.status == "ok")
        .order_by(AgentTurn.id.desc()).limit(limit)))
