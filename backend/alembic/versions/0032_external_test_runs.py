"""external test runs: a ledger of external agents' Test console runs

Schema (openspec change `add-external-test-run-ledger`):
- `external_test_run` - one row per Test console run of an external agent (design.md D1);
- `control_test_grant.test_run_id` - the run a grant was issued for (a router's run also owns its hand-off grants);
- `agent_turn.test_grant_id` - the valid grant a turn was reported under, which links the turn to its run (D2).

No backfill: test turns from before this migration stay unlinked. Downgrade drops all three.

Revision ID: 0032
Revises: 0031
"""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "external_test_run",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("agent_id", sa.Integer(), sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor", sa.String(200), nullable=False, server_default="unknown"),
        sa.Column("requested_revision", sa.String(10), nullable=False),
        sa.Column("revision_id", sa.Integer(), nullable=True),
        sa.Column("governance_revision", sa.Integer(), nullable=True),
        sa.Column("input", sa.Text(), nullable=False, server_default=""),
        sa.Column("system_prompt", sa.Text(), nullable=True),
        sa.Column("skills", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="running"),
        sa.Column("returncode", sa.Integer(), nullable=True),
        sa.Column("stderr", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_external_test_run_agent_started", "external_test_run", ["agent_id", "started_at"])
    with op.batch_alter_table("control_test_grant") as b:
        b.add_column(sa.Column("test_run_id", sa.String(32), nullable=True))
        b.create_foreign_key("fk_control_test_grant_run", "external_test_run", ["test_run_id"], ["id"],
                             ondelete="CASCADE")
        b.create_index("ix_control_test_grant_test_run_id", ["test_run_id"])
    with op.batch_alter_table("agent_turn") as b:
        b.add_column(sa.Column("test_grant_id", sa.Integer(), nullable=True))
        b.create_foreign_key("fk_agent_turn_test_grant", "control_test_grant", ["test_grant_id"], ["id"],
                             ondelete="SET NULL")
        b.create_index("ix_agent_turn_test_grant_id", ["test_grant_id"])


def downgrade() -> None:
    with op.batch_alter_table("agent_turn") as b:
        b.drop_index("ix_agent_turn_test_grant_id")
        b.drop_constraint("fk_agent_turn_test_grant", type_="foreignkey")
        b.drop_column("test_grant_id")
    with op.batch_alter_table("control_test_grant") as b:
        b.drop_index("ix_control_test_grant_test_run_id")
        b.drop_constraint("fk_control_test_grant_run", type_="foreignkey")
        b.drop_column("test_run_id")
    op.drop_index("ix_external_test_run_agent_started", table_name="external_test_run")
    op.drop_table("external_test_run")
