"""Read product facts (title, image, price, currency, stock) out of a product page.

Sources, first hit wins per field: store CSS selectors → JSON-LD → microdata → meta tags.
`method` records which source gave the price, so the UI can say how a price was found.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin

import extruct
import lxml.html
from lxml.cssselect import CSSSelector
from price_parser import Price

from app.stores import Store

OUT_OF_STOCK = ("outofstock", "soldout", "discontinued", "out of stock", "oos")


@dataclass
class Extracted:
    title: str | None = None
    image: str | None = None
    price: Decimal | None = None
    currency: str | None = None
    in_stock: bool | None = None
    method: str | None = None

    def fill(self, other: "Extracted", method: str) -> None:
        """Take fields this one is still missing from `other`."""
        if self.price is None and other.price is not None:
            self.price, self.method = other.price, method
            self.currency = self.currency or other.currency
        for f in ("title", "image", "currency", "in_stock"):
            if getattr(self, f) is None and getattr(other, f) is not None:
                setattr(self, f, getattr(other, f))


def parse_price(value) -> Decimal | None:
    """Positive Decimal from a number or a price string such as '1.234,56 €'; None otherwise."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        d = Decimal(str(value))
    else:
        text = str(value).strip()
        # '1.299' is Spanish for 1299, never 1.30
        if re.fullmatch(r"[1-9]\d{0,2}(\.\d{3})+", text):
            text = text.replace(".", "")
        try:
            d = Decimal(text)  # schema.org prices are plain dot-decimal strings
        except InvalidOperation:
            d = Price.fromstring(text).amount
    # Round to cents like the database does, or a stored 24.80 reads as "higher" than 24.7956 on every check.
    d = d.quantize(Decimal("0.01")) if d is not None and d.is_finite() else None
    return d if d is not None and d > 0 else None


def parse_currency(text) -> str | None:
    if not text:
        return None
    text = str(text).strip()
    if len(text) == 3 and text.isalpha():
        return text.upper()
    return {"€": "EUR", "$": "USD", "£": "GBP"}.get(
        Price.fromstring(text).currency or ""
    )


def parse_stock(value) -> bool | None:
    if not value:
        return None
    v = str(value).lower().rsplit("/", 1)[-1].strip()
    return not any(m in v for m in OUT_OF_STOCK)


# --- store selectors ---------------------------------------------------------------


def _select(doc, spec: str) -> str | None:
    """'css' gives the element text, 'css@attr' an attribute. First non-empty match wins."""
    css, _, attr = spec.partition("@")
    for el in CSSSelector(css)(doc):
        val = el.get(attr) if attr else el.text_content()
        if val and val.strip():
            return " ".join(val.split())
    return None


def _first(doc, specs) -> str | None:
    for spec in [specs] if isinstance(specs, str) else specs or []:
        if val := _select(doc, spec):
            return val
    return None


def from_selectors(doc, selectors: dict) -> Extracted:
    out = Extracted(
        title=_first(doc, selectors.get("title")),
        image=_first(doc, selectors.get("image")),
    )
    if raw := _first(doc, selectors.get("price")):
        out.price, out.currency = parse_price(raw), parse_currency(raw)
    if (stock := selectors.get("in_stock")) and (
        text := _first(doc, stock["selector"])
    ):
        out.in_stock = not any(
            m.lower() in text.lower() for m in stock.get("out_if_contains", [])
        )
    return out


def cheapest(html: str, specs) -> Extracted:
    """The lowest price among every element the selectors match, e.g. a list of sellers' offers."""
    doc = lxml.html.fromstring(html.strip() or "<html></html>")
    found = [
        (price, raw)
        for css in ([specs] if isinstance(specs, str) else specs or [])
        for el in CSSSelector(css)(doc)
        if (price := parse_price(raw := el.text_content())) is not None
    ]
    if not found:
        return Extracted()
    price, raw = min(found)
    return Extracted(price=price, currency=parse_currency(raw))


# --- schema.org (JSON-LD and microdata) --------------------------------------------


