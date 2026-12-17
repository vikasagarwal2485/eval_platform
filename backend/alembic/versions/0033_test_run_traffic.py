"""Test console runs on the live revision are live traffic

Schema (openspec change `add-external-test-run-ledger`, design.md D9): a Test console run of an external agent's
live revision, with its own system prompt and skills, is a real live turn - shown in the live feed, evaluated and
counted, as a hosted agent's Live console turn is. A staged run, or one with a system prompt or skills override, stays
test traffic. The grant now says which:
- `control_test_grant.traffic` - `test` (the default: every grant issued before this migration) or `live`;
- `external_test_run.traffic` - the traffic its turns were recorded as.

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("control_test_grant") as b:
        b.add_column(sa.Column("traffic", sa.String(10), nullable=False, server_default="test"))
    with op.batch_alter_table("external_test_run") as b:
        b.add_column(sa.Column("traffic", sa.String(10), nullable=False, server_default="test"))


def downgrade() -> None:
    with op.batch_alter_table("external_test_run") as b:
        b.drop_column("traffic")
    with op.batch_alter_table("control_test_grant") as b:
        b.drop_column("traffic")
