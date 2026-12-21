"""Web layer: formatting, 'found since your last visit', visit cookies, share target, CSRF."""

import base64
from datetime import timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import checker, main, products
from app.db import Group, Listing, NotifyTarget, PricePoint, Product, Session, utcnow
from app.format import TZ, money
from app.history import ProductHistory

client = TestClient(main.app)  # no `with`: the background check loop stays off
ORIGIN = {"Origin": "http://testserver"}


@pytest.mark.parametrize(
    "amount,cur,text",
    [
        (D("1234.5"), "EUR", "1.234,50\u00a0€"),
        (D("34.63"), "EUR", "34,63\u00a0€"),
        (D(9), "GBP", "£9.00"),
        (D(5), "CHF", "5.00\u00a0CHF"),
        (None, "EUR", "–"),
    ],
)
def test_money(amount, cur, text):
    assert money(amount, cur) == text


@pytest.fixture
def stash(monkeypatch):
    # don't fetch anything
    monkeypatch.setattr(checker, "in_background", lambda coro: coro.close())
    now = utcnow()
    with Session() as s:
        s.execute(delete(Product))
        s.execute(delete(Group))
        s.execute(delete(NotifyTarget))

        def product(name, history):
            l = Listing(
                url=f"https://shop.test/{name}",
                domain="shop.test",
                title=name,
                currency="EUR",
                last_checked_at=now,
            )
            s.add(Product(name=name, listings=[l]))
            s.flush()
            for hours_ago, price, stock in history:
                s.add(
                    PricePoint(
                        listing_id=l.id,
                        at=now - timedelta(hours=hours_ago),
                        price=D(price),
                        in_stock=stock,
                    )
                )
            prices = [D(h[1]) for h in history]
            l.last_price, l.last_in_stock, l.lowest_price, l.highest_price = (
                prices[-1],
                history[-1][2],
                min(prices),
                max(prices),
            )

        product("cheaper", [(100, "50", True), (1, "40", True)])
        product("restocked", [(100, "20", False), (1, "20", True)])
        product("pricier", [(100, "10", True), (1, "12", True)])
        product("same", [(100, "30", True)])
        s.commit()
    return now


def rows_by_title(since, show=""):
    with Session() as s:
        ctx = main.table(s, since, show)
    return ctx, {r.product.title: r for r in ctx["rows"]}


def test_table_moves_highlights_and_filters(stash):
    ctx, rows = rows_by_title(stash - timedelta(hours=10))
    assert {t: (r.move.kind if r.move else None) for t, r in rows.items()} == {
        "cheaper": "drop",
        "restocked": "back",
        "pricier": "rise",
        "same": None,
    }
    assert rows["cheaper"].move.pct == 20
    # only good news since the visit is highlighted, and it comes first
    assert {t for t, r in rows.items() if r.is_new} == {"cheaper", "restocked"}
    assert [r.is_new for r in ctx["rows"]] == [True, True, False, False]
    assert {k: n for k, _, n in ctx["chips"]} == {
        "good": 0,
        "dropped": 1,
        "back": 1,
        "problems": 0,
        "paused": 0,
    }

    _, dropped = rows_by_title(stash - timedelta(hours=10), "dropped")
    assert list(dropped) == ["cheaper"]
    # changes happened before this visit
    _, old_visit = rows_by_title(stash - timedelta(minutes=10))
    assert not any(r.is_new for r in old_visit.values())


def test_visit_window(stash):
    client.cookies.clear()
    first = client.get("/")
    # first visit: nothing to compare
    assert "Your products" in first.text and "is-new" not in first.text
    long_ago = (stash - timedelta(hours=10)).isoformat(timespec="seconds")
    client.cookies.clear()
    client.cookies.set("seen_at", long_ago, domain="testserver.local")
    page = client.get("/").text
    assert page.count('class="is-new') == 2 and "Changed since your last visit" in page
    # a reload a minute later still highlights the same rows: seen_prev carries the old visit
    assert client.cookies.get("seen_prev") == long_ago
    assert client.get("/").text.count('class="is-new') == 2


