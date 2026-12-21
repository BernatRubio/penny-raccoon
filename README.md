> [!NOTE]
> **Penny Raccoon is young.** It's in daily use, but settings and the database layout may still change between versions; upgrades migrate your data automatically. Back up `penny.db` before updating.

<p align="center">
    <img src="app/static/icons/favicon.svg" width="138" alt="Penny Raccoon"/>
</p>

<h1 align="center">Penny Raccoon</h1>
<p align="center"><strong>🦝 A small, self-hosted price tracker for the shops you actually use<br/>Paste a product link, and Raccoon tells you the moment it gets cheaper</strong></p>

<div align="center">
    <a href="https://github.com/BernatRubio/penny-raccoon/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/BernatRubio/penny-raccoon/actions/workflows/ci.yml/badge.svg"></a>
    <img alt="Self-hosted" src="https://img.shields.io/badge/self--hosted-yes-2ea44f?style=flat">
    <img alt="Python 3.13" src="https://img.shields.io/badge/python-3.13-3776ab?style=flat&logo=python&logoColor=white">
    <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white">
    <img alt="htmx" src="https://img.shields.io/badge/htmx-3366cc?style=flat&logo=htmx&logoColor=white">
    <img alt="SQLite" src="https://img.shields.io/badge/SQLite-003b57?style=flat&logo=sqlite&logoColor=white">
    <img alt="Docker or Podman" src="https://img.shields.io/badge/Docker%20%7C%20Podman-2496ed?style=flat&logo=docker&logoColor=white">
    <img alt="Apprise notifications" src="https://img.shields.io/badge/alerts-100%2B%20services-e2a72e?style=flat">
</div>

<br/>

> **Stop refreshing product pages. Let the raccoon watch them.**

One container, about 100 MB of memory, your data in a single SQLite file. Works on desktop and phone, in light and dark mode.

<p align="center">
    <img src="docs/screenshots/products.png" width="860" alt="Penny Raccoon's product list: six tracked products, two highlighted because they dropped in price or came back in stock since the last visit, each compared with its own history (lowest on record, high price, steady price)">
</p>

---

## Why Penny Raccoon

