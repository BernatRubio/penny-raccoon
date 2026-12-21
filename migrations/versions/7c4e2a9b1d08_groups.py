"""Groups: products bought together, with alerts on their total.

Revision ID: 7c4e2a9b1d08
Revises: 5b2c1f0a9d31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7c4e2a9b1d08"
down_revision: str | Sequence[str] | None = "5b2c1f0a9d31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

Money = sa.Numeric(12, 2)


def upgrade() -> None:
    op.create_table(
        "product_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("target_price", Money),
        sa.Column("drop_pct", sa.Integer()),
        sa.Column("notify_stock", sa.Boolean(), nullable=False),
        sa.Column("notify_atl", sa.Boolean(), nullable=False),
        sa.Column("lowest_total", Money),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "group_items",
        sa.Column(
            "group_id",
            sa.Integer(),
            sa.ForeignKey("product_groups.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "product_id",
            sa.Integer(),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_index("ix_group_items_product_id", "group_items", ["product_id"])


def downgrade() -> None:
    op.drop_table("group_items")
    op.drop_table("product_groups")
