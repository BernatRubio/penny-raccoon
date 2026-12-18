"""The app ↔ browser-container contract: app.fetch.fetch_browser against the real browser/server.py, fake browser."""

import importlib.util
import threading
from pathlib import Path

import pytest

from app import fetch
from app.fetch import FetchError, fetch_browser

spec = importlib.util.spec_from_file_location(
    "browser_server", Path(__file__).parent.parent / "browser" / "server.py"
)
assert spec and spec.loader
server_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server_mod)


class FakeBrowser:
    """Just enough of Playwright's sync Browser for server.fetch()."""

    def __init__(self):
        self.visited, self.closed_contexts = [], 0

    def is_connected(self):
        return True

    def new_context(self, **_):
        browser = self

        class Page:
            def goto(self, url, **_):
                browser.visited.append(url)
                if "boom" in url:
                    raise RuntimeError("NS_ERROR_NET_RESET\nstack…")
                return type("Resp", (), {"status": 200})()

            def wait_for_selector(self, sel, **_):
                raise TimeoutError("slow page")  # must not fail the fetch

            def wait_for_load_state(self, *_, **__):
                pass

            def content(self):
                return "<html><title>ok</title></html>"

        class Ctx:
            def route(self, *_):
                pass

            def new_page(self):
                return Page()

            def close(self):
                browser.closed_contexts += 1

        return Ctx()


@pytest.fixture
def service(monkeypatch):
    browser = FakeBrowser()
    srv = server_mod.make_server(browser, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        fetch, "BROWSER_URL", f"http://127.0.0.1:{srv.server_address[1]}"
    )
    yield browser
    srv.shutdown()


async def test_fetch_through_the_browser_service(service):
    page = await fetch_browser("https://shop.test/p?a=1&b=2", wait_for="#price")
    assert (page.status, page.mode, page.html) == (
        200,
        "browser",
        "<html><title>ok</title></html>",
    )
    # query string survives the round trip
    assert service.visited == ["https://shop.test/p?a=1&b=2"]
    assert service.closed_contexts == 1


async def test_browser_errors_become_readable(service):
    with pytest.raises(
        FetchError, match="The browser couldn't load the page: NS_ERROR_NET_RESET$"
    ):
        await fetch_browser("https://shop.test/boom")
    assert service.closed_contexts == 1  # context closed even on failure
    with pytest.raises(FetchError, match="Only http"):
        await fetch_browser("file:///etc/passwd")


async def test_browser_off_or_unreachable(monkeypatch):
    monkeypatch.setattr(fetch, "BROWSER_URL", "")
    with pytest.raises(FetchError, match="--profile browser"):
        await fetch_browser("https://shop.test/x")
    # nothing listens there
    monkeypatch.setattr(fetch, "BROWSER_URL", "http://127.0.0.1:9")
    with pytest.raises(FetchError, match="--profile browser"):
        await fetch_browser("https://shop.test/x")
