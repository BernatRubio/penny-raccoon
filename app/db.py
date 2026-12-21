import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    create_engine,
    event,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    sessionmaker,
)

from app.history import Best, Offer, best_of

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DATA_DIR / 'penny.db'}")

engine = create_engine(DATABASE_URL)
Session = sessionmaker(engine, expire_on_commit=False)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(conn, _):
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")  # UI reads while the checker writes
    cur.execute("PRAGMA foreign_keys=ON")
    cur.close()


def utcnow() -> datetime:
    # Naive UTC everywhere: SQLite drops tzinfo on read, so mixing aware and naive would break comparisons.
    return datetime.now(UTC).replace(tzinfo=None)


Money = Numeric(12, 2, asdecimal=True)


class Base(DeclarativeBase):
    pass


class Product(Base):
    """Something you want to buy. It's sold by one or more shops (listings); alerts use the best of them."""

    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    # None: use the first listing's own title
    name: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    interval_min: Mapped[int | None] = mapped_column(Integer)

    # alert rules, applied to the best offer across shops
    target_price: Mapped[Decimal | None] = mapped_column(Money)
    drop_pct: Mapped[int | None] = mapped_column(Integer)
    notify_stock: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_atl: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    listings: Mapped[list["Listing"]] = relationship(
        back_populates="product",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Listing.id",
    )

    @property
    def title(self) -> str | None:
        return self.name or next((l.title for l in self.listings if l.title), None)

    @property
    def image_url(self) -> str | None:
        return next((l.image_url for l in self.listings if l.image_url), None)

    @property
    def best(self) -> "Listing | None":
        """The cheapest shop you can buy from now; if none has stock, the cheapest known price."""
        priced = [l for l in self.listings if l.last_price is not None]
        buyable = [l for l in priced if l.last_in_stock is not False]
        # all priced: `or 0` never applies
        return min(buyable or priced, key=lambda l: l.last_price or 0, default=None)

    @property
    def offer(self) -> Best:
        """The best offer across its shops: the lowest price you can buy at now (None if no shop sells it)."""
        return best_of(Offer(l.last_price, l.last_in_stock) for l in self.listings)

    @property
    def lowest_price(self) -> Decimal | None:
        return min(
            (l.lowest_price for l in self.listings if l.lowest_price is not None),
            default=None,
        )

    @property
    def highest_price(self) -> Decimal | None:
        return max(
            (l.highest_price for l in self.listings if l.highest_price is not None),
            default=None,
        )

    @property
    def failing(self) -> list["Listing"]:
        return [l for l in self.listings if l.consecutive_failures]

    groups: Mapped[list["Group"]] = relationship(
        secondary="group_items", back_populates="products", passive_deletes=True
    )


group_items = Table(
    "group_items",
    Base.metadata,
    Column(
        "group_id",
        ForeignKey("product_groups.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "product_id",
        ForeignKey("products.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    ),
)


class Group(Base):
    """Products you'll buy together (a PC's parts). Alerts use their total, with the same rules as a product."""

    __tablename__ = "product_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    target_price: Mapped[Decimal | None] = mapped_column(Money)
    drop_pct: Mapped[int | None] = mapped_column(Integer)
    notify_stock: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_atl: Mapped[bool] = mapped_column(Boolean, default=True)
    # the lowest total seen, and the product ids it was a total of: read it through `lowest`
    lowest_total: Mapped[Decimal | None] = mapped_column(Money)
    lowest_total_of: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    products: Mapped[list[Product]] = relationship(
        secondary=group_items,
        back_populates="groups",
        passive_deletes=True,
        order_by=Product.created_at,
    )

    @property
    def offer(self) -> Best:
        """Every item at its best offer. No total until all of them can be bought: a partial sum would look cheap."""
        offers = [p.offer for p in self.products]
        if offers and all(o.price is not None for o in offers):
            return Best(sum((o.price for o in offers), Decimal(0)), True)
        return Best(None, False if any(o.in_stock is False for o in offers) else None)

    @property
    def _items(self) -> str:
        return ",".join(str(i) for i in sorted(p.id for p in self.products))

    @property
    def lowest(self) -> Decimal | None:
        """The lowest total seen with today's items. Any change of items (added, removed, merged, deleted, even by a
        database cascade) starts afresh: a smaller group isn't a new lowest price, a bigger one isn't a price rise."""
        return self.lowest_total if self.lowest_total_of == self._items else None

    def saw_total(self, total: Decimal | None) -> None:
        if total is not None:
            low = self.lowest
            self.lowest_total = total if low is None else min(total, low)
            self.lowest_total_of = self._items

    @property
    def currency(self) -> str | None:
        # shortcut: assumes every item is in one currency; total per currency if shops in other currencies show up.
        return next((p.best.currency for p in self.products if p.best), None)


class Listing(Base):
    """One shop's page for a product: where prices are actually read."""

    __tablename__ = "listings"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True
    )
    url: Mapped[str] = mapped_column(String, unique=True)
    domain: Mapped[str] = mapped_column(String, index=True)
    title: Mapped[str | None] = mapped_column(Text)  # the shop's own name for it
    image_url: Mapped[str | None] = mapped_column(Text)
    currency: Mapped[str | None] = mapped_column(String(3))

    # latest known state
    last_price: Mapped[Decimal | None] = mapped_column(Money)
    last_in_stock: Mapped[bool | None] = mapped_column(Boolean)
    lowest_price: Mapped[Decimal | None] = mapped_column(Money)
    highest_price: Mapped[Decimal | None] = mapped_column(Money)

    # check health
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    last_method: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    product: Mapped[Product] = relationship(back_populates="listings")
    points: Mapped[list["PricePoint"]] = relationship(
        back_populates="listing",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="PricePoint.at",
    )


class PricePoint(Base):
    """One row per change of a listing's price or stock; the chart draws it as steps."""

    __tablename__ = "price_points"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("listings.id", ondelete="CASCADE"), index=True
    )
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    price: Mapped[Decimal | None] = mapped_column(Money)
    in_stock: Mapped[bool | None] = mapped_column(Boolean)

    listing: Mapped[Listing] = relationship(back_populates="points")


class Domain(Base):
    """Fetch mode learned per shop: 'browser' once plain HTTP got blocked there."""

    __tablename__ = "domains"

    domain: Mapped[str] = mapped_column(String, primary_key=True)
    learned_fetch_mode: Mapped[str | None] = mapped_column(String)


class NotifyTarget(Base):
    """An Apprise URL added in the UI (NOTIFY_URLS in the environment also counts)."""

    __tablename__ = "notify_targets"

    id: Mapped[int] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


def migrate() -> None:
    """Bring the database schema up to date (runs on every start)."""
    from alembic import command
    from alembic.config import Config

    if DATABASE_URL.startswith("sqlite:///"):
        Path(DATABASE_URL.removeprefix("sqlite:///")).parent.mkdir(
            parents=True, exist_ok=True
        )
    root = Path(__file__).resolve().parent.parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    command.upgrade(cfg, "head")