def test_actions_return_to_the_list_but_never_off_site(stash):
    with Session() as s:
        pid = s.query(Product).filter_by(name="same").one().id
    r = client.post(
        f"/p/{pid}/toggle",
        data={"next": "/?show=paused"},
        headers=ORIGIN,
        follow_redirects=False,
    )
    assert r.headers["location"] == "/?show=paused"
    for evil in ("//evil.test/x", "https://evil.test", "/\\evil.test"):
        r = client.post(
            f"/p/{pid}/toggle",
            data={"next": evil},
            headers=ORIGIN,
            follow_redirects=False,
        )
        assert r.headers["location"] == f"/p/{pid}", evil


def test_settings_panel_notification_addresses(monkeypatch, stash):
    HX = {**ORIGIN, "HX-Request": "true"}
    monkeypatch.setenv("NOTIFY_URLS", "tgram://123456:SECRETTOKEN/987654")
    # opened as a page (a bookmark): the app opens with the panel
    r = client.get("/settings", follow_redirects=False)
    assert r.headers["location"] == "/?settings=open"
    r = client.post("/settings/notifications", data={"url": "not a thing"}, headers=HX)
    assert (
        r.status_code == 400
        and "isn&#39;t one Apprise understands" in r.text
        and 'value="not a thing"' in r.text
    )
    assert "<html" not in r.text  # the panel's content only, not a whole page
    client.post(
        "/settings/notifications",
        data={"url": "ntfy://ntfy.sh/my-secret-topic"},
        headers=HX,
    )
    panel = client.post(
        "/settings/notifications",
        data={"url": "ntfy://ntfy.sh/my-secret-topic"},
        headers=HX,
    ).text  # no duplicate
    # secrets masked
    assert (
        panel.count("my…ic") == 1
        and "my-secret-topic" not in panel
        and "SECRETTOKEN" not in panel
    )
    assert "Set in .env" in panel
    from app import alerts

    assert alerts.notify_urls() == [
        "tgram://123456:SECRETTOKEN/987654",
        "ntfy://ntfy.sh/my-secret-topic",
    ]
    sent = []

    async def fake_send(title, body):
        sent.append(title)
        return True

    monkeypatch.setattr(alerts, "send", fake_send)
    r = client.post("/settings/notifications/test", headers=HX)
    assert "Test notification sent" in r.text and sent == ["Penny Raccoon test"]
    with Session() as s:
        tid = s.query(NotifyTarget).one().id
    client.post(f"/settings/notifications/{tid}/delete", headers=HX)
    assert alerts.notify_urls() == ["tgram://123456:SECRETTOKEN/987654"]


def test_add_share_and_csrf(stash, monkeypatch):
    r = client.post(
        "/products",
        data={"urls": "https://www.amazon.es/Thing/dp/B09B8X9RGM?tag=x-21"},
        headers=ORIGIN,
        follow_redirects=False,
    )
    assert r.status_code == 303
    with Session() as s:
        assert (
            s.query(Listing)
            .filter_by(url="https://www.amazon.es/dp/B09B8X9RGM")
            .count()
            == 1
        )

    r = client.post(
        "/share",
        data={"text": "Mira https://www.amazon.es/dp/B09B8X9RGM"},
        headers={"Origin": "null"},
        follow_redirects=False,
    )
    # same product, not a duplicate
    assert r.status_code == 303 and r.headers["location"].startswith("/p/")
    same_product = r.headers["location"]

    async def follow(url):
        # only links that don't fit the shop's canonical rule are followed
        assert url == "https://amzn.eu/d/5hXyZab"
        return "https://www.amazon.es/Thing/dp/B09B8X9RGM?ref_=x"

    monkeypatch.setattr(products, "final_url", follow)
    r = client.post(
        "/share",
        data={"text": "Mira https://amzn.eu/d/5hXyZab"},
        headers={"Origin": "null"},
        follow_redirects=False,
    )
    # the app's short link is the same product too
    assert r.headers["location"] == same_product

    assert (
        client.post(
            "/products",
            data={"urls": "https://x.test/a"},
            headers={"Origin": "https://evil.test"},
        ).status_code
        == 403
    )
    assert client.post("/p/1/delete", headers={"Origin": "null"}).status_code == 403
    r = client.post("/products", data={"urls": "just words"}, headers=ORIGIN)
    assert (
        r.status_code == 400
        and "No web address found" in r.text
        and r.headers["HX-Push-Url"] == "/"
    )


