"""add-human-handoff-ledger: human hand-offs, their outcome events and destination tokens

- `human_handoff`: one escalation of a turn to a person (types and counts released or withheld, never values);
- `human_handoff_event`: the append-only outcomes a destination reports;
- `handoff_destination_token`: each destination's outcome-reporting token, hashed;
- `turn_evaluation.target` (`answer` | `handoff`, default `answer`): a hand-off is judged apart from the answer, so
  the (turn, attempt) unique key gains the target.

Revision ID: 0035
Revises: 0034
"""

import sqlalchemy as sa

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "human_handoff",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("decision_id", sa.Integer, sa.ForeignKey("control_decision.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("agent_id", sa.Integer, sa.ForeignKey("agent.id", ondelete="CASCADE"), nullable=False),
        sa.Column("runtime", sa.String(10), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=True),
        sa.Column("turn_external_id", sa.String(200), nullable=True),
        sa.Column("session_external_id", sa.String(200), nullable=True),
        sa.Column("trace_id", sa.String(32), nullable=True),
        sa.Column("traffic", sa.String(10), nullable=False, server_default="live"),
        sa.Column("destination", sa.String(64), nullable=False),
        sa.Column("channel", sa.String(10), nullable=False),
        sa.Column("reason", sa.Text, nullable=False, server_default=""),
        sa.Column("summary", sa.Text, nullable=False, server_default=""),
        sa.Column("trigger", sa.String(20), nullable=False, server_default="tool"),
        sa.Column("decision", sa.String(10), nullable=False),
        sa.Column("would_decision", sa.String(10), nullable=True),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("code", sa.String(60), nullable=True),
        sa.Column("classification", sa.String(20), nullable=True),
        sa.Column("found", sa.JSON, nullable=False),
        sa.Column("released", sa.JSON, nullable=False),
        sa.Column("withheld", sa.JSON, nullable=False),
        sa.Column("revision", sa.Integer, nullable=True),
        sa.Column("delivery", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("delivered_by", sa.String(10), nullable=False),
        sa.Column("delivery_error", sa.Text, nullable=True),
        sa.Column("external_ref", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_human_handoff_agent_id", "human_handoff", ["agent_id"])
    op.create_index("ix_human_handoff_turn_external_id", "human_handoff", ["turn_external_id"])
    op.create_index("ix_human_handoff_agent_created", "human_handoff", ["agent_id", "created_at"])

    op.create_table(
        "human_handoff_event",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("handoff_id", sa.String(32), sa.ForeignKey("human_handoff.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("type", sa.String(20), nullable=False),
        sa.Column("recipient_category", sa.String(20), nullable=True),
        sa.Column("types", sa.JSON, nullable=False),
        sa.Column("external_ref", sa.String(200), nullable=True),
        sa.Column("note", sa.Text, nullable=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_human_handoff_event_handoff_id", "human_handoff_event", ["handoff_id"])

    op.create_table(
        "handoff_destination_token",
        sa.Column("destination", sa.String(64), primary_key=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("token_prefix", sa.String(8), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rotated_by", sa.String(200), nullable=True),
    )

    with op.batch_alter_table("turn_evaluation") as batch:
        batch.add_column(sa.Column("target", sa.String(10), nullable=False, server_default="answer"))
        batch.drop_constraint("uq_turn_evaluation_attempt", type_="unique")
        batch.create_unique_constraint("uq_turn_evaluation_attempt", ["turn_id", "target", "attempt_no"])


def downgrade() -> None:
    op.execute("DELETE FROM turn_evaluation WHERE target != 'answer'")
    with op.batch_alter_table("turn_evaluation") as batch:
        batch.drop_constraint("uq_turn_evaluation_attempt", type_="unique")
        batch.create_unique_constraint("uq_turn_evaluation_attempt", ["turn_id", "attempt_no"])
        batch.drop_column("target")
    op.drop_table("handoff_destination_token")
    op.drop_index("ix_human_handoff_event_handoff_id", table_name="human_handoff_event")
    op.drop_table("human_handoff_event")
    op.drop_index("ix_human_handoff_agent_created", table_name="human_handoff")
    op.drop_index("ix_human_handoff_turn_external_id", table_name="human_handoff")
    op.drop_index("ix_human_handoff_agent_id", table_name="human_handoff")
    op.drop_table("human_handoff")
