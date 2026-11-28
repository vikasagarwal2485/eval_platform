"""request data classification (add-classification-aware-model-routing, design.md D8)

Adds the run ledger's request classification and the reasons for it. Purely additive; downgrade drops both.

Revision ID: 0024
Revises: 0023
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("harness_run") as batch:
        batch.add_column(sa.Column("data_classification", sa.String(20), nullable=True))
        batch.add_column(sa.Column("classification_reasons", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("harness_run") as batch:
        batch.drop_column("classification_reasons")
        batch.drop_column("data_classification")
