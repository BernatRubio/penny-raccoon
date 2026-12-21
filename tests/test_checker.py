"""The check pipeline end to end, with the network replaced by saved pages."""

from decimal import Decimal

import pytest
from sqlalchemy import delete, select

from app import alerts, checker
from app.db import Domain, Group, Listing, PricePoint, Product, Session
from app.fetch import FetchError, Page
from tests.conftest import fixture_html

BLOCKED = Page(fixture_html("fnac_blocked"), 403, "http")
NO_PRICE = Page("<html><title>x</title></html>", 200, "http")


def jsonld_page(price, stock="InStock"):
    price_part = f'"price":"{price}",' if price is not None else ""
    return Page(
        f"""<html><script type="application/ld+json">{{"@type":"Product","name":"Thing","image":"https://i/x.jpg",
        "offers":{{{price_part}"priceCurrency":"EUR","availability":"https://schema.org/{stock}"}}}}</script></html>""",
        200,
        "http",
    )


@pytest.fixture
def net(monkeypatch):
    """Queue up pages for fetch_http / fetch_browser; record alerts instead of sending them."""
    state = {"http": [], "browser": [], "sent": []}

    async def http(url):
        # per-URL queue when a test sets one
        return state.get(url, state["http"]).pop(0)

    async def browser(url, wait_for=None):
        p = state["browser"].pop(0)
        return Page(p.html, p.status, "browser")

    async def send(title, body):
        state["sent"].append(body)

    monkeypatch.setattr(checker, "fetch_http", http)
    monkeypatch.setattr(checker, "fetch_browser", browser)
    monkeypatch.setattr(alerts, "send", send)
    return state


@pytest.fixture
def product():
    with Session() as s:
        s.execute(delete(Product))
        s.execute(delete(Group))
        s.execute(delete(Domain))
        p = Product(
            target_price=Decimal(50),
            listings=[Listing(url="https://shop.test/thing", domain="shop.test")],
        )
        s.add(p)
        s.commit()
        return p.id


def load(pid):
    """The product's first shop and its price points."""
    with Session() as s:
        l = s.get(Product, pid).listings[0]
        points = s.scalars(
            select(PricePoint)
            .where(PricePoint.listing_id == l.id)
            .order_by(PricePoint.id)
        ).all()
        return l, [(pt.price, pt.in_stock) for pt in points]


async def test_auto_mode_falls_back_to_browser_and_learns_it(net, product):
    net["http"] = [BLOCKED]
    net["browser"] = [jsonld_page("60")]
    await checker.check_product(product)
    p, _ = load(product)
    assert (p.last_price, p.last_method, p.consecutive_failures) == (
        Decimal(60),
        "browser",
        0,
    )
    with Session() as s:
        assert s.get(Domain, "shop.test").learned_fetch_mode == "browser"

    # next check goes straight to the browser
    net["browser"] = [jsonld_page("60")]
    await checker.check_product(product)
    assert net["http"] == []


async def test_history_alerts_and_out_of_stock(net, product):
    net["http"] = [
        jsonld_page("60"),
        jsonld_page("60"),
        jsonld_page(None, "OutOfStock"),
        jsonld_page(None, "OutOfStock"),
        jsonld_page("45"),
    ]
    for _ in range(5):
        await checker.check_product(product)
    p, points = load(product)
    # one point per change; out-of-stock carries the last price forward
    assert points == [(Decimal(60), True), (Decimal(60), False), (Decimal(45), True)]
    assert (p.last_price, p.last_in_stock, p.lowest_price, p.highest_price) == (
        Decimal(45),
        True,
        Decimal(45),
        Decimal(60),
    )
    [msg] = net["sent"]
    assert "target" in msg and "Back in stock" in msg and "Lowest price" in msg


async def test_failures_never_store_a_price_and_alert_once(net, product):
    net["http"] = [jsonld_page("60")] + [NO_PRICE] * 7
    net["browser"] = [NO_PRICE] * 7
    for _ in range(8):
        await checker.check_product(product)
    p, points = load(product)
    assert points == [(Decimal(60), True)]
    assert p.last_price == Decimal(60) and p.consecutive_failures == 7
    assert p.last_error and "Couldn't find a price" in p.last_error
    assert len(net["sent"]) == 1 and "Couldn't find a price" in net["sent"][0]


async def test_a_crashing_check_counts_as_a_failure_and_waits_its_turn(
    net, product, monkeypatch
):
    def boom(*_):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(checker, "extract", boom)
    net["http"] = [jsonld_page("60")]
    await checker.check_product(product)
    p, points = load(product)
    assert points == [] and p.consecutive_failures == 1 and p.last_error
    with Session() as s:
        # not retried on the next loop
        assert not checker._due(s.get_one(Listing, p.id), checker.utcnow())