def test_bad_alert_input_is_explained(stash):
    with Session() as s:
        pid = s.query(Product).filter_by(name="same").one().id
    r = client.post(f"/p/{pid}/rules", data={"target_price": "abc"}, headers=ORIGIN)
    assert r.status_code == 400 and "isn&#39;t a price" in r.text
    # once crashed with a 500
    for field, value in (("target_price", "nan"), ("interval_min", "²")):
        assert (
            client.post(
                f"/p/{pid}/rules", data={field: value}, headers=ORIGIN
            ).status_code
            == 400
        )
    r = client.post(
        f"/p/{pid}/rules",
        data={"drop_pct": "0.5", "target_price": "29,90"},
        headers=ORIGIN,
    )
    assert r.status_code == 400 and "whole percentage from 1 to 99" in r.text
    # the address bar stays on the product, not /rules
    assert r.headers["HX-Push-Url"] == f"/p/{pid}"
    # what you typed is kept
    assert 'value="0.5" aria-invalid="true"' in r.text and 'value="29,90"' in r.text
    # htmx drops 4xx responses unless told otherwise; without this config every error above is invisible
    assert '"[234].."' in r.text and '"swap": true' in r.text
    with Session() as s:
        # nothing saved from a rejected form
        assert s.get(Product, pid).target_price is None
    r = client.post(
        f"/p/{pid}/rules",
        data={"target_price": "29,90", "drop_pct": "10"},
        headers=ORIGIN,
        follow_redirects=False,
    )
    assert r.status_code == 303
    with Session() as s:
        p = s.get(Product, pid)
        assert (p.target_price, p.drop_pct, p.notify_stock) == (D("29.90"), 10, False)
    # Spanish thousands, not 1,30 €
    client.post(f"/p/{pid}/rules", data={"target_price": "1.299"}, headers=ORIGIN)
    with Session() as s:
        assert s.get(Product, pid).target_price == D(1299)


def test_busy_labels_follow_only_the_submitting_form():
    # htmx marks <body> busy for htmx.ajax calls (e.g. opening Settings). A page-wide ".htmx-request .busy"
    # flipped every button's label, so "Track price" visibly jumped. Busy styles must be scoped to forms.
    import re
    from pathlib import Path

    css = (Path(main.__file__).parent / "static" / "app.css").read_text()
    for selector in re.findall(r"([^{}]*\.htmx-request[^{}]*)\{", css):
        for part in selector.split(","):
            assert part.strip().startswith("form.htmx-request"), part.strip()


def ids_by_name():
    with Session() as s:
        return {p.name: p.id for p in s.query(Product)}


def test_add_and_remove_shops(stash):
    pid = ids_by_name()["same"]
    r = client.post(
        f"/p/{pid}/shops",
        data={"urls": "https://other.test/same-thing"},
        headers=ORIGIN,
        follow_redirects=False,
    )
    assert r.status_code == 303
    # a link already tracked as another product moves over, and the emptied product disappears
    client.post(
        f"/p/{pid}/shops", data={"urls": "https://shop.test/pricier"}, headers=ORIGIN
    )
    with Session() as s:
        p = s.get(Product, pid)
        assert sorted(l.url for l in p.listings) == [
            "https://other.test/same-thing",
            "https://shop.test/pricier",
            "https://shop.test/same",
        ]
        assert s.query(Product).filter_by(name="pricier").count() == 0
        # 12 € beats 30 € (other.test isn't read yet)
        assert p.best.url == "https://shop.test/pricier"
        lids = {l.url: l.id for l in p.listings}
    r = client.post(f"/p/{pid}/shops", data={"urls": "nope"}, headers=ORIGIN)
    assert (
        r.status_code == 400
        and 'id="shop-error"' in r.text
        and r.headers["HX-Push-Url"] == f"/p/{pid}"
    )

    for url in ("https://other.test/same-thing", "https://shop.test/pricier"):
        client.post(f"/p/{pid}/shops/{lids[url]}/delete", headers=ORIGIN)
    # the last shop stays
    client.post(
        f"/p/{pid}/shops/{lids['https://shop.test/same']}/delete", headers=ORIGIN
    )
    with Session() as s:
        assert [l.url for l in s.get(Product, pid).listings] == [
            "https://shop.test/same"
        ]


