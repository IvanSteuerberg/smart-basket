"""Reproduce the evidence boundaries of a RadarSuper format check offline."""

import gzip
import hashlib
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from smart_basket.ingestion.carrefour import BASE_URL, parse_carrefour_product
from smart_basket.ingestion.carrefour_offers import API_PREFIX, build_offer_index
from smart_basket.ingestion.carrefour_offers import BASE_URL as OFFERS
from smart_basket.ingestion.format_audit import Archive, differences, web_offers

ITEM = {"key": "/carrefour/p/milk", "name": "Leche 2 x 500 ml", "price": "3.00"}
LISTING = "/carrefour/c/milk-35"


def save(root, archive, url, body):
    path = "raw/carrefour/test.gz"
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(gzip.compress(body.encode()))
    archive.read(root, url, path, hashlib.sha256(body.encode()).hexdigest(), 200)


def test_missing_or_damaged_pages_cannot_supply_products(tmp_path):
    archive = Archive("carrefour")
    save(tmp_path, archive, BASE_URL + "/carrefour", f'<a href="{LISTING}">Milk</a>')
    url = BASE_URL + LISTING
    path = "raw/carrefour/test.gz"
    archive.read(tmp_path, url, "raw/carrefour/gone.gz", "", 200)
    archive.read(tmp_path, url, path, "wrong", 200)
    (tmp_path / path).write_bytes(b"not gzip")
    archive.read(tmp_path, url, path, "", 200)
    with pytest.raises(ValueError, match="outside"):
        archive.read(tmp_path, url, "raw/carrefour/../alcampo/test.gz", "", 200)
    assert archive.counts["bad_digest"] == 1
    assert archive.counts["missing_files"] == 1
    assert archive.counts["unreadable_files"] == 1
    assert archive.expected - archive.found == {LISTING}
    assert not archive.products


def test_next_page_is_missing_until_verified_and_first_observation_wins(tmp_path):
    archive = Archive("carrefour")
    next_page = LISTING + "/pagina/2"
    page = '"item":' + json.dumps(ITEM)
    save(tmp_path, archive, BASE_URL + LISTING, page + f'<a href="{next_page}">Next</a>')
    assert archive.expected - archive.found == {next_page}
    save(tmp_path, archive, BASE_URL + next_page, page.replace("3.00", "2.00"))
    assert not archive.expected - archive.found
    assert archive.products["milk"].price == 3


def test_converted_multipack_historical_prices_and_announced_price():
    product = parse_carrefour_product(ITEM, category_code="milk")
    row = SimpleNamespace(
        canonical_unit="ud",
        base_quantity=2,
        base_unit="ud",
        pack_count=1,
        stated_quantity=Decimal("0.5"),
        stated_unit="l",
        stated_pack_count=2,
        measures={"ud": "2", "l": "1"},
        is_available=True,
        price=3,
        price_per_unit=Decimal("1.5"),
        announced_previous_price=None,
    )
    assert not differences("carrefour", product, row, check_price=True)
    row.price = 4
    row.price_per_unit = 2
    row.announced_previous_price = 5
    assert differences("carrefour", product, row, check_price=True) == [
        "price",
        "unit_price",
        "announced_previous",
    ]
    assert not differences("carrefour", product, row, check_price=False)
    stale = replace(product, price_is_current=False)
    assert differences("carrefour", stale, row, check_price=True) == ["availability"]
    row.pack_count = 2
    row.stated_quantity = 1
    row.measures = {}
    assert differences("carrefour", product, row, check_price=False) == [
        "declared",
        "comparable",
        "measures",
    ]


def test_archived_offer_mechanics_only_attach_at_the_same_price(tmp_path):
    archive = Archive("carrefour")
    item = {**ITEM, "price": "3,00 €", "badge_map": {"promotions": [{"name": "3x2"}]}}
    save(tmp_path, archive, OFFERS + API_PREFIX + "/x", json.dumps({"results": {"items": [item]}}))
    index = build_offer_index(archive.items)
    product = parse_carrefour_product(ITEM, category_code="milk")
    day = date(2026, 12, 27)
    offers = web_offers(index.attach(product), day)
    assert offers == {("nxm", None, None, 3, 2, False, day, None): 1}
    assert not web_offers(index.attach(replace(product, price=Decimal(4))), day)
