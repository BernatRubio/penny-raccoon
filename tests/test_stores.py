import pytest

from app.stores import clean_url, load_stores, match_store

STORES = load_stores()


@pytest.mark.parametrize(
    "url,expected",
    [
        (
            "https://www.amazon.es/Echo-Dot/dp/B09B8X9RGM/ref=sr_1_3?tag=foo-21&psc=1",
            "https://www.amazon.es/dp/B09B8X9RGM",
        ),
        (
            "https://amazon.es/gp/product/B09B8X9RGM?th=1",
            "https://amazon.es/dp/B09B8X9RGM",
        ),
        (
            "https://www.amazon.de/gp/aw/d/B09B8X9RGM",
            "https://www.amazon.de/dp/B09B8X9RGM",
        ),
        # app share link: kept, the fetch follows it
        ("https://amzn.eu/d/5hXyZab", "https://amzn.eu/d/5hXyZab"),
    ],
)
def test_amazon_urls_become_canonical(url, expected):
    amazon = match_store(url, STORES)
    assert amazon.name == "Amazon"
    assert clean_url(url, amazon) == expected


def test_generic_url_keeps_real_params_and_drops_tracking():
    url = "https://www.Shop.test/p/123?color=red&utm_source=mail&gclid=abc&size=42#reviews"
    assert (
        clean_url(url, match_store(url, STORES))
        == "https://www.shop.test/p/123?color=red&size=42"
    )


def test_subdomain_matches_but_lookalike_does_not():
    assert match_store("https://smile.amazon.de/dp/B000000000", STORES).name == "Amazon"
    assert match_store("https://notamazon.es/dp/B000000000", STORES) is None


@pytest.mark.parametrize(
    "bad", ["ftp://x.test/a", "javascript:alert(1)", "not a url", ""]
)
def test_rejects_non_web_addresses(bad):
    with pytest.raises(ValueError):
        clean_url(bad)


def test_user_config_overrides_bundled(tmp_path):
    from app.stores import BUNDLED_DIR

    (tmp_path / "amazon.yaml").write_text(
        "name: My Amazon\ndomains: [amazon.es]\nfetch: http\n"
    )
    stores = load_stores([BUNDLED_DIR, tmp_path])
    assert (
        match_store("https://www.amazon.es/dp/B09B8X9RGM", stores).name == "My Amazon"
    )


def test_a_config_without_name_or_domains_says_which_file(tmp_path):
    (tmp_path / "shop.yaml").write_text("fetch: http\n")
    with pytest.raises(ValueError, match=r"shop\.yaml: needs name and domains"):
        load_stores([tmp_path])


def test_a_canonical_pattern_without_url_says_which_file(tmp_path):
    (tmp_path / "shop.yaml").write_text(
        "name: Shop\ndomains: [shop.test]\ncanonical:\n  pattern: '/p/(\\d+)'\n"
    )
    with pytest.raises(
        ValueError, match=r"shop\.yaml: canonical needs both pattern and url"
    ):
        load_stores([tmp_path])
