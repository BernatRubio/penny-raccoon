"""Split each tracked product into a product (what you want) and its listings (one per shop link).

Every existing product becomes a product with one listing. Both keep the old id, so /p/<id> links still work.

Revision ID: 5b2c1f0a9d31
Revises: 1e9903f35380
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5b2c1f0a9d31"
down_revision: str | Sequence[str] | None = "1e9903f35380"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

Money = sa.Numeric(12, 2)


def upgrade() -> None:
    op.rename_table("products", "old_products")

    op.create_table(
        "products",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.Text()),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("interval_min", sa.Integer()),
        sa.Column("target_price", Money),
        sa.Column("drop_pct", sa.Integer()),
        sa.Column("notify_stock", sa.Boolean(), nullable=False),
        sa.Column("notify_atl", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.execute(
        "INSERT INTO products (id, name, enabled, interval_min, target_price, drop_pct, notify_stock, notify_atl, created_at) "
        "SELECT id, NULL, enabled, interval_min, target_price, drop_pct, notify_stock, notify_atl, created_at FROM old_products"
    )

    op.create_table(
        "listings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "product_id",
            sa.Integer(),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("url", sa.String(), nullable=False, unique=True),
        sa.Column("domain", sa.String(), nullable=False),
        sa.Column("title", sa.Text()),
        sa.Column("image_url", sa.Text()),
        sa.Column("currency", sa.String(3)),
        sa.Column("last_price", Money),
        sa.Column("last_in_stock", sa.Boolean()),
        sa.Column("lowest_price", Money),
        sa.Column("highest_price", Money),
        sa.Column("last_checked_at", sa.DateTime()),
        sa.Column("last_success_at", sa.DateTime()),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text()),
        sa.Column("last_method", sa.String()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.execute(
        "INSERT INTO listings (id, product_id, url, domain, title, image_url, currency, last_price, last_in_stock, "
        "lowest_price, highest_price, last_checked_at, last_success_at, consecutive_failures, last_error, last_method, created_at) "
        "SELECT id, id, url, domain, title, image_url, currency, last_price, last_in_stock, lowest_price, highest_price, "
        "last_checked_at, last_success_at, consecutive_failures, last_error, last_method, created_at FROM old_products"
    )
    op.create_index("ix_listings_product_id", "listings", ["product_id"])
    op.create_index("ix_listings_domain", "listings", ["domain"])

    op.create_table(
        "new_price_points",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "listing_id",
            sa.Integer(),
            sa.ForeignKey("listings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("price", Money),
        sa.Column("in_stock", sa.Boolean()),
    )
    op.execute(
        "INSERT INTO new_price_points (id, listing_id, at, price, in_stock) SELECT id, product_id, at, price, in_stock FROM price_points"
    )
    op.drop_table("price_points")  # its index goes with it
    op.rename_table("new_price_points", "price_points")
    op.create_index("ix_price_points_listing_id", "price_points", ["listing_id"])

    op.drop_table("old_products")


def downgrade() -> None:
    # shortcut: no way back once products hold several shops; restore a backup of penny.db instead.
    raise NotImplementedError(
        "Restore a backup of penny.db to go back before shop grouping"
    )
