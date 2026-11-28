from __future__ import annotations

from collections.abc import Iterator

from fastapi import Header, Request
from sqlalchemy.orm import Session


def get_actor(x_actor: str | None = Header(default=None)) -> str:
    """Who is making a control-plane change, for the harness audit log (add-config-first-agent-harness). The
    platform has no authentication, so this is whatever the caller states in `X-Actor`, or `unknown`."""
    actor = (x_actor or "").strip()
    return actor[:200] if actor else "unknown"


def get_session(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
