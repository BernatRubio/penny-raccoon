"""Groups remember which products their lowest total was of.

Revision ID: 3d8f6a2c4b17
Revises: 7c4e2a9b1d08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3d8f6a2c4b17"
down_revision: str | Sequence[str] | None = "7c4e2a9b1d08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing lowest totals have no item list, so each group starts afresh on its next check.
    with op.batch_alter_table("product_groups") as batch:
        batch.add_column(sa.Column("lowest_total_of", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("product_groups") as batch:
        batch.drop_column("lowest_total_of")
