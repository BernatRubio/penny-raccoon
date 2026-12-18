"""A product's best offer over time, merged from its shops' price histories (pure functions, no database)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from functools import cached_property


@dataclass(frozen=True)
class Offer:
    """What one shop showed: its price and whether you could buy it."""

    price: Decimal | None
    in_stock: bool | None


@dataclass(frozen=True)
class Best:
    """The product's best offer: the cheapest shop you can buy from. price is None when none can sell it."""

    price: Decimal | None
    # True: some shop sells it; False: every shop is out; None: unknown
    in_stock: bool | None


def best_of(offers) -> Best:
    offers = list(offers)
    buyable = [
        o.price for o in offers if o.price is not None and o.in_stock is not False
    ]
    if buyable:
        return Best(min(buyable), True)
    known = [o.in_stock for o in offers if o.in_stock is not None]
    return Best(None, False if known and not any(known) else None)


def best_series(
    histories: Mapping[int, Sequence[tuple[datetime, Decimal | None, bool | None]]],
) -> list[tuple[datetime, Best]]:
    """Step series of the best offer: a new step whenever any shop's change changes the best one."""
    events = sorted(
        (
            (at, shop, Offer(price, stock))
            for shop, pts in histories.items()
            for at, price, stock in pts
        ),
        key=lambda e: (e[0], e[1]),
    )
    now: dict[int, Offer] = {}
    series: list[tuple[datetime, Best]] = []
    for i, (at, shop, offer) in enumerate(events):
        now[shop] = offer
        if i + 1 < len(events) and events[i + 1][0] == at:
            continue  # changes at the same moment count as one step, never as a fake in-between best
        best = best_of(now.values())
        if not series or series[-1][1] != best:
            series.append((at, best))
    return series


@dataclass
class Move:
    """The product's most recent change of best offer."""

    kind: str  # "drop", "rise", "back" (buyable again) or "gone" (no shop has it)
    old: Decimal | None
    new: Decimal | None
    at: datetime

    @property
    def pct(self) -> Decimal | None:
        if self.old and self.new is not None and self.kind in ("drop", "rise"):
            return abs(self.new - self.old) / self.old * 100
        return None


def last_move(series: list[tuple[datetime, Best]]) -> Move | None:
    if len(series) < 2:
        return None
    (_, old), (at, new) = series[-2], series[-1]
    if old.in_stock is not True and new.in_stock is True:
        kind = "back"
    elif old.in_stock is True and new.in_stock is not True:
        kind = "gone"
    elif old.price is not None and new.price is not None and new.price != old.price:
        kind = "drop" if new.price < old.price else "rise"
    else:
        return None
    return Move(kind, old.price, new.price, at)


def daily_lows(
    points: Sequence[tuple[datetime, Decimal | None, bool | None]], days: list, tz
) -> list[Decimal | None]:
    """One value per day for one shop: the lowest price you could buy at that day (local `tz` days).
    None: not tracked yet that day, or out of stock all day. `points` are (naive UTC time, price, in stock)."""

    # local midnight of day d (+plus days) as naive UTC, like the stored times
    def utc(d, plus=0):
        return (
            datetime.combine(d + timedelta(days=plus), time(), tz)
            .astimezone(UTC)
            .replace(tzinfo=None)
        )

    pts, i, current, out = sorted(points, key=lambda p: p[0]), 0, None, []
    for d in days:
        start, end = utc(d), utc(d, 1)
        while i < len(pts) and pts[i][0] < start:
            current, i = pts[i], i + 1
        seen = [current] if current else []  # what was showing when the day began
        while i < len(pts) and pts[i][0] < end:
            current, i = pts[i], i + 1
            seen.append(current)
        buyable = [
            price
            for _, price, stock in seen
            if price is not None and stock is not False
        ]
        out.append(min(buyable) if buyable else None)
    return out


def daily_best(lows_by_shop) -> list[Decimal | None]:
    """Per day, the cheapest price any shop sold it at (None: nobody had it that day)."""
    return [
        min((v for v in day if v is not None), default=None)
        for day in zip(*lows_by_shop)
    ]


MIN_DAYS = 14  # under two weeks of prices, "cheaper than X % of days" means nothing


@dataclass(frozen=True)
class Verdict:
    """How today's price compares with the product's own daily best prices (facts, not advice)."""

    # "record", "good", "usual", "high"; None: too little history, or the price never moved
    level: str | None
    cheaper_than_pct: int  # share of tracked days that were more expensive than today
    today: Decimal
    low: Decimal
    avg: Decimal
    high: Decimal
    days: int  # tracked days with a price (at most a year)

    @property
    def new(self) -> bool:
        return self.days < MIN_DAYS

    def pos(self, value: Decimal) -> int:
        """Where `value` sits between low (0) and high (100), for the range bar."""
        return (
            0
            if self.high == self.low
            else round(100 * (value - self.low) / (self.high - self.low))
        )


def verdict(today: Decimal | None, daily: Sequence[Decimal | None]) -> Verdict | None:
    """`today`: the best price you can buy at now (None: nobody sells it). `daily`: daily_best, oldest first."""
    days = [v for v in daily[-365:] if v is not None]
    if today is None or not days:
        return None
    above = sum(v > today for v in days)
    # for the sentence: strictly dearer days, so "cheaper than X %" stays true
    pct = round(100 * above / len(days))
    # for the label, days at today's price count half: a usual price that once had a sale isn't "high"
    rank = 100 * (above + sum(v == today for v in days) / 2) / len(days)
    # today may already be above this morning's low
    low, high = (min(*days, today), max(*days, today))
    if len(days) < MIN_DAYS or low == high:
        level = None
    elif today <= low:
        level = "record"
    else:
        level = "good" if rank >= 60 else "usual" if rank >= 25 else "high"
    avg = (sum(days, Decimal(0)) / len(days)).quantize(Decimal("0.01"))
    return Verdict(level, pct, today, low, avg, high, len(days))


