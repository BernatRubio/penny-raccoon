import asyncio
import base64
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app import alerts, checker
from app.alerts import SYMBOLS, money
from app.db import Listing, NotifyTarget, PricePoint, Product, Session, migrate, utcnow
from app.extract import parse_price
from app.fetch import final_url
from app.history import (
    Move,
    Verdict,
    best_series,
    daily_best,
    daily_lows,
    last_move,
    spark,
    verdict,
)
from app.stores import clean_url, host_of, match_store

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("penny")

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
HERE = Path(__file__).parent
templates = Jinja2Templates(HERE / "templates")
_tasks: set[asyncio.Task] = set()
# No user data here, and browsers fetch the manifest and icons without credentials when installing the app.
PUBLIC_PATHS = ("/healthz", "/static/", "/manifest.webmanifest", "/sw.js")
TZ = ZoneInfo(os.environ.get("TZ") or "UTC")
NEW_VISIT_AFTER = timedelta(minutes=30)


def amount(value, currency=None) -> str:
    """A price for an input field: '40,00' for euros, '40.00' otherwise."""
    if value is None:
        return ""
    text = f"{value:.2f}"
    return text.replace(".", ",") if currency == "EUR" else text


def pct(value) -> str:
    """30,7 % (one decimal, Spanish style, like prices)."""
    return "" if value is None else f"{value:.1f}".replace(".", ",") + "\u00a0%"


def local(dt: datetime | None) -> datetime | None:
    return dt.replace(tzinfo=UTC).astimezone(TZ) if dt else None


def when(dt: datetime | None) -> str:
    """'10:14', 'yesterday', 'Tuesday' or '3 Dec', relative to today in the configured time zone."""
    if dt is None:
        return "never"
    dt, today = local(dt), datetime.now(TZ).date()
    days = (today - dt.date()).days
    if days == 0:
        return dt.strftime("%H:%M")
    if days == 1:
        return "yesterday"
    if 1 < days < 7:
        return dt.strftime("%A")
    return f"{dt.day} {dt.strftime('%b')}"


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


templates.env.filters.update(
    pct=pct,
    amount=amount,
    symbol=lambda c: SYMBOLS.get(c, c or ""),
    money=money,
    when=when,
    local=local,
    moment=moment,
    next_check=next_check_text,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    migrate()
    if not APP_PASSWORD:
        log.warning(
            "APP_PASSWORD is not set: anyone who can reach this port can use the app"
        )
    loop_task = asyncio.create_task(checker.loop())
    yield
    loop_task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    # Browsers resend Basic credentials to any site's form post: refuse cross-site writes (CSRF).
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        if origin == "null" and request.url.path == "/share":
            origin = ""  # Android's share sheet posts with an opaque origin; /share can only add a product
        if origin and origin.split("://", 1)[-1].split("/", 1)[
            0
        ] != request.headers.get("host"):
            return Response("Cross-site request refused", status_code=403)
    if APP_PASSWORD and not request.url.path.startswith(PUBLIC_PATHS):
        scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
        try:
            _, _, password = base64.b64decode(encoded).decode().partition(":")
        except Exception:
            password = ""
        if scheme.lower() != "basic" or not secrets.compare_digest(
            password.encode(), APP_PASSWORD.encode()
        ):
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Penny Raccoon"'},
            )
    return await call_next(request)


def _spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _tasks.add(task)  # keep a reference so the task isn't garbage-collected mid-run
    task.add_done_callback(_tasks.discard)
    return task


