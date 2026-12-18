"""Debug a product URL: how it's fetched, whether the shop blocks it, what gets extracted.

python -m app.check <url> [--mode http|browser] [--save tests/fixtures/name.html.gz]
"""

import argparse
import asyncio
import gzip
import re

from app.checker import with_offers
from app.extract import extract
from app.fetch import FetchError, blocked_reason, fetch_browser, fetch_http
from app.stores import clean_url, load_stores, match_store


def slim(html: str) -> str:
    """Drop scripts (except JSON-LD), styles, SVGs and comments so a saved fixture stays small."""
    html = re.sub(
        r"<script(?![^>]*application/ld\+json)[^>]*>.*?</script>",
        "",
        html,
        flags=re.DOTALL | re.IGNORECASE,
    )
    html = re.sub(
        r"<(style|svg|noscript)[^>]*>.*?</\1>",
        "",
        html,
        flags=re.DOTALL | re.IGNORECASE,
    )
    return re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)


async def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("url")
    ap.add_argument("--mode", choices=["http", "browser"], default="http")
    ap.add_argument("--save", help="write the fetched page (slimmed) to this file")
    args = ap.parse_args()

    store = match_store(args.url, load_stores())
    url = clean_url(args.url, store)
    print(
        f"url:     {url}\nstore:   {store.name if store else '(generic)'}  config fetch={store.fetch if store else 'auto'}"
    )
    try:
        page = await (
            fetch_browser(url, store.wait_for if store else None)
            if args.mode == "browser"
            else fetch_http(url)
        )
    except FetchError as e:
        raise SystemExit(f"fetch:   failed: {e}")
    print(f"fetch:   {page.mode}, HTTP {page.status}, {len(page.html):,} bytes")
    print(f"blocked: {blocked_reason(page.status, page.html) or 'no'}")
    ex = await with_offers(extract(page.html, url, store), url, store, page.mode)
    for k, v in vars(ex).items():
        print(f"  {k:9} {v}")
    if args.save:
        # Small pages are usually bot walls whose marker lives in a script: keep them whole.
        html = slim(page.html) if len(page.html) > 100_000 else page.html
        with (gzip.open if args.save.endswith(".gz") else open)(args.save, "wt") as f:
            f.write(html)
        print(f"saved:   {args.save}")


if __name__ == "__main__":
    asyncio.run(main())
