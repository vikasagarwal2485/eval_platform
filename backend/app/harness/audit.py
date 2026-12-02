"""The append-only control-plane audit log (spec `agent-harness-governance`, "Control-plane changes are audited").

`record` and `list_events` are the only functions over `harness_audit_event`: there is deliberately no update or
delete, here or in any API. `details` must never carry a secret value - callers pass names, ids, numbers and
verdicts only, and `record` drops any key that looks like a credential as a last line of defence.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import HarnessAuditEvent

_SECRETISH = ("key", "token", "secret", "password", "credential")


def _scrub(details: dict) -> dict:
    out: dict = {}
    for k, v in (details or {}).items():
        lowered = str(k).lower()
        # `credential_env` holds environment-variable *names* (references), which are safe to keep.
        if lowered == "credential_env":
            out[k] = v  # names on both sides, never values (validated at connector registration)
            continue
        if any(s in lowered for s in _SECRETISH):
            continue
        out[k] = _scrub(v) if isinstance(v, dict) else v
    return out


def record(
    session: Session,
    *,
    actor: str | None,
    action: str,
    target_type: str,
    target_id: str | int,
    details: dict | None = None,
) -> HarnessAuditEvent:
    """Appends one audit event. Does not commit - it joins the caller's transaction, so an audit event is stored
    if and only if the change it describes is."""
    event = HarnessAuditEvent(
        actor=(actor or "unknown")[:200],
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        details=_scrub(details or {}),
    )
    session.add(event)
    session.flush()
    return event


def list_events(
    session: Session,
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    action: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[HarnessAuditEvent]:
    q = select(HarnessAuditEvent)
    if target_type:
        q = q.where(HarnessAuditEvent.target_type == target_type)
    if target_id:
        q = q.where(HarnessAuditEvent.target_id == str(target_id))
    if action:  # an action or an action prefix, e.g. `agent.governance` (add-shared-control-plane)
        q = q.where((HarnessAuditEvent.action == action) | HarnessAuditEvent.action.startswith(f"{action}."))
    if since:
        q = q.where(HarnessAuditEvent.ts >= since)
    if until:
        q = q.where(HarnessAuditEvent.ts <= until)
    q = q.order_by(HarnessAuditEvent.id.desc()).offset(offset).limit(limit)
    return list(session.scalars(q))


def event_out(e: HarnessAuditEvent) -> dict:
    return {
        "id": e.id,
        "ts": e.ts.isoformat() if e.ts else None,
        "actor": e.actor,
        "action": e.action,
        "target_type": e.target_type,
        "target_id": e.target_id,
        "details": e.details,
    }
