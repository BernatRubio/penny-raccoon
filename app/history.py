"""A product's best offer over time, merged from its shops' price histories (pure functions, no database)."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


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
    histories: dict[int, list[tuple[datetime, Decimal | None, bool | None]]],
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
    points: list[tuple[datetime, Decimal | None, bool | None]], days: list, tz
) -> list[Decimal | None]:
    """One value per day for one shop: the lowest price you could buy at that day (local `tz` days).
    None: not tracked yet that day, or out of stock all day. `points` are (naive UTC time, price, in stock)."""
    from datetime import UTC, time, timedelta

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


def verdict(today: Decimal | None, daily: list[Decimal | None]) -> Verdict | None:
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
    avg = (sum(days) / len(days)).quantize(Decimal("0.01"))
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
