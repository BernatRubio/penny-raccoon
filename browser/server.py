"""Fetch pages with one Camoucat (anti-detect Firefox) for the app, over plain HTTP.

    GET /fetch?url=https://…&wait_for=css  →  {"status": 200, "html": "…"}   (502 {"error": "…"} on failure)
    GET /healthz                           →  {"ok": true}

One page at a time on purpose: it keeps memory flat. Only the app can reach this, on the compose network.
"""

import json
import logging
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

PORT = int(os.environ.get("PORT", "3000"))
LOCALE = os.environ.get("LOCALE", "es-ES")
# the price is in the HTML; don't download the heavy parts
SKIP = {"image", "font", "media"}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("browser")


def fetch(browser, url: str, wait_for: str | None) -> dict:
    ctx = browser.new_context(locale=LOCALE)
    try:
        ctx.route(
            "**/*",
            lambda r: r.abort() if r.request.resource_type in SKIP else r.continue_(),
        )
        page = ctx.new_page()
        resp = page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        try:
            if wait_for:
                page.wait_for_selector(wait_for, timeout=15_000)
            else:
                page.wait_for_load_state("networkidle", timeout=10_000)
        except Exception:  # noqa: BLE001, S110
            pass  # a slow page is still worth reading; the app decides whether it's usable
        return {"status": resp.status if resp else 0, "html": page.content()}
    finally:
        ctx.close()


def make_server(browser, port: int = PORT) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parts = urlsplit(self.path)
            if parts.path == "/healthz":
                return self.reply(200, {"ok": browser.is_connected()})
            if parts.path != "/fetch":
                return self.reply(404, {"error": "Not found"})
            q = parse_qs(parts.query)
            url = q.get("url", [""])[0]
            # never file://, about:, etc.
            if urlsplit(url).scheme not in ("http", "https"):
                return self.reply(400, {"error": "Only http(s) pages can be fetched"})
            try:
                self.reply(200, fetch(browser, url, q.get("wait_for", [None])[0]))
            except Exception as e:  # noqa: BLE001 - any failure is a 502 for this page, not a dead server
                log.warning("Fetching %s failed: %s", url, e)
                self.reply(502, {"error": str(e).splitlines()[0]})
            if not browser.is_connected():
                log.error("The browser died; exiting so the container restarts")
                os._exit(1)

        # quieter than the default per-request stderr line
        def log_message(self, format, *args):
            log.debug(format, *args)

    # Single-threaded on purpose: Playwright's sync API must stay on one thread, and one page at a time is the plan.
    return HTTPServer(("0.0.0.0", port), Handler)


if __name__ == "__main__":
    from camoucat.sync_api import Camoucat  # pyright: ignore[reportMissingImports]  # only in the browser image; imported here so tests can load this file

    # Claim the host's own OS: canvas/WebGL stay genuine instead of noised (which reads as a hardened
    # Firefox). The Dockerfile deletes the other OSes' fonts, so don't change this without restoring them.
    with Camoucat(headless=True, os="linux", locale=LOCALE, telemetry=False) as browser:
        log.info("Fetching pages on port %d", PORT)
        make_server(browser).serve_forever()
