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

from app.history import Best

log = logging.getLogger(__name__)

FAILURES_BEFORE_ALERT = 5


@dataclass
class Rules:
    target_price: Decimal | None = None
    drop_pct: int | None = None
    notify_stock: bool = True
    notify_atl: bool = True


SYMBOLS = {"EUR": "€", "GBP": "£", "USD": "$"}


def money(amount, currency=None) -> str:
    """34,63 € for euros (Spanish style), £34.63 / $34.63 for pounds and dollars, 34.63 XYZ otherwise."""
    if amount is None:
        return "–"
    if currency == "EUR":
        whole, _, cents = f"{amount:,.2f}".partition(".")
        return f"{whole.replace(',', '.')},{cents}\u00a0€"
    if currency in SYMBOLS:
        return f"{SYMBOLS[currency]}{amount:,.2f}"
    return f"{amount:,.2f}\u00a0{currency or ''}".strip()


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
    return plugin.service_name, f"{scheme}://" + "/".join([host, *path])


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
