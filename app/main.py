import asyncio
import base64
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app import alerts, checker
from app.db import (
    Group,
    Listing,
    NotifyTarget,
    PricePoint,
    Product,
    Session,
    migrate,
    utcnow,
)
from app.extract import parse_price
from app.fetch import FetchError, fetch_image, final_url
from app.format import JINJA_FILTERS, TZ
from app.history import Move, ProductHistory, Verdict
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
NEW_VISIT_AFTER = timedelta(minutes=30)

templates.env.filters.update(JINJA_FILTERS)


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
        except ValueError:  # bad base64 or not UTF-8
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
            # already tracked as another product: move that shop here
            if existing and to_product is not None:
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
        h = ProductHistory(p, hist.get(p.id, {}), TZ)
        m = h.move
        rows.append(
            Row(
                p,
                m,
                bool(since and m and m.at > since and m.kind in ("drop", "back")),
                h.verdict,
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
        _remember(resp, "seen_prev", seen_at)
    _remember(resp, "seen_at", now)
    return resp


def _remember(resp: Response, name: str, at: datetime) -> None:
    resp.set_cookie(
        name,
        at.isoformat(timespec="seconds"),
        max_age=365 * 86400,
        httponly=True,
        samesite="lax",
    )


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
    next_check = checker.soonest(times)  # None: something is due right away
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
    # pages read them after the session closes
    p = s.get(Product, pid, options=[selectinload(Product.listings)])
    if p is None:
        raise HTTPException(404, "That product isn't in your list any more")
    return p


@app.get("/p/{pid}", response_class=HTMLResponse)
def product_page(request: Request, pid: int):
    return _render_product(request, pid)


@app.get("/p/{pid}/image")
async def product_image(pid: int):
    with Session() as s:
        url = _get(s, pid).image_url
    if not url:
        raise HTTPException(404, "This product has no image")
    try:
        body, ctype = await fetch_image(url)
    except FetchError as e:
        raise HTTPException(502, str(e)) from e
    # shortcut: no server-side cache, the browser's day-long cache is enough for one user; add a disk cache if shops start rate-limiting images.
    return Response(
        body,
        media_type=ctype,
        # sandbox: an SVG opened directly can't run scripts on our origin
        headers={
            "Cache-Control": "private, max-age=86400",
            "Content-Security-Policy": "sandbox",
        },
    )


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
        h = ProductHistory(p, histories(s, pid).get(pid, {}), TZ)
        context = {
            "p": p,
            "best": p.best,
            "next_check": checker.product_next_check(p),
            "error": error,
            "entered": entered or {},
            "shop_error": shop_error,
            "shop_entered": shop_entered,
            "chart": h.chart,
            "colors": h.colors,
            "verdict": h.verdict,
            "trends": h.trends,
            # where to buy: in stock first, then cheapest; shops without a price yet last
            "where": sorted(
                p.listings,
                key=lambda l: (
                    l.last_price is None,
                    l.last_in_stock is False,
                    l.last_price or 0,
                ),
            ),
        }
    return templates.TemplateResponse(
        request, "product.html", context, status_code=status_code
    )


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
    _, errors = await add_urls(urls, to_product=pid)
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


@app.get("/p/{pid}/merge", response_class=HTMLResponse)
def merge_page(request: Request, pid: int):
    with Session() as s:
        p = _get(s, pid)
        others = s.scalars(
            select(Product)
            .options(selectinload(Product.listings))
            .where(Product.id != pid)
            .order_by(Product.created_at.desc())
        ).all()
    return templates.TemplateResponse(request, "merge.html", {"p": p, "others": others})


@app.post("/p/{pid}/merge")
def merge(pid: int, into: int = Form(...)):
    """Move this product's shops into product `into`, which keeps its name and alerts."""
    with Session() as s:
        p, target = _get(s, pid), _get(s, into)
        if p.id == target.id:
            return RedirectResponse(f"/p/{pid}", status_code=303)
        for listing in list(p.listings):
            listing.product_id = target.id
        for g in p.groups:  # the groups it was in now hold the merged product
            g.lowest_total = None
            if target not in g.products:
                g.products.append(target)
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


def _set_alerts(o, target_price, drop_pct, notify_stock, notify_atl) -> None:
    """Validate and set the alert rules a product and a group share; raises Invalid."""
    o.target_price = _money(target_price, "target_price")
    o.drop_pct = _int(
        drop_pct,
        1,
        99,
        "drop_pct",
        "“{}” can't be used: the drop must be a whole percentage from 1 to 99, like 5.",
    )
    o.notify_stock, o.notify_atl = notify_stock, notify_atl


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
            _set_alerts(p, target_price, drop_pct, notify_stock, notify_atl)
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
        s.commit()
    return RedirectResponse(f"/p/{pid}?saved=1", status_code=303)


@app.post("/p/{pid}/delete")
def delete(pid: int):
    with Session() as s:
        p = _get(s, pid)
        for g in p.groups:  # a smaller total isn't a new lowest price
            g.lowest_total = None
        s.delete(p)
        s.commit()
    return RedirectResponse("/", status_code=303)


# --- groups ------------------------------------------------------------------------
# Products bought together (a PC's parts), with the product's alert rules applied to their total.


def _get_group(s, gid: int) -> Group:
    g = s.get(
        Group,
        gid,
        options=[selectinload(Group.products).selectinload(Product.listings)],
    )
    if g is None:
        raise HTTPException(404, "That group isn't in your list any more")
    return g


@app.get("/groups", response_class=HTMLResponse)
def groups_page(request: Request):
    with Session() as s:
        groups = s.scalars(
            select(Group)
            .options(selectinload(Group.products).selectinload(Product.listings))
            .order_by(Group.created_at.desc())
        ).all()
    return templates.TemplateResponse(request, "groups.html", {"groups": groups})


@app.post("/groups")
def create_group(name: str = Form("")):
    with Session() as s:
        g = Group(name=name.strip() or "New group")
        s.add(g)
        s.commit()
    return RedirectResponse(f"/g/{g.id}", status_code=303)


@app.get("/g/{gid}", response_class=HTMLResponse)
def group_page(request: Request, gid: int):
    return _render_group(request, gid)


def _render_group(
    request: Request,
    gid: int,
    error: Invalid | None = None,
    entered: dict | None = None,
    item_error: str | None = None,
    item_entered: str = "",
    status_code: int = 200,
):
    with Session() as s:
        g = _get_group(s, gid)
        others = s.scalars(
            select(Product)
            .options(selectinload(Product.listings))
            .where(Product.id.not_in([p.id for p in g.products]))
            .order_by(Product.created_at.desc())
        ).all()
        context = {
            "g": g,
            "total": g.offer,
            "cur": g.currency,
            "others": others,
            "error": error,
            "entered": entered or {},
            "item_error": item_error,
            "item_entered": item_entered,
        }
    return templates.TemplateResponse(
        request, "group.html", context, status_code=status_code
    )


@app.post("/g/{gid}/items")
async def add_items(
    request: Request, gid: int, product: str = Form(""), urls: str = Form("")
):
    """Add a product you track (`product`), or the products behind pasted links (`urls`, tracked if new)."""
    with Session() as s:
        _get_group(s, gid)
    ids, errors = await add_urls(urls) if urls.strip() else ([], [])
    if product.isdecimal():
        ids.append(int(product))
    with Session() as s:
        g = _get_group(s, gid)
        for p in s.scalars(select(Product).where(Product.id.in_(ids))):
            if p not in g.products:
                g.products.append(p)
                g.lowest_total = None  # a bigger total isn't a price rise
        s.commit()
    if errors:
        page = _render_group(
            request, gid, item_error=errors[0], item_entered=urls, status_code=400
        )
        return _invalid_page(page, f"/g/{gid}")
    return RedirectResponse(f"/g/{gid}", status_code=303)


@app.post("/g/{gid}/items/{pid}/delete")
def remove_item(gid: int, pid: int):
    with Session() as s:
        g = _get_group(s, gid)
        if p := next((p for p in g.products if p.id == pid), None):
            g.products.remove(p)
            g.lowest_total = None  # a smaller total isn't a new lowest price
            s.commit()
    return RedirectResponse(f"/g/{gid}", status_code=303)


@app.post("/g/{gid}/rules")
def save_group_rules(
    request: Request,
    gid: int,
    name: str = Form(""),
    target_price: str = Form(""),
    drop_pct: str = Form(""),
    notify_stock: bool = Form(False),
    notify_atl: bool = Form(False),
):
    with Session() as s:
        g = _get_group(s, gid)
        try:
            _set_alerts(g, target_price, drop_pct, notify_stock, notify_atl)
        except Invalid as e:
            s.rollback()
            entered = {
                "name": name,
                "target_price": target_price,
                "drop_pct": drop_pct,
                "notify_stock": notify_stock,
                "notify_atl": notify_atl,
            }
            return _invalid_page(
                _render_group(request, gid, error=e, entered=entered, status_code=400),
                f"/g/{gid}",
            )
        g.name = name.strip() or g.name
        s.commit()
    return RedirectResponse(f"/g/{gid}?saved=1", status_code=303)


@app.post("/g/{gid}/delete")
def delete_group(gid: int):
    """Delete the group only: its products stay tracked."""
    with Session() as s:
        s.delete(_get_group(s, gid))
        s.commit()
    return RedirectResponse("/groups", status_code=303)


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