async def add_urls(
    text: str, to_product: int | None = None
) -> tuple[list[int], list[str]]:
    """Track every link in `text`: as new products, or as more shops of product `to_product`.
    Returns (ids of the products involved, error messages)."""
    ids, errors = [], []
    for raw in re.findall(r"https?://\S+", text or ""):
        store = match_store(raw, checker.STORES)
        if store and store.canonical_pattern and not store.canonicalize(raw):
            # A short link (amzn.eu/d/…): store the product page it leads to, so both links are one product.
            raw = await final_url(raw)
            store = match_store(raw, checker.STORES)
        try:
            url = clean_url(raw, store)
        except ValueError as e:
            errors.append(str(e))
            continue
        with Session() as s:
            existing = s.scalar(select(Listing).where(Listing.url == url))
            if existing and (to_product is None or existing.product_id == to_product):
                ids.append(existing.product_id)
                continue
            if existing:  # already tracked as another product: move that shop here
                old = existing.product
                existing.product_id = to_product
                s.flush()
                s.refresh(old)
                if not old.listings:
                    s.delete(old)
                s.commit()
                ids.append(to_product)
                continue
            listing = Listing(url=url, domain=host_of(url))
            if to_product is None:
                s.add(Product(listings=[listing]))
            else:
                listing.product_id = to_product
                s.add(listing)
            try:
                s.commit()
            except IntegrityError:  # the same link twice in one paste
                s.rollback()
                continue
            ids.append(listing.product_id)
            _spawn(checker.check_listing(listing.id))
    if not ids and not errors:
        errors.append(
            "No web address found. Paste a product link starting with https://"
        )
    return ids, errors


# --- the product table ----------------------------------------------------------------


@dataclass
class Row:
    product: Product
    move: Move | None
    is_new: bool  # good news (drop or back in stock) since your last visit: highlighted and sorted first
    verdict: Verdict | None = None


def histories(s, product_id: int | None = None) -> dict[int, dict[int, list]]:
    """{product id: {listing id: [(at, price, in_stock), ...]}} from every price point."""
    # shortcut: loads every price point; there's one per change, so it stays small. Use a window query if not.
    q = select(
        Listing.product_id,
        PricePoint.listing_id,
        PricePoint.at,
        PricePoint.price,
        PricePoint.in_stock,
    ).join(Listing)
    if product_id is not None:
        q = q.where(Listing.product_id == product_id)
    out: dict[int, dict[int, list]] = {}
    for pid, lid, at, price, stock in s.execute(
        q.order_by(PricePoint.at, PricePoint.id)
    ):
        out.setdefault(pid, {}).setdefault(lid, []).append((at, price, stock))
    return out


FILTERS = {
    "good": (
        "Good price",
        lambda r: bool(r.verdict and r.verdict.level in ("record", "good")),
    ),
    "dropped": ("Price dropped", lambda r: r.is_new and r.move.kind == "drop"),
    "back": ("Back in stock", lambda r: r.is_new and r.move.kind == "back"),
    "problems": ("Can't read", lambda r: bool(r.product.failing)),
    "paused": ("Paused", lambda r: not r.product.enabled),
}


LEVELS = ("record", "good", "usual", "high", None)
# Column sorts, each in its one useful direction. Rows without a value go last.
SORTS = {
    "name": lambda r: (r.product.title or r.product.listings[0].url).casefold(),
    "price": lambda r: (
        r.product.best is None,
        r.product.best.last_price if r.product.best else 0,
    ),
    "change": lambda r: (
        r.move is None or r.move.pct is None,  # the biggest drop first
        (-r.move.pct if r.move.kind == "drop" else r.move.pct)
        if r.move and r.move.pct is not None
        else 0,
    ),
    "compared": lambda r: (
        LEVELS.index(r.verdict.level) if r.verdict else len(LEVELS),
        -(r.verdict.cheaper_than_pct if r.verdict else 0),
    ),
}


