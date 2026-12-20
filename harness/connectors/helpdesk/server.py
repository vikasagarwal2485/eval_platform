"""Reference helpdesk MCP connector (add-human-handoff-ledger task 5.3).

One tool, `create_ticket(handoff_id, destination, reason, conversation, ...)`: stores a ticket in a small SQLite file
(`HELPDESK_DB`, default `data/helpdesk.db`) and returns `{"id": "HD-<n>", ...}`. It stands in for a contact-centre or
ticketing system so the human hand-off ledger runs end to end anywhere: the platform delivers a hosted agent's
hand-off here, keeps the `HD-<n>` reference on the hand-off, and `scripts/helpdesk_events.py` reports what happened
to the ticket afterwards.

Registered by `make harness-seed` as the `helpdesk` connector:

    python -m harness.connectors.helpdesk.server      # (run from the repository root; spawned by the platform)
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from mcp.server.mcpserver import MCPServer

DEFAULT_DB = Path(__file__).resolve().parents[3] / "data" / "helpdesk.db"
SCHEMA = """CREATE TABLE IF NOT EXISTS ticket (
    n INTEGER PRIMARY KEY AUTOINCREMENT, handoff_id TEXT, session_id TEXT, trace_id TEXT, destination TEXT,
    channel TEXT, traffic TEXT, reason TEXT, summary TEXT, conversation TEXT, created_at TEXT, run_id TEXT)"""


def db_path() -> Path:
    return Path(os.environ.get("HELPDESK_DB") or DEFAULT_DB)


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(SCHEMA)
    if "run_id" not in {r[1] for r in conn.execute("PRAGMA table_info(ticket)")}:
        conn.execute("ALTER TABLE ticket ADD COLUMN run_id TEXT")  # a ticket file from before run ids
    return conn


def create(handoff_id: str, destination: str, reason: str, conversation: str, *, session_id: str | None = None,
           trace_id: str | None = None, channel: str | None = None, traffic: str | None = None,
           summary: str | None = None, run_id: str | None = None, path: Path | None = None) -> dict:
    with connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO ticket (handoff_id, session_id, trace_id, destination, channel, traffic, reason, summary,"
            " conversation, created_at, run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (handoff_id, session_id, trace_id, destination, channel, traffic, reason, summary, conversation,
             datetime.now(UTC).isoformat(), run_id))
        n = cur.lastrowid
    return {"id": f"HD-{n}", "handoff_id": handoff_id, "destination": destination}


def find(ticket_id: str, path: Path | None = None) -> dict | None:
    n = int(ticket_id.removeprefix("HD-"))
    with connect(path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM ticket WHERE n = ?", (n,)).fetchone()
    return {**dict(row), "id": f"HD-{row['n']}"} if row else None


server = MCPServer("helpdesk")


@server.tool()
def create_ticket(handoff_id: str, destination: str, reason: str, conversation: str, session_id: str = "",
                  trace_id: str = "", channel: str = "", traffic: str = "", summary: str = "",
                  run_id: str = "") -> str:
    """Open a helpdesk ticket for a conversation handed to a person. Returns the ticket as JSON, `{"id": "HD-<n>"}`.
    `run_id` is the platform run that raised the hand-off: every event about the ticket sends it back."""
    return json.dumps(create(handoff_id, destination, reason, conversation, session_id=session_id or None,
                             trace_id=trace_id or None, channel=channel or None, traffic=traffic or None,
                             summary=summary or None, run_id=run_id or None))


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