async def test_alerts_use_the_best_offer_across_shops(net, product):
    with Session() as s:
        s.add(
            Listing(
                product_id=product, url="https://other.test/thing", domain="other.test"
            )
        )
        s.commit()
    net["https://shop.test/thing"] = [
        jsonld_page("60"),
        jsonld_page("60", "OutOfStock"),
    ]
    net["https://other.test/thing"] = [jsonld_page("70"), jsonld_page("48")]
    # 60 at shop, 70 at other: best 60, above the 50 target
    await checker.check_product(product)
    assert net["sent"] == []
    # shop sells out (best moves to other's 70), then other drops to 48
    await checker.check_product(product)
    [msg] = net["sent"]
    assert (
        "at or below your target" in msg
        and "Cheapest at other.test: https://other.test/thing" in msg
    )
    assert "Back in stock" not in msg  # the product never stopped being buyable


async def test_one_shop_selling_out_is_not_the_product_selling_out(net, product):
    with Session() as s:
        p = s.get(Product, product)
        p.target_price = None
        s.add(
            Listing(
                product_id=product, url="https://other.test/thing", domain="other.test"
            )
        )
        s.commit()
    net["https://shop.test/thing"] = [
        jsonld_page("60"),
        jsonld_page(None, "OutOfStock"),
        jsonld_page("60"),
    ]
    net["https://other.test/thing"] = [
        jsonld_page("65"),
        jsonld_page("65"),
        jsonld_page("65"),
    ]
    for _ in range(3):
        await checker.check_product(product)
    # other.test sold it the whole time: no "back in stock" when shop.test returns
    assert net["sent"] == []


async def test_a_network_error_falls_back_to_browser_without_learning_it(
    net, product, monkeypatch
):
    async def unreachable(url):
        raise FetchError("Couldn't reach the shop: timed out")

    monkeypatch.setattr(checker, "fetch_http", unreachable)
    net["browser"] = [jsonld_page("60")]
    await checker.check_product(product)
    assert load(product)[0].last_price == Decimal(60)
    with Session() as s:
        assert s.get(Domain, "shop.test") is None


async def test_amazon_without_a_buy_box_takes_the_cheapest_offer(net, product):
    url = "https://www.amazon.es/dp/B0BYZFH47F"
    with Session() as s:
        l = s.get_one(Product, product).listings[0]
        l.url, l.domain = url, "amazon.es"
        s.commit()
    offers_url = checker.match_store(url, checker.STORES).offers_page(url)
    net[url] = [Page('<html><span id="productTitle">GPU</span></html>', 200, "http")]
    net[offers_url] = [Page(fixture_html("amazon_es_offers"), 200, "http")]
    await checker.check_product(product)
    p, points = load(product)
    assert (p.last_price, p.currency, p.consecutive_failures) == (
        Decimal("846.57"),
        "EUR",
        0,
    )
    assert points == [(Decimal("846.57"), True)]


def test_migrate_keeps_the_app_log_level():
    # Alembic's env.py once ran fileConfig, which reset the root logger to WARNING and hid the checker's INFO logs.
    import logging

    from app.db import migrate

    root = logging.getLogger()
    before = root.level
    migrate()
    assert root.level == before


async def test_groups_alert_on_the_total_once_every_product_has_a_price(net, product):
    with Session() as s:
        cpu = s.get(Product, product)
        # only the group alerts here
        cpu.target_price, cpu.notify_stock, cpu.notify_atl = None, False, False
        case = Product(
            name="Case",
            notify_stock=False,
            notify_atl=False,
            listings=[Listing(url="https://shop.test/case", domain="shop.test")],
        )
        s.add(Group(name="PC", target_price=Decimal(100), products=[cpu, case]))
        s.commit()
        case_id = case.id
    net["https://shop.test/thing"] = [jsonld_page("60"), jsonld_page("45")]
    net["https://shop.test/case"] = [
        jsonld_page("50"),
        jsonld_page(None, "OutOfStock"),
        jsonld_page("50"),
    ]
    # 60 + no price yet: no total, so no alert; then 60 + 50 = 110, above the 100 target
    await checker.check_product(product)
    await checker.check_product(case_id)
    assert net["sent"] == []
    # 45 + 50 = 95
    await checker.check_product(product)
    [msg] = net["sent"]
    assert (
        "at or below your target of 100,00" in msg
        and "Lowest price seen so far: 95,00" in msg
    )
    assert "Case: 50,00\u00a0€ at shop.test" in msg
    # the case sells out: no total (no alert); back at 50: the same total, so no "new lowest"
    await checker.check_product(case_id)
    await checker.check_product(case_id)
    assert len(net["sent"]) == 2
    assert "Back in stock" in net["sent"][1] and "Lowest" not in net["sent"][1]
    with Session() as s:
        assert s.scalar(select(Group)).lowest_total == Decimal(95)