def table(s, since: datetime | None, show: str = "", sort: str = "") -> dict:
    hist = histories(s)
    rows = []
    for p in s.scalars(
        select(Product)
        .options(selectinload(Product.listings))
        .order_by(Product.created_at.desc())
    ):
        h = hist.get(p.id, {})
        m = last_move(best_series(h)) if h else None
        rows.append(
            Row(
                p,
                m,
                bool(since and m and m.at > since and m.kind in ("drop", "back")),
                product_verdict(p, shop_lows(p, h, days_back=365)[2]),
            )
        )
    if sort in SORTS:
        rows.sort(key=SORTS[sort])
    else:  # changes since your visit first (drops before restocks); stable, so newest products first within each group
        rows.sort(key=lambda r: (not r.is_new, r.is_new and r.move.kind != "drop"))
    chips = [
        (key, label, sum(1 for r in rows if test(r)))
        for key, (label, test) in FILTERS.items()
    ]
    shown = [r for r in rows if FILTERS[show][1](r)] if show in FILTERS else rows
    return {
        "rows": shown,
        "total": len(rows),
        "chips": chips,
        "show": show if show in FILTERS else "",
        "sort": sort if sort in SORTS else "",
    }


# --- pages -------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
def home(request: Request, show: str = "", sort: str = ""):
    now = utcnow()
    seen_at = _cookie_time(request, "seen_at")
    # A "visit" ends after 30 idle minutes: reloading the page keeps the same rows highlighted.
    new_visit = seen_at is None or now - seen_at > NEW_VISIT_AFTER
    since = seen_at if new_visit else _cookie_time(request, "seen_prev")
    resp = templates.TemplateResponse(
        request, "index.html", _home_context(since, show, sort)
    )
    if new_visit and seen_at:
        resp.set_cookie("seen_prev", seen_at.isoformat(timespec="seconds"), **COOKIE)
    resp.set_cookie("seen_at", now.isoformat(timespec="seconds"), **COOKIE)
    return resp


COOKIE = dict(max_age=365 * 86400, httponly=True, samesite="lax")


def _home_context(
    since: datetime | None, show: str = "", sort: str = "", **extra
) -> dict:
    with Session() as s:
        context = table(s, since, show, sort)
        times = [
            checker.product_next_check(r.product)
            for r in context["rows"]
            if r.product.enabled
        ]
    # None: something is due right away
    next_check = None if None in times else min(times, default=None)
    return {
        **context,
        "since": since,
        "next_check": next_check,
        "can_notify": bool(alerts.notify_urls()),
        **extra,
    }


def _cookie_time(request: Request, name: str) -> datetime | None:
    try:
        return datetime.fromisoformat(request.cookies[name])
    except (KeyError, ValueError):
        return None


def _back(next_url: str, fallback: str) -> RedirectResponse:
    """Redirect to `next_url` if it's a path on this site (never another site), else to `fallback`."""
    ok = (
        next_url.startswith("/")
        and not next_url.startswith("//")
        and "\\" not in next_url
    )
    return RedirectResponse(next_url if ok else fallback, status_code=303)


@app.post("/products")
async def create_products(request: Request, urls: str = Form("")):
    ids, errors = await add_urls(urls)
    if len(ids) == 1 and not errors:
        return RedirectResponse(f"/p/{ids[0]}", status_code=303)
    if errors:
        context = _home_context(
            _cookie_time(request, "seen_prev"), errors=errors, urls=urls
        )
        return _invalid_page(
            templates.TemplateResponse(
                request, "index.html", context, status_code=400 if not ids else 200
            ),
            "/",
        )
    return RedirectResponse("/", status_code=303)


@app.post("/share")
async def share(url: str = Form(""), text: str = Form(""), title: str = Form("")):
    # Android puts the shared link in `text` for most apps, in `url` for some.
    ids, _ = await add_urls(f"{url} {text}")
    return RedirectResponse(f"/p/{ids[0]}" if ids else "/", status_code=303)


def _get(s, pid: int) -> Product:
    p = s.get(Product, pid)
    if p is None:
        raise HTTPException(404, "That product isn't in your list any more")
    return p


@app.get("/p/{pid}", response_class=HTMLResponse)
def product_page(request: Request, pid: int):
    return _render_product(request, pid)


