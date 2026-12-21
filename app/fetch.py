"""Get a product page's HTML, with plain HTTP (browser-like TLS) or the optional anti-detect browser."""

import os
from dataclasses import dataclass

from curl_cffi import AsyncSession

# The optional browser container. Empty turns browser fetching off.
BROWSER_URL = os.environ.get("BROWSER_URL", "http://browser:3000").rstrip("/")
BROWSER_OFF = "The browser isn't running; start it (docker compose --profile browser up -d) to retry with it"
ACCEPT_LANGUAGE = os.environ.get("ACCEPT_LANGUAGE", "es-ES,es;q=0.9,en;q=0.8")

# Only markers that appear on bot walls, never on normal pages. Plain "captcha" and
# "/cdn-cgi/challenge-platform" are on real MediaMarkt / PcComponentes pages, so they're out.
BLOCK_MARKERS = {
    "/errors/validatecaptcha": "Amazon showed a captcha",
    "captcha-delivery.com": "The shop's bot protection (DataDome) blocked the request",
    "px-captcha": "The shop's bot protection (PerimeterX) blocked the request",
    "cf-chl-": "Cloudflare showed a challenge page",
    "<title>just a moment...</title>": "Cloudflare showed a challenge page",
    "<title>robot check</title>": "Amazon showed a captcha",
}


class FetchError(Exception):
    """A fetch that produced no usable page. The message is shown to the user as is."""


@dataclass
class Page:
    html: str
    status: int
    mode: str  # "http" or "browser"


def blocked_reason(status: int, html: str) -> str | None:
    lower = html.lower()
    for marker, reason in BLOCK_MARKERS.items():
        if marker in lower:
            return reason
    if status in (403, 429, 503):
        return f"The shop refused the request (HTTP {status})"
    return None


async def fetch_http(url: str) -> Page:
    try:
        async with AsyncSession(impersonate="chrome", timeout=30) as s:
            r = await s.get(
                url, headers={"Accept-Language": ACCEPT_LANGUAGE}, allow_redirects=True
            )
    except Exception as e:
        raise FetchError(f"Couldn't reach the shop: {e}") from e
    return Page(r.text, r.status_code, "http")


async def fetch_image(url: str) -> tuple[bytes, str]:
    """A product image and its content type. Fetched here, not by the browser: some shops (coolmod)
    set a cookie on a redirect first, and phones block that cookie on a cross-site <img>."""
    try:
        async with AsyncSession(impersonate="chrome", timeout=15) as s:
            r = await s.get(
                url,
                headers={"Accept": "image/avif,image/webp,image/*,*/*;q=0.8"},
                allow_redirects=True,
            )
    except Exception as e:
        raise FetchError(f"Couldn't reach the shop: {e}") from e
    ctype = r.headers.get("content-type", "")
    # never serve a shop's HTML (or anything else) from our own origin
    if r.status_code != 200 or not ctype.startswith("image/"):
        raise FetchError(
            f"The shop sent no image (HTTP {r.status_code}, {ctype or 'no type'})"
        )
    return r.content, ctype


async def final_url(url: str) -> str:
    """Where a short link (amzn.eu/d/…) leads, read from the redirects without downloading the page; `url` if unreachable."""
    try:
        async with (
            AsyncSession(impersonate="chrome", timeout=15) as s,
            s.stream(
                "GET",
                url,
                headers={"Accept-Language": ACCEPT_LANGUAGE},
                allow_redirects=True,
            ) as r,
        ):
            return r.url
    except Exception:  # noqa: BLE001 - whatever went wrong, keep the link as pasted
        return url


async def fetch_browser(url: str, wait_for: str | None = None) -> Page:
    """Ask the optional browser container (browser/server.py) to load the page."""
    if not BROWSER_URL:
        raise FetchError(BROWSER_OFF)
    try:
        async with AsyncSession(timeout=90) as s:  # its page load is capped at ~70 s
            r = await s.get(
                f"{BROWSER_URL}/fetch",
                params={"url": url, **({"wait_for": wait_for} if wait_for else {})},
            )
    except Exception as e:
        raise FetchError(BROWSER_OFF) from e
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 or "html" not in body:
        raise FetchError(
            f"The browser couldn't load the page: {body.get('error') or f'HTTP {r.status_code}'}"
        )
    return Page(body["html"], int(body.get("status") or 0), "browser")