def test_merge_keeps_the_target_name_and_alerts(stash):
    ids = ids_by_name()
    with Session() as s:
        s.get(Product, ids["same"]).target_price = D(25)
        s.commit()
    assert "cheaper" in client.get(f"/p/{ids['same']}/merge").text
    r = client.post(
        f"/p/{ids['cheaper']}/merge",
        data={"into": ids["same"]},
        headers=ORIGIN,
        follow_redirects=False,
    )
    assert r.headers["location"] == f"/p/{ids['same']}#shops"
    with Session() as s:
        p = s.get(Product, ids["same"])
        assert (p.name, p.target_price, len(p.listings)) == ("same", D(25), 2)
        assert s.get(Product, ids["cheaper"]) is None
        # 30 € at "same" beats 40 € at "cheaper"
        assert p.best.last_price == D(30) and p.lowest_price == D(30)
    # the table shows one row with the best price; its change comes from the merged history
    _, rows = rows_by_title(stash - timedelta(hours=10))
    # 30 € was already the best before "cheaper" dropped to 40 €
    assert "cheaper" not in rows and rows["same"].move is None


def group_of():
    with Session() as s:
        g = s.scalar(select(Group))
        return g and (g.name, sorted(p.name for p in g.products), g.lowest)


def test_groups(stash):
    ids = ids_by_name()
    assert "No groups yet" in client.get("/groups").text
    r = client.post(
        "/groups", data={"name": " PC "}, headers=ORIGIN, follow_redirects=False
    )
    gid = int(r.headers["location"].removeprefix("/g/"))
    # pick a product you track, or paste its link (a link already tracked adds that product)
    client.post(f"/g/{gid}/items", data={"product": ids["cheaper"]}, headers=ORIGIN)
    client.post(
        f"/g/{gid}/items", data={"urls": "https://shop.test/pricier"}, headers=ORIGIN
    )
    assert group_of() == ("PC", ["cheaper", "pricier"], None)
    # 40 € + 12 €
    assert "52,00\u00a0€" in client.get(f"/g/{gid}").text
    assert "52,00\u00a0€" in client.get("/groups").text

    # an item nobody sells: no total, and the page says what it waits for
    with Session() as s:
        s.get(Product, ids["same"]).listings[0].last_in_stock = False
        s.commit()
    client.post(f"/g/{gid}/items", data={"product": ids["same"]}, headers=ORIGIN)
    page = client.get(f"/g/{gid}").text
    assert "Waiting for" in page and "<strong>same</strong> (out of stock)" in page
    assert "52,00" not in page

    r = client.post(f"/g/{gid}/items", data={"urls": "nope"}, headers=ORIGIN)
    assert r.status_code == 400 and 'id="item-error"' in r.text

    r = client.post(
        f"/g/{gid}/rules", data={"name": "PC", "target_price": "cheap"}, headers=ORIGIN
    )
    assert r.status_code == 400 and r.headers["HX-Push-Url"] == f"/g/{gid}"
    assert (
        'name="target_price" inputmode="decimal" autocomplete="off" value="cheap" aria-invalid="true"'
        in r.text
    )
    client.post(
        f"/g/{gid}/rules",
        data={"name": "Gaming PC", "target_price": "50", "notify_atl": "true"},
        headers=ORIGIN,
    )
    with Session() as s:
        g = s.get(Group, gid)
        assert (g.target_price, g.notify_stock, g.notify_atl) == (D(50), False, True)

    def set_lowest():
        with Session() as s:
            s.get(Group, gid).saw_total(D(1))
            s.commit()

    # any change of items starts the lowest total afresh, or a smaller group would look like a new lowest price
    set_lowest()
    client.post(f"/g/{gid}/items/{ids['same']}/delete", headers=ORIGIN)
    assert group_of() == ("Gaming PC", ["cheaper", "pricier"], None)
    set_lowest()
    client.post(f"/p/{ids['cheaper']}/delete", headers=ORIGIN)
    assert group_of() == ("Gaming PC", ["pricier"], None)
    # merging a product keeps it in its groups, as the product it merged into
    set_lowest()
    client.post(
        f"/p/{ids['pricier']}/merge", data={"into": ids["restocked"]}, headers=ORIGIN
    )
    assert group_of() == ("Gaming PC", ["restocked"], None)
    # so does moving a product's last shop to another product: that's a merge too
    set_lowest()
    client.post(
        f"/p/{ids['same']}/shops",
        # both of its shops, since the merge above
        data={"urls": "https://shop.test/restocked https://shop.test/pricier"},
        headers=ORIGIN,
    )
    assert group_of() == ("Gaming PC", ["same"], None)

    client.post(f"/g/{gid}/delete", headers=ORIGIN)
    assert group_of() is None
    assert set(ids_by_name()) == {"same"}  # the products stay