class Invalid(ValueError):
    """A form value that can't be saved; `field` is the input to mark and focus."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def _invalid_page(response, page_url: str):
    # Keep the address bar on the real page: the form posted to an action URL that has no page of its own.
    response.headers["HX-Push-Url"] = page_url
    return response


def _render_product(
    request: Request,
    pid: int,
    error: Invalid | None = None,
    entered: dict | None = None,
    shop_error: str | None = None,
    shop_entered: str = "",
    status_code: int = 200,
):
    with Session() as s:
        p = _get(s, pid)
        p.listings  # load before the session closes
        shop_days = shop_lows(p, histories(s, pid).get(pid, {}))
        lows = shop_days[2]
        context = {
            "p": p,
            "best": p.best,
            "next_check": checker.product_next_check(p),
            "error": error,
            "entered": entered or {},
            "shop_error": shop_error,
            "shop_entered": shop_entered,
            "chart": chart_data(p, shop_days),
            "colors": shop_colors(p),
            "verdict": product_verdict(p, lows),
            # where to buy: in stock first, then cheapest; shops without a price yet last
            "where": sorted(
                p.listings,
                key=lambda l: (
                    l.last_price is None,
                    l.last_in_stock is False,
                    l.last_price or 0,
                ),
            ),
            "trends": {lid: shop_trend(p, lid, v) for lid, v in lows.items()},
        }
    return templates.TemplateResponse(
        request, "product.html", context, status_code=status_code
    )


def shop_colors(p: Product) -> dict[int, int]:
    """Each shop's chart colour (1–5, the --sN CSS variables), fixed by the order the shops were added."""
    return {
        l.id: i % 5 + 1 for i, l in enumerate(sorted(p.listings, key=lambda l: l.id))
    }


def shop_lows(
    p: Product, history: dict[int, list], days_back: int | None = None
) -> tuple[list, object, dict[int, list]]:
    """The days from the first price to today (at least a week; at most `days_back`), the first tracked day, and
    per shop its lowest price you could buy at each day."""
    today = datetime.now(TZ).date()
    tracked_from = min(
        (local(pts[0][0]).date() for pts in history.values()), default=today
    )
    first = min(tracked_from, today - timedelta(days=6))  # at least a week on the axis
    if days_back:  # the list's verdicts need only the last year, and older days would slow it more every year
        first = max(first, today - timedelta(days=days_back - 1))
    days = [first + timedelta(days=i) for i in range((today - first).days + 1)]
    shops = {l.id for l in p.listings}
    return (
        days,
        tracked_from,
        {
            lid: daily_lows(history[lid], days, TZ)
            for lid in sorted(history)
            if lid in shops
        },
    )


def product_verdict(p: Product, lows: dict[int, list]) -> Verdict | None:
    best = p.best
    return verdict(
        best.last_price if best and best.last_in_stock is not False else None,
        daily_best(lows.values()),
    )


def first_priced(values: list) -> list:
    """`values` from the first day with a price (before it, the shop wasn't tracked yet or had no stock)."""
    return values[
        next((i for i, v in enumerate(values) if v is not None), len(values)) :
    ]


def shop_trend(p: Product, lid: int, lows: list) -> dict:
    """One shop's price now against 30 days ago (or its first day, if newer; None if it was only seen today), and
    its last 90 days as a sparkline that starts at its first price, so it always fills its column."""
    listing = next(l for l in p.listings if l.id == lid)
    month = first_priced(lows[-31:])
    then, now = (month[0] if len(month) > 1 else None), listing.last_price
    change = (now - then) / then * 100 if now is not None and then else None
    return {"change": change, "spark": spark(first_priced(lows[-90:]))}


