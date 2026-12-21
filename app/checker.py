"""Check products: fetch the page, read the price, save it, send alerts. Runs as one asyncio loop."""

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select

from app import alerts
from app.db import Domain, Listing, PricePoint, Product, Session, utcnow
from app.extract import Extracted, cheapest, extract
from app.fetch import FetchError, blocked_reason, fetch_browser, fetch_http
from app.format import money
from app.stores import Store, host_of, load_stores, match_store

log = logging.getLogger(__name__)

CHECK_INTERVAL_MIN = int(os.environ.get("CHECK_INTERVAL_MIN", "360"))
DOMAIN_SPACING_S = float(os.environ.get("DOMAIN_SPACING_S", "10"))
LOOP_EVERY_S = 60

_http_slots = asyncio.Semaphore(4)
# one Camoucat page at a time keeps the browser container small
_browser_slots = asyncio.Semaphore(1)
_domain_locks: dict[str, asyncio.Lock] = {}
_domain_last: dict[str, float] = {}
_in_flight: set[int] = set()

STORES: list[Store] = load_stores()


@dataclass
class Reading:
    data: Extracted | None
    mode: str | None  # how the page was fetched: "http" or "browser"
    error: str | None
    learned_browser: bool = False


def usable(ex: Extracted) -> bool:
    # An out-of-stock page often has no price; that's a real answer, not a failure.
    return ex.price is not None or ex.in_stock is False


async def _polite(domain: str):
    """Wait so the same shop gets at most one request every DOMAIN_SPACING_S seconds."""
    lock = _domain_locks.setdefault(domain, asyncio.Lock())
    async with lock:
        wait = _domain_last.get(domain, 0) + DOMAIN_SPACING_S - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _domain_last[domain] = time.monotonic()


async def with_offers(
    ex: Extracted, url: str, store: Store | None, mode: str
) -> Extracted:
    """No price on the page but other sellers have it (Amazon's "See all buying options"): take the cheapest."""
    if (
        ex.price is not None
        or ex.in_stock is False
        or store is None
        or not (offers_url := store.offers_page(url))
    ):
        return ex
    await _polite(host_of(url))
    try:
        if mode == "http":
            async with _http_slots:
                page = await fetch_http(offers_url)
        else:
            async with _browser_slots:
                page = await fetch_browser(offers_url)
    except FetchError:
        return ex  # the page's own reading still stands
    if not blocked_reason(page.status, page.html):
        ex.fill(cheapest(page.html, store.offers_price), "offers")
    return ex


async def read_product(
    url: str, store: Store | None, learned_mode: str | None = None
) -> Reading:
    mode = (
        (store.fetch if store and store.fetch != "auto" else None)
        or learned_mode
        or "auto"
    )
    domain = host_of(url)
    problem = None
    reachable = (
        True  # a network error says nothing about whether the shop blocks plain HTTP
    )

    if mode in ("auto", "http"):
        await _polite(domain)
        try:
            async with _http_slots:
                page = await fetch_http(url)
            problem = blocked_reason(page.status, page.html)
            if not problem:
                ex = await with_offers(
                    extract(page.html, url, store), url, store, "http"
                )
                if usable(ex):
                    return Reading(ex, "http", None)
                problem = (
                    "Couldn't find a price on the page"
                    if page.status < 400
                    else f"The shop answered HTTP {page.status}"
                )
        except FetchError as e:
            problem, reachable = str(e), False
        if mode == "http":
            return Reading(None, "http", problem)

    await _polite(domain)
    try:
        async with _browser_slots:
            page = await fetch_browser(url, store.wait_for if store else None)
    except FetchError as e:
        return Reading(None, "browser", f"{problem}. {e}" if problem else str(e))
    if reason := blocked_reason(page.status, page.html):
        return Reading(None, "browser", f"{reason}, even in the browser")
    ex = await with_offers(extract(page.html, url, store), url, store, "browser")
    if not usable(ex):
        return Reading(
            None,
            "browser",
            "Couldn't find a price on the page, even in the browser. Is this a product page?",
        )
    # shortcut: once a shop needs the browser it stays that way; retry HTTP now and then if shops relax.
    return Reading(ex, "browser", None, learned_browser=(mode == "auto" and reachable))


def next_check_at(listing: Listing):
    """When the loop will next check this shop link (None: as soon as possible)."""
    if listing.last_checked_at is None:
        return None
    interval = listing.product.interval_min or CHECK_INTERVAL_MIN
    # fixed per listing, spreads checks over ±10%
    jitter = 0.9 + 0.2 * ((listing.id * 7919) % 100) / 100
    return listing.last_checked_at + timedelta(minutes=interval * jitter)


def soonest(times: list[datetime | None]) -> datetime | None:
    """The earliest of `times`; None (check right away) if any of them is None, or there are none."""
    known = [t for t in times if t is not None]
    return min(known) if known and len(known) == len(times) else None


def product_next_check(product: Product):
    return soonest([next_check_at(l) for l in product.listings])


def _due(listing: Listing, now) -> bool:
    nxt = next_check_at(listing)
    return nxt is None or nxt <= now


