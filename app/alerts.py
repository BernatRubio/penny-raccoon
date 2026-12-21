"""Decide which alerts a check triggers, and send them through Apprise.

Rules fire only on a transition (e.g. the price crosses below the target), so a price that
stays low doesn't send the same alert on every check.
"""

import logging
import os
from dataclasses import dataclass
from decimal import Decimal

import apprise
from sqlalchemy import select

from app.format import money
from app.history import Best

log = logging.getLogger(__name__)

FAILURES_BEFORE_ALERT = 5


@dataclass
class Rules:
    target_price: Decimal | None = None
    drop_pct: int | None = None
    notify_stock: bool = True
    notify_atl: bool = True


def reasons(
    old: Best,
    new: Best,
    lowest_before: Decimal | None,
    rules: Rules,
    currency: str | None = None,
) -> list[str]:
    out = []
    p, op = new.price, old.price
    if (
        p is not None
        and rules.target_price is not None
        and p <= rules.target_price
        and (op is None or op > rules.target_price)
    ):
        out.append(
            f"Price is {money(p, currency)}, at or below your target of {money(rules.target_price, currency)}"
        )
    if (
        p is not None
        and op is not None
        and rules.drop_pct
        and p <= op * (1 - Decimal(rules.drop_pct) / 100)
    ):
        pct = (op - p) / op * 100
        out.append(
            f"Price dropped {pct:.0f}%, from {money(op, currency)} to {money(p, currency)}"
        )
    if rules.notify_stock and old.in_stock is False and new.in_stock is True:
        out.append("Back in stock")
    if (
        rules.notify_atl
        and p is not None
        and lowest_before is not None
        and p < lowest_before
    ):
        out.append(
            f"Lowest price seen so far: {money(p, currency)} (was {money(lowest_before, currency)})"
        )
    return out


def for_change(
    listing, before: Best, lowest_before, groups_before
) -> list[tuple[str, str]]:
    """The (title, body) alerts after a check moved `listing`'s product from best offer `before` (its lowest price
    then: `lowest_before`), and each group in `groups_before` [(group, its total before)] from its own total."""
    out = []
    p, best = listing.product, listing.product.best
    if why := reasons(
        before,
        p.offer,
        lowest_before,
        _rules(p),
        best.currency if best else listing.currency,
    ):
        where = f"Cheapest at {best.domain}: {best.url}" if best else listing.url
        out.append((p.title or listing.domain, "\n".join(why) + f"\n{where}"))
    # Each group this product is in: the same rules, on the total.
    for g, g_before in groups_before:
        if why := reasons(g_before, g.offer, g.lowest, _rules(g), g.currency):
            items = [
                f"{q.title or q.listings[0].domain}: {money(q.best.last_price, q.best.currency)} at {q.best.domain}"
                for q in g.products
                if q.best
            ]
            out.append((g.name, "\n".join(why + items)))
    return out


def _rules(o) -> Rules:
    """The alert rules of a product or a group: both have the same four fields."""
    return Rules(o.target_price, o.drop_pct, o.notify_stock, o.notify_atl)


def env_urls() -> list[str]:
    return os.environ.get("NOTIFY_URLS", "").replace(",", " ").split()


def notify_urls() -> list[str]:
    """Every place alerts go: NOTIFY_URLS from the environment plus the addresses added in the UI."""
    from app.db import NotifyTarget, Session

    with Session() as s:
        saved = list(s.scalars(select(NotifyTarget.url).order_by(NotifyTarget.id)))
    return env_urls() + [u for u in saved if u not in env_urls()]


def describe(url: str) -> tuple[str, str] | None:
    """(service name, address with secrets masked) for an Apprise URL, or None if Apprise doesn't understand it."""
    ap = apprise.Apprise()
    if not ap.add(url):
        return None
    plugin = ap[0]
    shown = plugin.url(privacy=True).split("?", 1)[0].rstrip("/")
    # Apprise leaves some secrets visible (an ntfy topic is the password on ntfy.sh): mask long path parts too.
    scheme, _, rest = shown.partition("://")
    host, *path = rest.split("/")
    path = [p if len(p) <= 6 or "..." in p else f"{p[:2]}…{p[-2:]}" for p in path]
    return plugin.service_name or scheme, f"{scheme}://" + "/".join([host, *path])


async def send(title: str, body: str) -> bool:
    urls = notify_urls()
    if not urls:
        log.info("No NOTIFY_URLS set; alert not sent: %s: %s", title, body)
        return False
    ap = apprise.Apprise()
    for u in urls:
        if not ap.add(u):
            log.warning(
                "Ignoring a notification URL Apprise doesn't understand: %s",
                u.split("://")[0] + "://…",
            )
    ok = bool(await ap.async_notify(title=title, body=body))
    if not ok:
        log.warning("Couldn't deliver the alert %r to every notification URL", title)
    return ok
