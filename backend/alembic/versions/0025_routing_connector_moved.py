"""routing-rules connector moved to harness/connectors/routing_mcp

The routing MCP server moved from `agents/routing_mcp` to `harness/connectors/routing_mcp`. A connector registered
with the old module (`-m routing_mcp.server`, run from `agents/`) is repointed at the new one, run from the repository
root with the backend's interpreter, like `kb-search`. Connectors registered any other way are left alone.
Downgrade restores the old form for the rows this repoints.

Revision ID: 0025
Revises: 0024
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

OLD = {"interpreter": "agents_venv", "args": ["-m", "routing_mcp.server"], "cwd": "agents"}
NEW = {"interpreter": "backend", "args": ["-m", "harness.connectors.routing_mcp.server"], "cwd": "."}


def _repoint(source: dict, target: dict) -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, config FROM harness_connector WHERE transport = 'mcp_stdio'")).fetchall()
    for row_id, raw in rows:
        config = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        if config.get("args") != source["args"]:
            continue
        config.update(target)
        conn.execute(sa.text("UPDATE harness_connector SET config = :config WHERE id = :id"),
                     {"config": json.dumps(config), "id": row_id})


def upgrade() -> None:
    _repoint(OLD, NEW)


def downgrade() -> None:
    _repoint(NEW, OLD)
