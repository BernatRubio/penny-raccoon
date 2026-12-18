"""How values look on the page and in alerts: prices, percentages, dates in the configured time zone."""

import os
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.db import utcnow

TZ = ZoneInfo(os.environ.get("TZ") or "UTC")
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


def amount(value, currency=None) -> str:
    """A price for an input field: '40,00' for euros, '40.00' otherwise."""
    if value is None:
        return ""
    text = f"{value:.2f}"
    return text.replace(".", ",") if currency == "EUR" else text


def pct(value) -> str:
    """30,7 % (one decimal, Spanish style, like prices)."""
    return "" if value is None else f"{value:.1f}".replace(".", ",") + "\u00a0%"


def local(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC).astimezone(TZ)


def moment(dt: datetime | None) -> str:
    """'today at 10:14', 'yesterday at 10:14', 'tomorrow at 06:00', 'Tuesday at 10:14', '3 Dec at 10:14'."""
    if dt is None:
        return "never"
    dt, today = local(dt), datetime.now(TZ).date()
    day = {0: "today", 1: "yesterday", -1: "tomorrow"}.get((today - dt.date()).days)
    if day is None:
        day = (
            dt.strftime("%A")
            if abs((today - dt.date()).days) < 7
            else f"{dt.day} {dt.strftime('%b')}"
        )
    return f"{day} at {dt:%H:%M}"


def next_check_text(dt: datetime | None) -> str:
    return (
        "Checking in a minute or so."
        if dt is None or dt <= utcnow()
        else f"Next check {moment(dt)}."
    )


# The Jinja filters the templates use.
JINJA_FILTERS = {
    "pct": pct,
    "amount": amount,
    "symbol": lambda c: SYMBOLS.get(c, c or ""),
    "money": money,
    "local": local,
    "moment": moment,
    "next_check": next_check_text,
}
