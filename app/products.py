"""Which shops belong to which product: tracking pasted links, moving a shop, merging products."""

import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import checker
from app.db import Listing, Product, Session
from app.fetch import final_url
from app.stores import clean_url, host_of, match_store


async def add_urls(
    text: str, to_product: int | None = None
) -> tuple[list[int], list[str]]:
    """Track every link in `text`: as new products, or as more shops of product `to_product`.
    Returns (ids of the products involved, error messages)."""
    ids, errors = [], []
    for raw in re.findall(r"https?://\S+", text or ""):
        store = match_store(raw, checker.STORES)
        if store and store.canonical_pattern and not store.canonicalize(raw):
            # A short link (amzn.eu/d/…): store the product page it leads to, so both links are one product.
            raw = await final_url(raw)
            store = match_store(raw, checker.STORES)
        try:
            url = clean_url(raw, store)
        except ValueError as e:
            errors.append(str(e))
            continue
        with Session() as s:
            existing = s.scalar(select(Listing).where(Listing.url == url))
            if existing and (to_product is None or existing.product_id == to_product):
                ids.append(existing.product_id)
                continue
            # already tracked as another product: move that shop here
            if existing and to_product is not None:
                move_shop(s, existing, s.get(Product, to_product))
                s.commit()
                ids.append(to_product)
                continue
            listing = Listing(url=url, domain=host_of(url))
            if to_product is None:
                s.add(Product(listings=[listing]))
            else:
                listing.product_id = to_product
                s.add(listing)
            try:
                s.commit()
            except IntegrityError:  # the same link twice in one paste
                s.rollback()
                continue
            ids.append(listing.product_id)
            checker.in_background(checker.check_listing(listing.id))
    if not ids and not errors:
        errors.append(
            "No web address found. Paste a product link starting with https://"
        )
    return ids, errors


def move_shop(s, listing: Listing, to: Product) -> None:
    """Make `listing` a shop of product `to`. A product left without shops merged into `to`: its groups now hold `to`."""
    old = listing.product
    listing.product_id = to.id
    s.flush()
    s.refresh(old)
    if not old.listings:
        for g in old.groups:
            if to not in g.products:
                g.products.append(to)
        s.delete(old)
        s.flush()


def merge(s, p: Product, into: Product) -> None:
    """Move every shop of `p` into product `into`, which keeps its name and alerts."""
    for listing in list(p.listings):
        move_shop(s, listing, into)