def test_chart_shows_every_shop_and_when_nobody_had_stock(stash):
    pid = ids_by_name()["restocked"]
    page = client.get(f"/p/{pid}").text
    assert "data-chart=" in page and "Shaded days: out of stock at every shop" in page
    # a product that never ran out has no shaded days, so no key either
    assert "Shaded days" not in client.get(f"/p/{ids_by_name()['cheaper']}").text
    with Session() as s:
        p = s.get(Product, pid)
        chart = ProductHistory(p, main.histories(s, pid)[pid], TZ).chart
    [series] = chart["series"]
    assert (
        series["label"] == "shop.test"
        and series["color"] == 1
        and series["best"] is True
    )
    # whole days, at least a week
    assert len(chart["days"]) >= 7 and all(d % 86400 == 43200 for d in chart["days"])
    # out of stock from 100 h ago until 1 h ago: the full days in between are gaps; today it's buyable again
    assert chart["gaps"] and chart["days"][-1] not in chart["gaps"]
    assert series["values"][-1] == 20.0 and all(
        series["values"][chart["days"].index(g)] is None for g in chart["gaps"]
    )


def test_shop_trend_starts_at_the_shops_first_price():
    from datetime import UTC
    from types import SimpleNamespace as NS

    p = NS(listings=[NS(id=1, last_price=D(50))])
    now = utcnow()
    seen_today = ProductHistory(p, {1: [(now, D(50), True)]}, UTC).trends[1]
    assert seen_today["change"] is None  # nothing to compare with yet: "—", not "0,0 %"
    # a flat line across the column, not a stub at its end
    assert seen_today["spark"] == ["0.0,10.0 80.0,10.0"]
    # 50 € yesterday, 40 € today: the sparkline starts at yesterday, top of the column
    p.listings[0].last_price = D(40)
    two_days = ProductHistory(
        p, {1: [(now - timedelta(days=1), D(50), True), (now, D(40), True)]}, UTC
    ).trends[1]
    assert two_days["change"] == -20 and two_days["spark"] == [
        "0.0,1.0 40.0,1.0 40.0,19.0 80.0,19.0"
    ]