def chart_data(p: Product, shop_days: tuple) -> dict | None:
    """What the price chart draws (`shop_days` from shop_lows): per shop, each day's lowest price you could buy at;
    plus the days no shop sold it."""
    days, tracked_from, lows = shop_days
    if not lows:
        return None
    shops, colors, best = {l.id: l for l in p.listings}, shop_colors(p), p.best
    series = [
        {
            "label": shops[lid].domain,
            "currency": shops[lid].currency,
            "color": colors[lid],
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
        if d >= tracked_from and all(sr["values"][i] is None for sr in series)
    ]
    return {"days": [noon(d) for d in days], "series": series, "gaps": gaps}


@app.exception_handler(404)
async def not_found(request: Request, exc):
    detail = getattr(exc, "detail", None)
    message = (
        detail
        if detail and detail != "Not Found"
        else "There's nothing at this address."
    )
    return templates.TemplateResponse(
        request, "missing.html", {"message": message}, status_code=404
    )


@app.post("/p/{pid}/check")
async def check_now(pid: int, next: str = Form("")):
    # Behind a busy shop queue a check can take minutes: stop waiting before a proxy times out; it keeps running.
    await asyncio.wait({_spawn(checker.check_product(pid))}, timeout=45)
    return _back(next, f"/p/{pid}")


@app.post("/p/{pid}/shops")
async def add_shop(request: Request, pid: int, urls: str = Form("")):
    with Session() as s:
        _get(s, pid)
    ids, errors = await add_urls(urls, to_product=pid)
    if errors:
        page = _render_product(
            request, pid, shop_error=errors[0], shop_entered=urls, status_code=400
        )
        return _invalid_page(page, f"/p/{pid}")
    return RedirectResponse(f"/p/{pid}#shops", status_code=303)


@app.post("/p/{pid}/shops/{lid}/delete")
def remove_shop(pid: int, lid: int):
    with Session() as s:
        p = _get(s, pid)
        listing = next((l for l in p.listings if l.id == lid), None)
        # the last shop goes with "Stop tracking", not here
        if listing and len(p.listings) > 1:
            s.delete(listing)
            s.commit()
    return RedirectResponse(f"/p/{pid}#shops", status_code=303)


@app.get("/p/{pid}/group", response_class=HTMLResponse)
def group_page(request: Request, pid: int):
    with Session() as s:
        p = _get(s, pid)
        p.listings
        others = s.scalars(
            select(Product)
            .options(selectinload(Product.listings))
            .where(Product.id != pid)
            .order_by(Product.created_at.desc())
        ).all()
    return templates.TemplateResponse(request, "group.html", {"p": p, "others": others})


@app.post("/p/{pid}/group")
def group(pid: int, into: int = Form(...)):
    """Move this product's shops into product `into`, which keeps its name and alerts."""
    with Session() as s:
        p, target = _get(s, pid), _get(s, into)
        if p.id == target.id:
            return RedirectResponse(f"/p/{pid}", status_code=303)
        for listing in list(p.listings):
            listing.product_id = target.id
        s.flush()
        s.expire(p, ["listings"])
        s.delete(p)
        s.commit()
    return RedirectResponse(f"/p/{into}#shops", status_code=303)


@app.post("/p/{pid}/toggle")
def toggle(pid: int, next: str = Form("")):
    with Session() as s:
        p = _get(s, pid)
        p.enabled = not p.enabled
        s.commit()
    return _back(next, f"/p/{pid}")


def _money(v: str, field: str) -> Decimal | None:
    text = (v or "").strip()
    if not text:
        return None
    if (
        d := parse_price(text)
    ) is None:  # same reading as shop prices: '1.299' is 1299, '49,99' is 49.99
        raise Invalid(
            field, f"“{text}” isn't a price. Use a number above zero, like 49,99."
        )
    return d


def _int(v: str, lo: int, hi: int, field: str, message: str) -> int | None:
    text = (v or "").strip()
    if not text:
        return None
    if not text.isdecimal() or not lo <= int(text) <= hi:
        raise Invalid(field, message.format(text))
    return int(text)


@app.post("/p/{pid}/rules")
def save_rules(
    request: Request,
    pid: int,
    title: str = Form(""),
    target_price: str = Form(""),
    drop_pct: str = Form(""),
    interval_min: str = Form(""),
    notify_stock: bool = Form(False),
    notify_atl: bool = Form(False),
):
    with Session() as s:
        p = _get(s, pid)
        try:
            p.target_price = _money(target_price, "target_price")
            p.drop_pct = _int(
                drop_pct,
                1,
                99,
                "drop_pct",
                "“{}” can't be used: the drop must be a whole percentage from 1 to 99, like 5.",
            )
            p.interval_min = _int(
                interval_min,
                15,
                7 * 24 * 60,
                "interval_min",
                "“{}” can't be used: check every 15 to 10080 minutes (one week).",
            )
        except Invalid as e:
            s.rollback()
            entered = {
                "title": title,
                "target_price": target_price,
                "drop_pct": drop_pct,
                "interval_min": interval_min,
                "notify_stock": notify_stock,
                "notify_atl": notify_atl,
            }
            return _invalid_page(
                _render_product(
                    request, pid, error=e, entered=entered, status_code=400
                ),
                f"/p/{pid}",
            )
        p.name = title.strip() or p.name
        p.notify_stock, p.notify_atl = notify_stock, notify_atl
        s.commit()
    return RedirectResponse(f"/p/{pid}?saved=1", status_code=303)


@app.post("/p/{pid}/delete")
def delete(pid: int):
    with Session() as s:
        s.delete(_get(s, pid))
        s.commit()
    return RedirectResponse("/", status_code=303)


# --- settings panel ------------------------------------------------------------------
# The panel is a <dialog> in base.html; these routes return only its content, swapped in place by htmx.


def _settings(
    request: Request,
    error: str | None = None,
    entered: str = "",
    sent: str | None = None,
    status_code: int = 200,
):
    with Session() as s:
        saved = s.scalars(select(NotifyTarget).order_by(NotifyTarget.id)).all()
    targets = [
        {
            "id": t.id,
            "shown": alerts.describe(t.url)
            or ("Unknown", "address Apprise no longer understands"),
        }
        for t in saved
    ]
    from_env = [
        alerts.describe(u) or ("Unknown", "address Apprise doesn't understand")
        for u in alerts.env_urls()
    ]
    context = {
        "targets": targets,
        "from_env": from_env,
        "error": error,
        "entered": entered,
        "sent": sent,
    }
    return templates.TemplateResponse(
        request, "_settings.html", context, status_code=status_code
    )


@app.get("/settings")
def settings(request: Request):
    # opened as a page (bookmark, old link): show the app with the panel open
    if not request.headers.get("hx-request"):
        return RedirectResponse("/?settings=open", status_code=303)
    return _settings(request)


@app.post("/settings/notifications")
def add_notification(request: Request, url: str = Form("")):
    url = url.strip()
    if not alerts.describe(url):
        error = "That address isn't one Apprise understands. Check the format in the examples below."
        return _settings(request, error=error, entered=url, status_code=400)
    with Session() as s:
        if url not in alerts.notify_urls():
            s.add(NotifyTarget(url=url))
            s.commit()
    return _settings(request)


@app.post("/settings/notifications/{tid}/delete")
def delete_notification(request: Request, tid: int):
    with Session() as s:
        if t := s.get(NotifyTarget, tid):
            s.delete(t)
            s.commit()
    return _settings(request)


@app.post("/settings/notifications/test")
async def notify_test(request: Request):
    if not alerts.notify_urls():
        return _settings(request, sent="none")
    ok = await alerts.send(
        "Penny Raccoon test",
        "Notifications work. You'll hear from me when a price drops.",
    )
    return _settings(request, sent="ok" if ok else "failed")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(
        HERE / "static" / "manifest.webmanifest", media_type="application/manifest+json"
    )


@app.get("/sw.js")
def service_worker():
    # Served from the root so the worker controls the whole app, not just /static/.
    return FileResponse(
        HERE / "static" / "sw.js",
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/healthz")
def healthz():
    with Session() as s:
        s.scalar(select(1))
    return {"ok": True}
