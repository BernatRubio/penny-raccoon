from decimal import Decimal

import pytest

from app.extract import extract, parse_price
from app.fetch import blocked_reason
from app.stores import load_stores, match_store
from tests.conftest import fixture_html

STORES = load_stores()


def run(name, url):
    return extract(fixture_html(name), url, match_store(url, STORES))


# --- real pages (saved with `python -m app.check URL --save ...`) ---------------------


@pytest.mark.parametrize(
    "name,url,price,method",
    [
        (
            "amazon_es_in_stock",
            "https://www.amazon.es/dp/B09B8X9RGM",
            "34.63",
            "selectors",
        ),
        (
            "pccomponentes",
            "https://www.pccomponentes.com/grand-theft-auto-vi-standard-ed-gta-vi-ciab-ps5",
            "79.99",
            "json-ld",
        ),
        (
            "mediamarkt_es",
            "https://www.mediamarkt.es/es/product/_software-microsoft-office-365-personal-1-ano-1574167.html",
            "99",
            "json-ld",
        ),
        (
            "elcorteingles",
            "https://www.elcorteingles.es/electronica/A14040667-0195949508967-pr-auriculares-de-boton-apple-earpods-con-mando-y-microfono-blanco/",
            "19",
            "json-ld",
        ),
    ],
)
def test_real_pages(name, url, price, method):
    ex = run(name, url)
    assert ex.price == Decimal(price)
    assert ex.currency == "EUR"
    assert ex.in_stock is True
    assert ex.method == method
    assert ex.title and ex.image.startswith("https://")


def test_amazon_unavailable_has_no_price_but_is_out_of_stock():
    ex = run("amazon_es_unavailable", "https://www.amazon.es/dp/B0D1XD1ZV3")
    assert ex.price is None
    assert ex.in_stock is False


def test_bot_walls_are_detected_and_real_pages_are_not():
    reason = blocked_reason(403, fixture_html("fnac_blocked"))
    assert reason and "DataDome" in reason
    for name in (
        "amazon_es_in_stock",
        "pccomponentes",
        "mediamarkt_es",
        "elcorteingles",
    ):
        assert blocked_reason(200, fixture_html(name)) is None, name


# --- schema.org shapes seen in the wild ---------------------------------------------


def page(body: str) -> str:
    return f"<html><head><title>Shop</title>{body}</head><body></body></html>"


def jsonld(data: str) -> str:
    return page(f'<script type="application/ld+json">{data}</script>')


def test_jsonld_graph_and_aggregate_offer():
    ex = extract(
        jsonld("""{"@context":"https://schema.org","@graph":[
        {"@type":"WebPage","name":"x"},
        {"@type":"Product","name":"Lamp","image":[{"@type":"ImageObject","url":"/img/lamp.jpg"}],
         "offers":{"@type":"AggregateOffer","lowPrice":"12.50","highPrice":"20","priceCurrency":"EUR",
                   "availability":"https://schema.org/OutOfStock"}}]}"""),
        "https://shop.test/lamp",
    )
    assert (ex.title, ex.price, ex.currency, ex.in_stock) == (
        "Lamp",
        Decimal("12.50"),
        "EUR",
        False,
    )
    assert ex.image == "https://shop.test/img/lamp.jpg"


def test_jsonld_prefers_offer_for_this_url_and_price_specification():
    ex = extract(
        jsonld("""{"@type":"Product","name":"Mug","offers":[
        {"@type":"Offer","url":"https://shop.test/mug?c=red","price":"9.00","priceCurrency":"EUR"},
        {"@type":"Offer","url":"https://shop.test/mug?c=blue",
         "priceSpecification":{"price":7.5,"priceCurrency":"EUR"},"priceCurrency":"EUR"}]}"""),
        "https://shop.test/mug?c=blue",
    )
    assert ex.price == Decimal("7.5")


def test_microdata():
    html = """<html><body><div itemscope itemtype="https://schema.org/Product"><h1 itemprop="name">Chair</h1>
      <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
        <meta itemprop="price" content="45.90"><meta itemprop="priceCurrency" content="EUR">
        <link itemprop="availability" href="https://schema.org/InStock"></div></div></body></html>"""
    ex = extract(html, "https://shop.test/chair")
    assert (ex.title, ex.price, ex.in_stock, ex.method) == (
        "Chair",
        Decimal("45.90"),
        True,
        "microdata",
    )


def test_meta_tags_only():
    ex = extract(
        page("""<meta property="og:title" content="Desk"><meta property="og:image" content="https://cdn/desk.jpg">
        <meta property="product:price:amount" content="199.00"><meta property="product:price:currency" content="EUR">"""),
        "https://shop.test/desk",
    )
    assert (ex.title, ex.price, ex.currency, ex.method) == (
        "Desk",
        Decimal("199.00"),
        "EUR",
        "meta",
    )


def test_no_price_found():
    ex = extract(page(""), "https://shop.test/x")
    assert ex.price is None and ex.method is None


@pytest.mark.parametrize(
    "html",
    [
        "  \n ",
        (
            '<?xml version="1.0" encoding="utf-8"?>\n<html><head>'
            '<meta property="product:price:amount" content="9.99"></head></html>'
        ),
    ],
)
def test_blank_and_xhtml_pages_dont_crash(html):
    ex = extract(html, "https://shop.test/x")
    assert ex.price == (Decimal("9.99") if "xml" in html else None)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1.234,56 €", "1234.56"),
        ("€1,234.56", "1234.56"),
        ("29,99 €", "29.99"),
        (19, "19"),
        ("12.50", "12.50"),
        ("1.299", "1299"),
        ("1.299.000", "1299000"),
        ("0", None),
        ("gratis", None),
        (None, None),
        ("24.7956", "24.80"),
        (19.989999999999998, "19.99"),
        ("0.004", None),
        ("NaN", None),
        (float("nan"), None),
        ("Infinity", None),
    ],
)
def test_parse_price(raw, expected):
    assert parse_price(raw) == (Decimal(expected) if expected else None)