async def check_product(product_id: int) -> None:
    """Check every shop of a product (the "Check now" button)."""
    with Session() as s:
        ids = list(
            s.scalars(select(Listing.id).where(Listing.product_id == product_id))
        )
    await asyncio.gather(*(check_listing(i) for i in ids))


async def check_listing(listing_id: int) -> None:
    if listing_id in _in_flight:
        return
    _in_flight.add(listing_id)
    try:
        await _check(listing_id)
    except Exception:
        log.exception("Check of listing %s crashed", listing_id)
        # Count it as a failed check, so it waits for its next turn instead of being retried every loop.
        with Session() as s:
            if l := s.get(Listing, listing_id):
                l.last_checked_at, l.consecutive_failures = (
                    utcnow(),
                    l.consecutive_failures + 1,
                )
                l.last_error = (
                    "Something went wrong reading this page (details in the app's log)"
                )
                s.commit()
    finally:
        _in_flight.discard(listing_id)


async def _check(listing_id: int) -> None:
    with Session() as s:
        l = s.get(Listing, listing_id)
        if l is None:
            return
        learned = s.get(Domain, l.domain)
        url, domain = l.url, l.domain
        learned_mode = learned.learned_fetch_mode if learned else None

    reading = await read_product(url, match_store(url, STORES), learned_mode)
    to_send: list[tuple[str, str]] = []

    with Session() as s:
        l = s.get(Listing, listing_id)
        if l is None:  # removed while we were fetching
            return
        p = l.product
        now = utcnow()
        l.last_checked_at = now
        l.last_method = reading.mode

        if (ex := reading.data) is None:
            l.consecutive_failures += 1
            l.last_error = reading.error
            log.info("Check failed for %s: %s", url, reading.error)
            if l.consecutive_failures == alerts.FAILURES_BEFORE_ALERT:
                to_send.append(
                    (
                        f"Can't read {p.title or domain} at {domain}",
                        f"{reading.error}.\n{url}",
                    )
                )
        else:
            before, lowest_before = p.offer, p.lowest_price
            groups_before = [(g, g.offer) for g in p.groups]
            in_stock = (
                ex.in_stock
                if ex.in_stock is not None
                else (True if ex.price is not None else None)
            )
            # An out-of-stock page often hides the price: carry the last known one forward.
            price = ex.price if ex.price is not None else l.last_price
            if (price, in_stock) != (l.last_price, l.last_in_stock) or not l.points:
                s.add(
                    PricePoint(listing_id=l.id, at=now, price=price, in_stock=in_stock)
                )
            l.title = l.title or ex.title
            l.image_url = l.image_url or ex.image
            l.currency = ex.currency or l.currency
            l.last_price, l.last_in_stock = price, in_stock
            if price is not None:
                l.lowest_price = (
                    min(price, l.lowest_price) if l.lowest_price is not None else price
                )
                l.highest_price = (
                    max(price, l.highest_price)
                    if l.highest_price is not None
                    else price
                )
            l.last_success_at = now
            l.consecutive_failures = 0
            l.last_error = None
            if reading.learned_browser:
                s.merge(Domain(domain=domain, learned_fetch_mode="browser"))

            # Alerts look at the product's best offer across all its shops, before and after this check.
            rules = alerts.Rules(
                p.target_price, p.drop_pct, p.notify_stock, p.notify_atl
            )
            best = p.best
            if why := alerts.reasons(
                before,
                p.offer,
                lowest_before,
                rules,
                best.currency if best else l.currency,
            ):
                where = f"Cheapest at {best.domain}: {best.url}" if best else url
                to_send.append((p.title or domain, "\n".join(why) + f"\n{where}"))
            # Each group this product is in: the same rules, on the total.
            for g, g_before in groups_before:
                total = g.offer
                rules = alerts.Rules(
                    g.target_price, g.drop_pct, g.notify_stock, g.notify_atl
                )
                if why := alerts.reasons(
                    g_before, total, g.lowest_total, rules, g.currency
                ):
                    items = [
                        f"{q.title or q.listings[0].domain}: {money(q.best.last_price, q.best.currency)} at {q.best.domain}"
                        for q in g.products
                        if q.best
                    ]
                    to_send.append((g.name, "\n".join(why + items)))
                if total.price is not None:
                    g.lowest_total = (
                        total.price
                        if g.lowest_total is None
                        else min(total.price, g.lowest_total)
                    )
        s.commit()

    for title, body in to_send:
        await alerts.send(title, body)


async def run_due() -> None:
    now = utcnow()
    with Session() as s:
        listings = s.scalars(select(Listing).join(Product).where(Product.enabled)).all()
        ids = [l.id for l in listings if _due(l, now)]
    if ids:
        log.info("Checking %d shop links", len(ids))
        await asyncio.gather(*(check_listing(i) for i in ids))


async def loop() -> None:
    while True:
        try:
            await run_due()
        except Exception:
            log.exception("Check loop iteration failed")
        await asyncio.sleep(LOOP_EVERY_S)
