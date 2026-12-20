"""add-human-handoff-ledger (D10): a person's reply to a hand-off joins the customer's conversation

- `agent_turn.author` (`agent` | `person`, default `agent`): a reply turn is written by a person;
- `human_handoff_event.turn_external_id`: the turn a `replied` event's message became;
- `control_decision.kind` widened to 16 characters, for `handoff_reply`.

Revision ID: 0036
Revises: 0035
"""

import sqlalchemy as sa

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agent_turn") as batch:
        batch.add_column(sa.Column("author", sa.String(10), nullable=False, server_default="agent"))
    with op.batch_alter_table("human_handoff_event") as batch:
        batch.add_column(sa.Column("turn_external_id", sa.String(200), nullable=True))
    with op.batch_alter_table("control_decision") as batch:
        batch.alter_column("kind", type_=sa.String(16), existing_type=sa.String(10), existing_nullable=False)


def downgrade() -> None:
    op.execute("DELETE FROM agent_turn WHERE author = 'person'")
    op.execute("DELETE FROM control_decision WHERE kind = 'handoff_reply'")
    with op.batch_alter_table("control_decision") as batch:
        batch.alter_column("kind", type_=sa.String(10), existing_type=sa.String(16), existing_nullable=False)
    with op.batch_alter_table("human_handoff_event") as batch:
        batch.drop_column("turn_external_id")
    with op.batch_alter_table("agent_turn") as batch:
        batch.drop_column("author")