def spark(values: list[Decimal | None], w: int = 80, h: int = 20) -> list[str]:
    """SVG polyline points for a tiny step chart: one string per unbroken stretch of days, each day `w/len` wide."""
    known = [v for v in values if v is not None]
    if not known:
        return []
    lo, hi, step = min(known), max(known), w / len(values)
    lines, cur = [], []
    for i, v in enumerate(values):
        if v is None:
            if cur:
                lines.append(cur)
            cur = []
            continue
        # 1px margin so the stroke isn't clipped
        y = h / 2 if hi == lo else 1 + float((hi - v) / (hi - lo)) * (h - 2)
        cur += [f"{i * step:.1f},{y:.1f}", f"{(i + 1) * step:.1f},{y:.1f}"]
    if cur:
        lines.append(cur)
    return [" ".join(c) for c in lines]


def _first_priced(values: list) -> list:
    """`values` from the first day with a price (before it, the shop wasn't tracked yet or had no stock)."""
    return values[
        next((i for i, v in enumerate(values) if v is not None), len(values)) :
    ]


class ProductHistory:
    """What a product's price history says: its last move, how today's price compares, the chart and each shop's trend.

    `product` has `listings` (id, domain, currency, last_price) `best` and `offer`; `points` is {listing id: [(naive UTC time,
    price, in stock), ...]}, oldest first; days are counted in time zone `tz`."""

    def __init__(self, product, points: dict[int, list], tz):
        self.product, self.points, self.tz = product, points, tz

    @cached_property
    def move(self) -> Move | None:
        return last_move(best_series(self.points))

    @cached_property
    def verdict(self) -> Verdict | None:
        # Only the last year counts; older days would slow the product list more every year.
        return verdict(
            self.product.offer.price, daily_best(self._lows(self._days(365)).values())
        )

    @cached_property
    def colors(self) -> dict[int, int]:
        """Each shop's chart colour (1–5, the --sN CSS variables), fixed by the order the shops were added."""
        return {
            l.id: i % 5 + 1
            for i, l in enumerate(sorted(self.product.listings, key=lambda l: l.id))
        }

    @cached_property
    def chart(self) -> dict | None:
        """What the price chart draws: per shop, each day's lowest price you could buy at; plus the days no shop sold it."""
        days, lows = self._all_days, self._all_lows
        if not lows:
            return None
        shops, best = {l.id: l for l in self.product.listings}, self.product.best
        series = [
            {
                "label": shops[lid].domain,
                "currency": shops[lid].currency,
                "color": self.colors[lid],
                "best": best is not None
                and lid == best.id,  # drawn on top where lines overlap
                "values": [float(v) if v is not None else None for v in values],
            }
            for lid, values in lows.items()
        ]

        # a day as a timestamp: noon UTC is the same date in any European time zone
        def noon(d):
            return int(datetime(d.year, d.month, d.day, 12, tzinfo=UTC).timestamp())

        gaps = [
            noon(d)
            for i, d in enumerate(days)
            if d >= self._tracked_from and all(sr["values"][i] is None for sr in series)
        ]
        return {"days": [noon(d) for d in days], "series": series, "gaps": gaps}

    @cached_property
    def trends(self) -> dict[int, dict]:
        """Per shop: its price now against 30 days ago (or its first day, if newer; None if it was only seen today),
        and its last 90 days as a sparkline that starts at its first price, so it always fills its column."""
        out = {}
        for l in self.product.listings:
            if (lows := self._all_lows.get(l.id)) is None:
                continue
            month = _first_priced(lows[-31:])
            then = month[0] if len(month) > 1 else None
            change = (
                (l.last_price - then) / then * 100
                if l.last_price is not None and then
                else None
            )
            out[l.id] = {"change": change, "spark": spark(_first_priced(lows[-90:]))}
        return out

    @cached_property
    def _tracked_from(self):
        """The first local day with a price point (today if there are none)."""
        return min(
            (
                pts[0][0].replace(tzinfo=UTC).astimezone(self.tz).date()
                for pts in self.points.values()
            ),
            default=datetime.now(self.tz).date(),
        )

    def _days(self, days_back: int | None = None) -> list:
        """The days from the first price to today: at least a week, at most `days_back`."""
        today = datetime.now(self.tz).date()
        first = min(self._tracked_from, today - timedelta(days=6))
        if days_back:
            first = max(first, today - timedelta(days=days_back - 1))
        return [first + timedelta(days=i) for i in range((today - first).days + 1)]

    def _lows(self, days: list) -> dict[int, list]:
        """Per shop (of this product, by id), its lowest price you could buy at on each of `days`."""
        shops = {l.id for l in self.product.listings}
        return {
            lid: daily_lows(self.points[lid], days, self.tz)
            for lid in sorted(self.points)
            if lid in shops
        }

    @cached_property
    def _all_days(self) -> list:
        return self._days()

    @cached_property
    def _all_lows(self) -> dict[int, list]:
        return self._lows(self._all_days)
