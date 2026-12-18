"""Store configs: YAML files that tell the checker how to fetch and read a shop's pages.

Any shop works without a config (generic extraction). A config is only needed when a
shop blocks plain HTTP, hides its price from structured data, or has noisy URLs.
"""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import yaml

BUNDLED_DIR = Path(__file__).resolve().parent.parent / "stores"
USER_DIR = Path(os.environ.get("DATA_DIR", "/data")) / "stores"

FETCH_MODES = ("auto", "http", "browser")

# Query params that only track the visitor. Kept conservative: dropping a real param
# (variant, size, sku) would track the wrong product. Store-specific noise goes in `canonical`.
TRACKING_PARAMS = re.compile(
    r"^(utm_.*|gclid|gbraid|wbraid|fbclid|msclkid|dclid|mc_cid|mc_eid|srsltid|_ga|_gl)$",
    re.IGNORECASE,
)


@dataclass
class Store:
    name: str
    domains: list[str]
    fetch: str = "auto"
    canonical_pattern: str | None = None
    canonical_url: str | None = None
    wait_for: str | None = None
    selectors: dict = field(default_factory=dict)
    offers_url: str | None = None
    offers_price: list[str] = field(default_factory=list)

    def canonicalize(self, url: str) -> str | None:
        return self._render(self.canonical_url, url)

    def offers_page(self, url: str) -> str | None:
        """Where this product's other sellers are listed, when the store config says."""
        return self._render(self.offers_url, url)

    def _render(self, template: str | None, url: str) -> str | None:
        """Fill `template` with the URL's host and the canonical pattern's groups."""
        if not (self.canonical_pattern and template):
            return None
        parts = urlsplit(url)
        m = re.search(self.canonical_pattern, parts.path)
        if not m:
            return None
        return template.format(m.group(0), *m.groups(), host=parts.hostname)


def _load_file(path: Path) -> Store:
    data = yaml.safe_load(path.read_text()) or {}
    fetch = data.get("fetch", "auto")
    if fetch not in FETCH_MODES:
        raise ValueError(f"{path}: fetch must be one of {FETCH_MODES}, got {fetch!r}")
    canonical = data.get("canonical") or {}
    if missing := [k for k in ("name", "domains") if not data.get(k)]:
        raise ValueError(f"{path}: needs {' and '.join(missing)}")
    if bool(canonical.get("pattern")) != bool(canonical.get("url")):
        raise ValueError(f"{path}: canonical needs both pattern and url")
    offers = data.get("offers") or {}
    if bool(offers.get("url")) != bool(offers.get("price")):
        raise ValueError(f"{path}: offers needs both url and price")
    if offers.get("url") and not canonical.get("pattern"):
        raise ValueError(f"{path}: offers needs a canonical pattern to build its url")
    return Store(
        name=data["name"],
        domains=[d.lower().removeprefix("www.") for d in data["domains"]],
        fetch=fetch,
        canonical_pattern=canonical.get("pattern"),
        canonical_url=canonical.get("url"),
        wait_for=data.get("wait_for"),
        selectors=data.get("selectors") or {},
        offers_url=offers.get("url"),
        offers_price=offers.get("price") or [],
    )


def load_stores(dirs: list[Path] | None = None) -> list[Store]:
    """Bundled configs first; a user config with the same file name replaces the bundled one."""
    files: dict[str, Path] = {}
    for d in dirs or [BUNDLED_DIR, USER_DIR]:
        if d.is_dir():
            for f in sorted(d.glob("*.y*ml")):
                files[f.stem] = f
    return [_load_file(f) for f in files.values()]


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def match_store(url: str, stores: list[Store]) -> Store | None:
    host = host_of(url)
    for store in stores:
        if any(host == d or host.endswith("." + d) for d in store.domains):
            return store
    return None


def clean_url(url: str, store: Store | None = None) -> str:
    """Canonical form of a product URL: store rule if any, else drop tracking params and fragment."""
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"Not a web address: {url!r}")
    if store and (canon := store.canonicalize(url)):
        return canon
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not TRACKING_PARAMS.match(k)
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc.lower(), parts.path, urlencode(query), "")
    )
