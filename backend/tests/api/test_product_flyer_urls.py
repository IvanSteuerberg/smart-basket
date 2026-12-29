"""Only known public sources may leave the detail API."""

import pytest

from smart_basket.api.products import _flyer_reference, _retailer_reference

PAGE = "https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-019.jpg"
LIDL = "https://www.lidl.es/l/folletos/alimentacion-21-12"
LECLERC = "https://folletos.e-leclerc.es/eleclerc-spain/leon/2026/navidad/"


@pytest.mark.parametrize(
    ("chain", "url", "page"),
    [
        ("carrefour", PAGE, 19),
        ("carrefour", PAGE + "?width=1200&quality=80", 19),
        ("alcampo", PAGE.replace("carrefour", "alcampo") + "?width=480&quality=80", 19),
        ("lidl", LIDL, None),
        ("eleclerc", LECLERC, None),
        ("eleclerc", LECLERC + "?page=1", 1),
        ("eleclerc", LECLERC + "?page=36", 36),
        ("lidl", LIDL + "/view/flyer/page/14", 14),
    ],
)
def test_observed_flyer_links(chain, url, page):
    assert _flyer_reference(chain, url, page) == (url, page)


@pytest.mark.parametrize(
    ("chain", "url", "page"),
    [
        ("alcampo", PAGE, 19),
        ("carrefour", PAGE, 1),
        ("carrefour", PAGE, None),
        ("carrefour", PAGE + "?width=1200&quality=80&ref=x", 19),
        ("carrefour", PAGE.replace(".com/", ".com.example/"), 19),
        ("carrefour", PAGE.replace("/8157/", "/../"), 19),
        ("carrefour", LIDL, 19),
        ("lidl", LECLERC, None),
        ("lidl", LIDL.replace("https:", "http:"), None),
        ("lidl", LIDL.replace("www.", "someone@www."), None),
        ("lidl", LIDL.replace(".es/", ".es:443/"), None),
        ("lidl", LIDL.replace(".es/", ".es.example/"), None),
        ("lidl", LIDL.replace("/folletos/", "/productos/"), None),
        ("lidl", LIDL + "?url=https://example.org", None),
        ("lidl", LIDL + "\n", None),
        ("eleclerc", LECLERC + "#test", None),
        ("eleclerc", LECLERC + "?page=0", None),
        ("eleclerc", LECLERC + "?page=1&page=2", None),
        ("lidl", LIDL + "/view/flyer/page/0", None),
        ("lidl", LIDL + "/view/flyer/page/12?target=other", None),
        ("eleclerc", LECLERC + "?page=1&target=other", None),
        ("eleclerc", LECLERC + "%2e%2e/", None),
        ("eleclerc", LECLERC + "../", None),
        ("eleclerc", LECLERC.replace("eleclerc-spain", "other"), None),
        ("other", PAGE, 19),
    ],
)
def test_unverified_flyer_links_are_omitted(chain, url, page):
    assert _flyer_reference(chain, url, page) == (None, None)


@pytest.mark.parametrize(
    ("chain", "sku", "name", "url"),
    [
        ("alimerka", "10032768", "Vino", "https://www.alimerkaonline.es/10032768.html"),
        ("froiz", "6526", "Nuez moscada", "https://supermercado.froiz.com/producto/6526-nuez"),
        ("lupa", "27023", "Atún fresco", "https://www.lupaonline.com/santander/atun-027023"),
        ("gadis", "6403416", "Doble caldo", "https://www.gadisline.com/doble-caldo"),
    ],
)
def test_source_uses_the_chain_item_path(chain, sku, name, url):
    assert _retailer_reference(chain, sku, name, url) == url
    for suffix in ("?next=abc", "#fragment", "\n", "/redirect"):
        assert _retailer_reference(chain, sku, name, url + suffix) is None
    assert _retailer_reference("other", sku, name, url) is None
    assert _retailer_reference(chain, sku, name, url.replace("https:", "http:")) is None
    changed = url.replace(".com/", ".com.example/").replace(".es/", ".es.example/")
    assert _retailer_reference(chain, sku, name, changed) is None


def test_source_rejects_another_item_even_if_the_lupa_number_was_reused():
    url = "https://www.lupaonline.com/santander/manzana-2-kilos-26821"
    assert _retailer_reference("lupa", "26821", "Mantecado de Limón, Kilo", url) is None
    assert _retailer_reference("lupa", "26822", "Manzana", url) is None
    incomplete = "https://www.gadisline.com/caldo"
    assert _retailer_reference("gadis", "15", "Doble caldo", incomplete) is None
    other = "https://www.alimerkaonline.es/123.html"
    assert _retailer_reference("alimerka", "12", "Vino", other) is None