def _is_product(node: dict) -> bool:
    types = node.get("@type")
    types = types if isinstance(types, list) else [types]
    return any(
        t in ("Product", "ProductGroup", "IndividualProduct", "ProductModel")
        for t in types
    )


def _products(node):
    """Yield every Product dict anywhere in the tree (handles @graph, nesting, lists)."""
    if isinstance(node, list):
        for n in node:
            yield from _products(n)
    elif isinstance(node, dict):
        if _is_product(node):
            yield node
        for v in node.values():
            if isinstance(v, (list, dict)):
                yield from _products(v)


def _as_list(v):
    return v if isinstance(v, list) else [v] if v is not None else []


def _offer_price(offer: dict):
    for key in ("price", "lowPrice"):
        if (p := parse_price(offer.get(key))) is not None:
            return p
    for spec in _as_list(offer.get("priceSpecification")):
        if isinstance(spec, dict) and (p := parse_price(spec.get("price"))) is not None:
            return p
    return None


def _image(v) -> str | None:
    for item in _as_list(v):
        if isinstance(item, str) and item:
            return item
        if isinstance(item, dict) and (u := item.get("url") or item.get("contentUrl")):
            return u if isinstance(u, str) else _image(u)
    return None


def from_schema(items: list, page_url: str) -> Extracted:
    out = Extracted()
    for product in _products(items):
        offers = []
        for o in _as_list(product.get("offers")):
            if isinstance(o, dict):
                offers.append(o)
                # AggregateOffer
                offers.extend(
                    x for x in _as_list(o.get("offers")) if isinstance(x, dict)
                )
        # shortcut: with several offers, prefer the one for this exact URL, else the first priced one;
        # upgrade to sku/variant matching if a store's variants show the wrong price.
        offers.sort(key=lambda o: o.get("url") != page_url)
        found = Extracted(
            title=product.get("name") or None, image=_image(product.get("image"))
        )
        for offer in offers:
            if (price := _offer_price(offer)) is not None:
                found.price = price
                found.currency = parse_currency(offer.get("priceCurrency"))
                found.in_stock = parse_stock(offer.get("availability"))
                break
        else:  # no priced offer: an out-of-stock listing often omits the price but still says so
            found.in_stock = next(
                (
                    s
                    for o in offers
                    if (s := parse_stock(o.get("availability"))) is not None
                ),
                None,
            )
        out.fill(found, "")
        if out.price is not None:
            break
    return out


# --- meta tags ---------------------------------------------------------------------


def from_meta(doc) -> Extracted:
    def meta(*names):
        for n in names:
            for el in doc.xpath(f'//meta[@property="{n}" or @name="{n}"]'):
                if el.get("content"):
                    return el.get("content").strip()
        return None

    price = meta("product:price:amount", "og:price:amount") or _first(
        doc, ["[itemprop=price]@content", "[itemprop=price]"]
    )
    title = meta("og:title") or _first(doc, "title")
    return Extracted(
        title=title,
        image=meta("og:image", "twitter:image"),
        price=parse_price(price),
        currency=parse_currency(
            meta("product:price:currency", "og:price:currency")
            or _first(doc, ["[itemprop=priceCurrency]@content"])
        ),
        in_stock=parse_stock(meta("product:availability", "og:availability")),
    )


# --- entry point -------------------------------------------------------------------


def extract(html: str, url: str, store: Store | None = None) -> Extracted:
    # lxml refuses text that starts with an XML declaration (XHTML pages) and blank pages.
    html = re.sub(r"^\s*<\?xml[^>]*\?>", "", html or "").strip() or "<html></html>"
    doc = lxml.html.fromstring(html, base_url=url)
    out = Extracted()
    if store and store.selectors:
        out.fill(from_selectors(doc, store.selectors), "selectors")
    data = extruct.extract(
        html,
        base_url=url,
        syntaxes=["json-ld", "microdata"],
        uniform=True,
        errors="ignore",
    )
    out.fill(from_schema(data.get("json-ld", []), url), "json-ld")
    out.fill(from_schema(data.get("microdata", []), url), "microdata")
    out.fill(from_meta(doc), "meta")
    if out.image:
        out.image = urljoin(url, out.image)
    return out