- **Any shop, no code.** Most shops already publish their product data (JSON-LD, microdata) for search engines. Raccoon reads that, so a new shop usually just works. The ones that don't get a ten-line YAML file, not a code change.
- **Knows a real deal.** Every price is compared with that product's own history: lowest on record, cheaper than 84 % of the days tracked, or a high price. Facts, not advice.
- **Never guesses.** If a price can't be read, nothing is stored. The product is flagged with the reason in plain words, and you're told once if it keeps failing. No more "price: 0" or a captcha page saved as the product name.
- **Light by default.** A ~300 MB image that idles at ~100 MB of RAM. The anti-detect browser for stubborn shops is an optional add-on you start only if you need it.
- **One product, many shops.** Track the same thing at Amazon and any other shop; see the best price, where it is, and one alert for all of them.
- **Alerts wherever you are.** ntfy, Telegram, email, Gotify, Discord and 100+ more through [Apprise](https://github.com/caronc/apprise/wiki).
- **Your data stays home.** No accounts, no cloud, no tracking. Fonts and scripts are served by the app itself.

## Features

### Is it a good price?

<table>
    <tr>
        <td width="50%" align="center" valign="top"><img src="docs/screenshots/decision.png" width="400" alt="Today's price, 34,63 €, marked lowest on record and 12,25 € below average, with a Buy at Amazon button, a bar placing it between the low and high, and the target price reached"></td>
        <td width="50%" valign="top"><b>The answer first</b><ul><li>Today's best price against every day tracked: <i>Lowest on record</i>, <i>Good price</i>, <i>Usual price</i> or <i>High price</i></li><li>How far it is from the average, and where it sits between the low and the high</li><li>Your target: reached, or how much to go</li><li>One button to buy at the cheapest shop</li><li>Needs two weeks of prices before it compares; until then it says so</li></ul></td>
    </tr>
</table>

### Prices across shops

<table>
    <tr>
        <td width="50%" align="center" valign="top"><img src="docs/screenshots/chart.png" width="400" alt="Price history chart with a line per shop, a tooltip showing both shops' prices on 28 Nov, and the lowest price marked"></td>
        <td width="50%" valign="top"><b>Every day's best price, per shop</b><ul><li>One line per shop, each day showing its lowest price</li><li>Hover or tap to see that day's price at every shop</li><li>Days when no shop had it in stock are shaded</li><li>The lowest price so far is marked on the line</li><li>Zoom to 1 month, 3 months, 1 year or everything</li></ul></td>
    </tr>
    <tr>
        <td width="50%" align="center" valign="top"><img src="docs/screenshots/shops.png" width="400" alt="Where to buy: Amazon marked cheapest at 34,63 €, down 37 % in 30 days, and a second shop at 36,99 €, each with a 90-day trend line and a Buy button"></td>
        <td width="50%" valign="top"><b>Where to buy</b><ul><li>Paste another shop's link to compare, or merge two products you already track</li><li>In stock first, cheapest on top, with a Buy button for each</li><li>Each shop shows its 30-day change, a 90-day trend line, stock, lowest price and last check</li><li>Each shop keeps one colour in the list, the legend and the chart</li></ul></td>
    </tr>
</table>

### Alerts, notifications and your phone

<table>
    <tr>
        <td width="50%" align="center" valign="top"><img src="docs/screenshots/alerts.png" width="400" alt="Alert settings: target price, drop percentage, back in stock, new lowest price, check interval"></td>
        <td width="50%" valign="top"><b>Alerts that mean something</b><ul><li>When the price is at or below your target</li><li>When it drops at least X % in one go, with the resulting price shown as you type</li><li>When it's back in stock, and at every new lowest price</li><li>Alerts use the best price across all shops and say where it is</li><li>They fire when something changes, not on every check</li><li>Groups get the same alerts on their total: put a PC's parts in one group and hear when the whole build is cheap enough</li></ul></td>
    </tr>
    <tr>
        <td width="50%" align="center" valign="top"><img src="docs/screenshots/settings.png" width="320" alt="Settings panel with an ntfy address, a test button, and a field to add another address"></td>
        <td width="50%" valign="top"><b>Settings, without leaving the page</b><ul><li>Add, remove and test alert addresses from a side panel</li><li>Secrets in addresses are masked on screen</li><li>Or set them once in <code>.env</code> with <code>NOTIFY_URLS</code></li></ul></td>
    </tr>
    <tr>
        <td width="50%" align="center" valign="top"><img src="docs/screenshots/phone-dark.png" width="240" alt="Penny Raccoon on a phone in dark mode"></td>
        <td width="50%" valign="top"><b>Made for the phone too</b><ul><li>Install it as an app (PWA) over HTTPS</li><li>On Android, share a product from any shop's app straight into Raccoon</li><li>Follows your system's light or dark mode</li></ul></td>
    </tr>
</table>

Products that dropped in price or came back in stock since your last visit are highlighted and listed first. Filters narrow the list to good prices, drops, restocks, problems or paused products; click a column heading to sort by name, price, change or how good the price is. With more than ten products, a search box finds one by name or shop.

## Quick start

```sh
git clone https://github.com/BernatRubio/penny-raccoon && cd penny-raccoon
cp .env.example .env        # set APP_PASSWORD at least
docker compose up -d        # or: podman-compose up -d; pulls the images from ghcr.io
```

Open **http://localhost:8080** (any username, your `APP_PASSWORD`), paste a product link and press **Track price**. Then open **⚙ Settings** and add where alerts should go.

If a shop starts blocking automated visitors (its products show *"Can't read… the browser isn't running"*), start the optional browser as well:

```sh
docker compose --profile browser up -d
```

## Configuration

All optional, in `.env`:

| Variable | Default | What it does |
|---|---|---|
| `APP_PASSWORD` | *(none)* | Password for the web UI (any username). Leave empty only behind your own auth proxy. |
| `NOTIFY_URLS` | *(none)* | Alert addresses ([Apprise format](https://github.com/caronc/apprise/wiki)), space or comma separated. Adds to the ones set in ⚙ Settings. |
| `CHECK_INTERVAL_MIN` | `360` | Minutes between checks of each product. Each product can override it. |
| `TZ` | `UTC` | Your time zone, for dates and the chart's days. |
| `ACCEPT_LANGUAGE` | `es-ES,…` | The language shops should answer in. |
| `DOMAIN_SPACING_S` | `10` | Seconds between two requests to the same shop, to stay polite. |
| `BROWSER_URL` | `http://browser:3000` | Where the optional browser listens. Empty turns browser fetching off. |
| `LOG_LEVEL` | `INFO` | `DEBUG` shows every check. |

## Supported shops

Any shop that publishes product data in its pages (JSON-LD, microdata or meta tags) should work without setup. Amazon (.es, .de, .fr, .it, .co.uk, .com…) has a bundled config: plain requests usually work, and after a captcha it switches to the browser by itself. Shops that block automated visitors even in the browser (some DataDome setups) show as *Can't read*. For anything else, see [Adding or fixing a shop](#adding-or-fixing-a-shop).

## How a price is read

1. **Fetch** the page with a client that looks like a normal browser. If the shop answers with a bot wall (captcha, Cloudflare, DataDome…), retry in the optional browser and remember to use it for that shop from then on.
2. **Read** the price, first match wins: shop config (CSS selectors) → JSON-LD → microdata → meta tags. No price but other sellers listed (Amazon's *See all buying options*)? Take the cheapest new offer, without shipping.
3. **Never guess.** No price means a failed check: nothing is saved, the product shows why, and you get one alert after 5 failures in a row. An out-of-stock page without a price is a real answer, not a failure.

## Adding or fixing a shop

See what Raccoon reads from any link:

```sh
docker compose exec app python -m app.check 'https://shop.example/product/123'
docker compose exec app python -m app.check 'https://shop.example/product/123' --mode browser
```

If the price is missing or wrong, add a YAML file to `/data/stores/` (in the `penny-data` volume). A file with the same name as a bundled one in [`stores/`](stores/) replaces it. Restart the app to load it.

```yaml
name: Example Shop
domains: [shop.example]
fetch: auto            # auto | http | browser
canonical:             # optional: one URL per product, without tracking junk
  pattern: '/product/(\d+)'
  url: 'https://{host}/product/{1}'
wait_for: '.price'     # browser only: wait for this element
selectors:             # 'css' = element text, 'css@attr' = attribute; first match wins
  price: ['.price-now', 'meta[itemprop=price]@content']
  title: ['h1']
  image: ['#main-image@src']
  in_stock:
    selector: '.availability'
    out_if_contains: ['Out of stock', 'Sold out']
offers:                # optional: when the page has no price, the cheapest of these on another page
  url: 'https://{host}/product/{1}/sellers'   # filled like canonical.url
  price: ['.seller .price']
```

## Running it well

- **Containers.** `app` (~300 MB image, ~100 MB of RAM) runs the web UI, the scheduler, the checks and SQLite. `browser` is optional (~2.3 GB image, 0.5–1 GB of RAM, capped at 1.5 GB): an anti-detect Firefox ([Camoucat](https://camoubrowser.com)), big because looking like a real desktop takes real fonts, WebGL and codecs. It's never published to the host.
- **Backups.** Everything lives in `/data/penny.db` in the `penny-data` volume, notification addresses included, so keep backups private.
- **Updates.** `docker compose pull && docker compose up -d`. `:latest` is the latest release; set `:0.1` in `compose.yaml` to stay on a minor version, or `:main` for the newest build. Database upgrades run on start. Both images scan clean with Trivy for fixable HIGH and CRITICAL issues.
- **Reverse proxy.** Pass the original `Host` header (Caddy does by default; nginx needs `proxy_set_header Host $host;`). Form posts from other sites are refused. HTTPS is needed to install it on a phone.

## Development

```sh
uv sync
uv run pytest                                          # offline: uses saved pages in tests/fixtures
uv run ruff format . && uv run ruff check --fix .      # what CI checks
DATA_DIR=./data uv run --env-file .env uvicorn app.main:app --reload   # needs .env (cp .env.example .env)
uv run python -m app.check URL --save tests/fixtures/shop.html.gz   # capture a page as a test fixture
docker compose --profile browser build && ./tests/smoke.sh --browser  # the containers, as CI tests them
```

Python 3.13, FastAPI, SQLAlchemy + Alembic, Jinja + [htmx](https://htmx.org), [uPlot](https://github.com/leeoniya/uPlot) for charts, [curl_cffi](https://github.com/lexiforest/curl_cffi) and [extruct](https://github.com/scrapinghub/extruct) for reading pages, [Apprise](https://github.com/caronc/apprise) for alerts. The app talks to the optional browser over a tiny HTTP API (`browser/server.py`), so only that image carries Playwright.

## Acknowledgements

Penny Raccoon started as a rethink of [Discount-Bandit](https://github.com/Cybrarist/Discount-Bandit), whose idea of a self-hosted, multi-shop tracker it shares. Typeface: [Instrument Sans](https://github.com/Instrument/instrument-sans) (OFL).

## License

[MIT](LICENSE)