def test_price_verdict_good_filter_sorting_and_product_page(stash):
    with Session() as s:
        l = Listing(
            url="https://shop.test/deal",
            domain="shop.test",
            title="deal",
            currency="EUR",
            last_checked_at=stash,
            last_price=D(35),
            last_in_stock=True,
            lowest_price=D(35),
            highest_price=D(60),
        )
        s.add(Product(name="deal", target_price=D("39.50"), listings=[l]))
        s.flush()
        s.add_all(
            [
                PricePoint(
                    listing_id=l.id,
                    at=stash - timedelta(days=40),
                    price=D(60),
                    in_stock=True,
                ),
                PricePoint(
                    listing_id=l.id,
                    at=stash - timedelta(hours=1),
                    price=D(35),
                    in_stock=True,
                ),
            ]
        )
        s.commit()
    _, good = rows_by_title(None, "good")
    assert list(good) == ["deal"] and good["deal"].verdict.level == "record"
    _, rows = rows_by_title(None)
    # four days of history: too soon to compare
    assert rows["cheaper"].verdict.level is None
    page = client.get("/").text
    assert (
        "Lowest on record" in page and 'href="/?show=good"' in page and ">New<" in page
    )

    with Session() as s:
        by_price = [r.product.title for r in main.table(s, None, sort="price")["rows"]]
    assert by_price == ["pricier", "restocked", "same", "deal", "cheaper"]
    with Session() as s:
        by_change = [
            r.product.title for r in main.table(s, None, sort="change")["rows"]
        ]
        by_compared = [
            r.product.title for r in main.table(s, None, sort="compared")["rows"]
        ]
    # -42 %, -20 %, +20 %; then no change or a restock
    assert by_change[:3] == ["deal", "cheaper", "pricier"]
    # the only record low; products too new to compare come after
    assert by_compared[0] == "deal"
    sorted_page = client.get("/?sort=price&show=good").text
    # the heading toggles back
    assert (
        'aria-sort="ascending"' in sorted_page and 'href="/?show=good"' in sorted_page
    )

    pid = ids_by_name()["deal"]
    page = client.get(f"/p/{pid}").text
    assert (
        "Buy at shop.test" in page
        and "The lowest price in the" in page
        and "below average" in page
    )
    # 60 € a month ago, 35 € now
    assert "Reached at shop.test" in page and "\u221241,7\u00a0%" in page
    with Session() as s:
        s.get(Product, pid).target_price = D(30)
        s.commit()
    assert "5,00\u00a0€ to go" in client.get(f"/p/{pid}").text


def test_password_guards_everything_but_public_files(monkeypatch):
    monkeypatch.setattr(main, "APP_PASSWORD", "s3cret")
    basic = lambda pw: {
        "Authorization": "Basic " + base64.b64encode(f"me:{pw}".encode()).decode()
    }
    assert client.get("/").status_code == 401
    assert client.get("/", headers=basic("wrong")).status_code == 401
    assert (
        client.get("/", headers={"Authorization": "Bearer s3cret"}).status_code == 401
    )
    assert client.get("/", headers=basic("s3cret")).status_code == 200
    assert client.get("/healthz").status_code == 200
    assert client.get("/manifest.webmanifest").status_code == 200


def test_product_image_is_served_from_our_origin(stash, monkeypatch):
    async def ok(url):
        assert url == "https://shop.test/a.jpg"
        return b"jpeg", "image/jpeg"

    async def fail(url):
        raise main.FetchError("The shop sent no image (HTTP 200, text/html)")

    with Session() as s:
        with_img, without = s.query(Listing).limit(2).all()
        with_img.image_url = "https://shop.test/a.jpg"
        pid, bare = with_img.product_id, without.product_id
        s.commit()
    monkeypatch.setattr(main, "fetch_image", ok)
    r = client.get(f"/p/{pid}/image")
    assert (r.status_code, r.content, r.headers["content-type"]) == (
        200,
        b"jpeg",
        "image/jpeg",
    )
    assert "max-age" in r.headers["cache-control"]
    assert f'src="/p/{pid}/image"' in client.get("/").text
    assert client.get(f"/p/{bare}/image").status_code == 404
    monkeypatch.setattr(main, "fetch_image", fail)
    assert client.get(f"/p/{pid}/image").status_code == 502
