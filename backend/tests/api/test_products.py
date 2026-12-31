"""Sections, product listing and product detail over a small synthetic catalog.

Chains, zones and taxonomy come from the packaged seed; the products, their prices and photos
exist only in the test database and are rolled back after each test.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from itertools import pairwise

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.api.recommendations import get_today
from smart_basket.flyers.eci_source import Edition
from smart_basket.flyers.eci_store import read_edition

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

IMAGE_ONE = "https://cdn.example/platano-1.jpg"
IMAGE_TWO = "https://cdn.example/platano-2.jpg"
IMAGE_PAN_ONE = "https://cdn.example/pan-1.jpg"
IMAGE_PAN_TWO = "https://cdn.example/pan-2.jpg"
IMAGE_YOGUR = "https://cdn.example/yogur-1.jpg"


@dataclass(frozen=True)
class Catalog:
    products: dict[str, int]
    canonicals: dict[str, int]


def _scalar(session: Session, sql: str, **params):
    return session.execute(text(sql), params).scalar_one()


def _chain_category(session: Session, chain_id: int, code: str, category_key: str) -> int:
    return _scalar(
        session,
        "insert into chain_category (chain_id, code, name, category_id)"
        " select :chain, :code, :code, id from category where key = :key returning id",
        chain=chain_id,
        code=code,
        key=category_key,
    )


def _canonical(session: Session, category_key: str, name: str) -> int:
    return _scalar(
        session,
        "insert into canonical_product (category_id, name, base_unit)"
        " select id, :name, 'kg' from category where key = :key returning id",
        key=category_key,
        name=name,
    )


def _product(
    session: Session,
    *,
    chain_id: int,
    chain_category_id: int,
    zone_id: int,
    sku: str,
    name: str,
    price: str | None,
    quantity: str | None = "1",
    unit: str | None = "kg",
    packaging: str | None = None,
    image_url: str | None = None,
    canonical_id: int | None = None,
    active: bool = True,
    available: bool = True,
) -> int:
    product_id = _scalar(
        session,
        "insert into chain_product"
        " (chain_id, chain_sku, name, base_quantity, base_unit, packaging, image_url,"
        "  chain_category_id, canonical_id, match_method, is_active)"
        " values (:chain, :sku, :name, :quantity, :unit, :packaging, :image,"
        "  :category, :canonical, :method, :active) returning id",
        chain=chain_id,
        sku=sku,
        name=name,
        quantity=Decimal(quantity) if quantity is not None else None,
        unit=unit if quantity is not None else None,
        packaging=packaging,
        image=image_url,
        category=chain_category_id,
        canonical=canonical_id,
        method="rule" if canonical_id is not None else None,
        active=active,
    )
    session.execute(
        text(
            "insert into chain_product_zone (chain_product_id, zone_id, is_available)"
            " values (:product, :zone, :available)"
        ),
        {"product": product_id, "zone": zone_id, "available": available},
    )
    if price is not None:
        session.execute(
            text(
                "insert into price_current (chain_product_id, zone_id, price, valid_from)"
                " values (:product, :zone, :price, '2026-11-13 05:00:00+00')"
            ),
            {"product": product_id, "zone": zone_id, "price": Decimal(price)},
        )
    return product_id


def seed_catalog(session: Session) -> Catalog:
    chain_id = _scalar(session, "select id from chain where code = 'mercadona'")
    zone_id = _scalar(
        session,
        "select z.id from zone z join chain c on c.id = z.chain_id"
        " where c.code = 'mercadona' and z.kind = 'warehouse' order by z.id limit 1",
    )
    session.execute(
        text(
            "insert into store (chain_id, zone_id, name, geom)"
            " values (:chain, :zone, 'Mercadona León',"
            "  st_setsrid(st_makepoint(-5.57, 42.6), 4326)::geography)"
        ),
        {"chain": chain_id, "zone": zone_id},
    )
    platanos = _chain_category(session, chain_id, "T-PLATANO", "platano")
    pan = _chain_category(session, chain_id, "T-PAN", "pan_molde")
    yogur = _chain_category(session, chain_id, "T-YOGUR", "yogur_natural")
    canonicals = {
        "platano": _canonical(session, "platano", "Plátano de Canarias"),
        "pan": _canonical(session, "pan_molde", "Pan de molde integral"),
        "yogur": _canonical(session, "yogur_natural", "Yogur natural"),
    }

    products: dict[str, int] = {}

    def add(sku: str, name: str, price: str | None, category: int, **fields) -> None:
        products[sku] = _product(
            session,
            chain_id=chain_id,
            chain_category_id=category,
            zone_id=zone_id,
            sku=sku,
            name=name,
            price=price,
            **fields,
        )

    add(
        "platano-1",
        "Plátano de Canarias",
        "1.50",
        platanos,
        image_url=IMAGE_ONE,
        canonical_id=canonicals["platano"],
    )
    add(
        "platano-2",
        "Plátano ecológico",
        "2.00",
        platanos,
        image_url=IMAGE_TWO,
        canonical_id=canonicals["platano"],
    )
    add("platano-3", "Fruta de temporada", "3.00", platanos)
    add(
        "platano-4",
        "Plátano de Canarias bolsa",
        "1.20",
        platanos,
        packaging="bolsa",
        canonical_id=canonicals["platano"],
    )
    add("platano-hidden", "Plátano no disponible", "1.00", platanos, available=False)
    add("platano-inactive", "Plátano retirado", "1.00", platanos, active=False)
    add("platano-noprice", "Plátano sin precio", None, platanos)
    add(
        "pan-1",
        "Pan de molde Hacendado",
        "2.00",
        pan,
        quantity="0.45",
        packaging="bolsa",
        image_url=IMAGE_PAN_ONE,
    )
    add(
        "pan-2",
        "Pan de molde integral Bimbo",
        "1.80",
        pan,
        quantity="0.45",
        image_url=IMAGE_PAN_TWO,
        canonical_id=canonicals["pan"],
    )
    add("pan-3", "Pan Bimbollos", "1.00", pan, quantity="0.45")
    add(
        "yogur-1",
        "Yogur natural Pascual",
        "2.10",
        yogur,
        image_url=IMAGE_YOGUR,
        canonical_id=canonicals["yogur"],
    )
    add("yogur-2", "Yogur griego", "1.00", yogur, quantity=None)
    add("yogur-alias", "Yogur natural Central Lechera", "1.50", yogur)
    session.flush()
    return Catalog(products=products, canonicals=canonicals)


@pytest.fixture
def catalog(session: Session) -> Catalog:
    return seed_catalog(session)


def _items(client, **params) -> list[dict]:
    response = client.get("/api/products", params={"size": 60, **params})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _names(client, **params) -> list[str]:
    return [item["name"] for item in _items(client, **params)]


def test_sections_count_what_they_list_and_choose_a_photo(client, catalog):
    response = client.get("/api/sections")
    assert response.status_code == 200
    sections = response.json()["sections"]
    assert [section["key"] for section in sections] == [
        "fruta_verdura",
        "lacteos_huevos",
        "panaderia",
    ]
    by_key = {section["key"]: section for section in sections}
    assert set(by_key["fruta_verdura"]) == {"key", "name", "products", "image_url"}
    assert by_key["fruta_verdura"]["products"] == 2
    assert by_key["fruta_verdura"]["image_url"] == IMAGE_ONE
    assert by_key["lacteos_huevos"]["products"] == 3
    assert by_key["lacteos_huevos"]["image_url"] == IMAGE_YOGUR
    assert by_key["panaderia"]["products"] == 3
    assert by_key["panaderia"]["image_url"] == IMAGE_PAN_ONE


def test_section_filter_uses_the_subtree(client, catalog):
    assert _names(client, section="fruta_verdura") == [
        "Plátano de Canarias bolsa",
        "Plátano de Canarias",
        "Plátano ecológico",
        "Fruta de temporada",
    ]
    assert len(_names(client, section="panaderia")) == 3
    assert len(_names(client, section="lacteos_huevos")) == 3


def test_category_filter_uses_the_subtree(client, catalog):
    assert len(_items(client, category="fruta")) == 4
    assert len(_items(client, category="platano")) == 4
    assert len(_items(client, category="lacteos_huevos")) == 3
    assert len(_items(client, category="yogures")) == 3


def test_search_tolerates_accents_plurals_and_connectors(client, catalog):
    assert _names(client, q="platanos") == [
        "Plátano de Canarias bolsa",
        "Plátano de Canarias",
        "Plátano ecológico",
    ]
    assert _names(client, q="plátano de canarias") == [
        "Plátano de Canarias bolsa",
        "Plátano de Canarias",
    ]
    assert _names(client, q="pan hacendado") == ["Pan de molde Hacendado"]


def test_search_matches_the_forms_of_the_category(client, catalog):
    assert len(_items(client, q="banana")) == 4
    assert _names(client, q="banana") == [
        "Plátano de Canarias bolsa",
        "Plátano de Canarias",
        "Plátano ecológico",
        "Fruta de temporada",
    ]


def test_search_relevance_ranks_prefix_above_other_matches(client, session, catalog):
    chain_id = _scalar(session, "select id from chain where code = 'mercadona'")
    zone_id = _scalar(
        session,
        "select z.id from zone z join chain c on c.id = z.chain_id"
        " where c.code = 'mercadona' and z.kind = 'warehouse' order by z.id limit 1",
    )
    yogur_cat = _scalar(session, "select id from chain_category where code = 'T-YOGUR'")
    _product(
        session,
        chain_id=chain_id,
        chain_category_id=yogur_cat,
        zone_id=zone_id,
        sku="bebida-platano",
        name="Bebida de plátano",
        price="0.50",
        quantity="1",
        unit="l",
    )
    session.flush()

    names = _names(client, q="platanos", sort="unit_price")
    assert "Bebida de plátano" in names
    assert names.index("Plátano de Canarias") < names.index("Bebida de plátano")
    assert names.index("Plátano de Canarias bolsa") < names.index("Bebida de plátano")


def test_prices_by_the_piece_and_by_the_kilo_are_not_mixed(session, client, catalog):
    # Most of the shelf is weighed; a single piece at 0,05 € is not the cheapest kilo.
    _product(
        session,
        chain_id=_scalar(session, "select id from chain where code = 'mercadona'"),
        chain_category_id=_scalar(session, "select id from chain_category where code = 'T-YOGUR'"),
        zone_id=_scalar(
            session,
            "select z.id from zone z join chain c on c.id = z.chain_id"
            " where c.code = 'mercadona' and z.kind = 'warehouse' order by z.id limit 1",
        ),
        sku="platano-suelto",
        name="Plátano suelto",
        price="0.05",
        quantity="1",
        unit="ud",
    )
    session.flush()

    listed = client.get("/api/products", params={"sort": "unit_price", "size": 60}).json()["items"]
    kinds = [item["base_unit"] == "ud" for item in listed if item["unit_price"] is not None]
    assert set(kinds) == {True, False}
    assert sum(a != b for a, b in pairwise(kinds)) == 1

    filtered = client.get(
        "/api/products", params={"sort": "unit_price", "size": 60, "max_price": "50"}
    ).json()["items"]
    assert [item["id"] for item in filtered] == [item["id"] for item in listed]


def test_sorts_and_paging(client, catalog):
    assert _names(client, sort="unit_price") == [
        "Plátano de Canarias bolsa",
        "Plátano de Canarias",
        "Yogur natural Central Lechera",
        "Plátano ecológico",
        "Yogur natural Pascual",
        "Pan Bimbollos",
        "Fruta de temporada",
        "Pan de molde integral Bimbo",
        "Pan de molde Hacendado",
        "Yogur griego",
    ]
    assert _names(client, sort="price") == [
        "Pan Bimbollos",
        "Yogur griego",
        "Plátano de Canarias bolsa",
        "Plátano de Canarias",
        "Yogur natural Central Lechera",
        "Pan de molde integral Bimbo",
        "Pan de molde Hacendado",
        "Plátano ecológico",
        "Yogur natural Pascual",
        "Fruta de temporada",
    ]
    assert _names(client, sort="name") == [
        "Fruta de temporada",
        "Pan Bimbollos",
        "Pan de molde Hacendado",
        "Pan de molde integral Bimbo",
        "Plátano de Canarias",
        "Plátano de Canarias bolsa",
        "Plátano ecológico",
        "Yogur griego",
        "Yogur natural Central Lechera",
        "Yogur natural Pascual",
    ]

    first = client.get(
        "/api/products",
        params={"section": "fruta_verdura", "sort": "name", "page": 1, "size": 2},
    ).json()
    assert first["total"] == 4
    assert first["page"] == 1
    assert first["size"] == 2
    assert [item["name"] for item in first["items"]] == [
        "Fruta de temporada",
        "Plátano de Canarias",
    ]
    second = client.get(
        "/api/products",
        params={"section": "fruta_verdura", "sort": "name", "page": 2, "size": 2},
    ).json()
    assert [item["name"] for item in second["items"]] == [
        "Plátano de Canarias bolsa",
        "Plátano ecológico",
    ]


def test_product_fields(client, catalog):
    items = {item["name"]: item for item in _items(client)}
    banana = items["Plátano de Canarias"]
    assert banana["id"] == catalog.products["platano-1"]
    assert banana["chain"] == "Mercadona"
    assert banana["price"] == "1.5"
    assert banana["unit_price"] == "1.5"
    assert banana["base_quantity"] == "1"
    assert banana["base_unit"] == "kg"
    assert banana["packaging"] is None
    assert banana["image_url"] == IMAGE_ONE

    pan = items["Pan de molde Hacendado"]
    assert pan["price"] == "2"
    assert pan["unit_price"] == "4.4444"
    assert pan["base_quantity"] == "0.45"
    assert pan["pack_quantity"] == "0.45"
    assert pan["packaging"] == "bolsa"
    assert pan["canonical"] is None

    loose = items["Yogur griego"]
    assert loose["base_quantity"] is None
    assert loose["pack_quantity"] is None
    assert loose["base_unit"] is None
    assert loose["unit_price"] is None


def test_swapping_uses_the_whole_pack_in_catalog_detail_and_alternatives(client, session, catalog):
    pid = catalog.products["platano-1"]
    session.execute(
        text("update chain_product set base_quantity=0.1000, pack_count=3 where id=:pid"),
        {"pid": pid},
    )
    detail = client.get(f"/api/products/{pid}").json()
    canonical = client.get(f"/api/canonicals/{detail['canonical']['id']}").json()
    for row in (
        detail,
        next(p for p in _items(client) if p["id"] == pid),
        next(p for p in canonical["products"] if p["id"] == pid),
    ):
        assert row["base_quantity"] == "0.1"
        assert row["pack_quantity"] == "0.3"
        assert row["pack_pieces"] == 3
        assert row["unit_price"] == "5"


def test_reviewed_inner_count_matches_in_search_product_and_canonical(
    client, session, catalog, monkeypatch
):
    from smart_basket.ingestion.verified_sizes import _PIECES

    pid = catalog.products["platano-1"]
    session.execute(
        text(
            "update chain_product set base_quantity=0.1, pack_count=2, packaging=null, "
            "measures=jsonb_build_object('ud',6) where id=:pid"
        ),
        {"pid": pid},
    )
    monkeypatch.setitem(
        _PIECES,
        ("mercadona", "platano-1"),
        ("Plátano de Canarias", None, (Decimal("0.1"), "kg", 2), Decimal(6)),
    )
    detail = client.get(f"/api/products/{pid}").json()
    canonical = client.get(f"/api/canonicals/{detail['canonical']['id']}").json()
    for row in (
        detail,
        next(p for p in _items(client) if p["id"] == pid),
        next(p for p in canonical["products"] if p["id"] == pid),
    ):
        assert row["pack_pieces"] == 6
        assert row["pack_quantity"] == "0.2"
    session.execute(text("update chain_product set packaging='new' where id=:pid"), {"pid": pid})
    assert client.get(f"/api/products/{pid}").json()["pack_pieces"] is None


def test_pack_pieces_use_the_stated_count_only_when_consistent(client, session, catalog):
    pid = catalog.products["platano-1"]
    for packs, expected in [(1, 4), (4, 4), (2, None)]:
        session.execute(
            text(
                "update chain_product set pack_count=:packs, measures=jsonb_build_object('ud',4)"
                " where id=:pid"
            ),
            {"pid": pid, "packs": packs},
        )
        assert client.get(f"/api/products/{pid}").json()["pack_pieces"] == expected


def test_price_date_is_the_last_observation_even_if_the_price_did_not_change(
    client, session, catalog
):
    product = catalog.products["platano-1"]
    session.execute(
        text("update price_current set last_seen_at = '2026-11-16 06:30+00'"),
    )
    listed = next(row for row in _items(client) if row["id"] == product)
    detail = client.get(f"/api/products/{product}").json()
    expected = datetime(2026, 11, 16, 6, 30, tzinfo=UTC)
    for row in [listed, detail, *detail["alternatives"]]:
        assert datetime.fromisoformat(row["price_seen_at"]) == expected


def test_brand_and_private_label_come_from_the_name(client, catalog):
    items = {item["name"]: item for item in _items(client)}
    assert items["Pan de molde Hacendado"]["brand"] == "Hacendado"
    assert items["Pan de molde Hacendado"]["private_label"] is True
    assert items["Pan de molde integral Bimbo"]["brand"] == "Bimbo"
    assert items["Pan de molde integral Bimbo"]["private_label"] is False
    assert items["Pan Bimbollos"]["brand"] is None
    assert items["Yogur natural Pascual"]["brand"] == "Pascual"
    assert items["Yogur natural Pascual"]["private_label"] is False
    assert items["Yogur natural Central Lechera"]["brand"] == "Central Lechera Asturiana"


def test_canonical_is_shown_when_set(client, catalog):
    items = {item["name"]: item for item in _items(client)}
    canonical = items["Plátano ecológico"]["canonical"]
    assert canonical == {
        "id": catalog.canonicals["platano"],
        "name": "Plátano de Canarias",
        "category_key": "platano",
        "category_name": "Plátano",
        "exact_only": False,
    }
    assert items["Fruta de temporada"]["canonical"] is None


def test_the_canonical_of_a_product_says_whether_its_category_has_shades(client, session, catalog):
    session.execute(text("update category set exact_only = true where key = 'platano'"))
    session.commit()

    listed = {item["name"]: item for item in _items(client)}["Plátano ecológico"]
    detail = client.get(f"/api/products/{catalog.products['platano-2']}").json()

    assert listed["canonical"]["exact_only"] is True
    assert detail["canonical"]["exact_only"] is True
    others = [
        item["canonical"]["exact_only"]
        for item in _items(client)
        if item["canonical"] is not None and item["canonical"]["category_key"] != "platano"
    ]
    assert others
    assert not any(others)


def test_priced_product_remains_visible_while_its_category_is_pending(client, session, catalog):
    session.execute(text("update chain_category set category_id = null where code = 'T-PLATANO'"))
    item = catalog.products["platano-3"]
    assert item in {p["id"] for p in _items(client)}
    assert item in {p["id"] for p in _items(client, chain="mercadona")}
    assert item in {p["id"] for p in _items(client, q="temporada")}
    assert item not in {p["id"] for p in _items(client, section="fruta_verdura")}
    detail = client.get(f"/api/products/{item}").json()
    assert detail["canonical"] is None
    assert detail["alternatives"] == []
    assert catalog.products["platano-1"] in {
        p["id"] for p in _items(client, section="fruta_verdura")
    }


def test_product_detail_lists_the_cheapest_alternatives(client, catalog):
    response = client.get(f"/api/products/{catalog.products['platano-2']}")
    assert response.status_code == 200
    detail = response.json()
    assert detail["name"] == "Plátano ecológico"
    assert [item["name"] for item in detail["alternatives"]] == [
        "Plátano de Canarias bolsa",
        "Plátano de Canarias",
    ]
    assert all(item["id"] != catalog.products["platano-2"] for item in detail["alternatives"])
    assert all(
        "flyer_url" not in item and "flyer_page" not in item for item in detail["alternatives"]
    )
    assert all("flyer_url" not in item and "flyer_page" not in item for item in _items(client))

    loose = client.get(f"/api/products/{catalog.products['yogur-2']}").json()
    assert loose["canonical"] is None
    assert loose["alternatives"] == []


def test_the_page_of_a_product_gets_the_original_photo_beside_the_copy(client, session, catalog):
    # The lists show the app's small copy; the page lays the photo of the chain over it.
    product_id = catalog.products["platano-1"]
    chain_photo = "https://prod-mercadona.imgix.net/images/platano.jpg"
    aldi_photo = "https://prd.an-pcm.com/platano.png"
    details = []
    for url in (chain_photo, aldi_photo):
        session.execute(
            text("update chain_product set image_url = :url where id = :id"),
            {"url": url, "id": product_id},
        )
        details.append(client.get(f"/api/products/{product_id}").json())

    assert details[0]["image_url"].startswith("/api/photos/")
    assert details[0]["image_full_url"] == chain_photo
    assert "width=360&" in details[1]["image_url"]
    assert "width=1024&" in details[1]["image_full_url"]


def test_eci_flyer_corroborates_only_the_published_pack(client, session):
    chain, zone = session.execute(
        text(
            "select c.id, z.id from chain c join zone z on z.chain_id = c.id "
            "where c.code = 'elcorteingles' and z.code = '24001'"
        )
    ).one()
    session.execute(
        text(
            "insert into store (chain_id, zone_id, name, geom) values "
            "(:chain, :zone, 'ECI', st_setsrid(st_makepoint(-5.57, 42.6), 4326)::geography)"
        ),
        {"chain": chain, "zone": zone},
    )
    pid = _product(
        session,
        chain_id=chain,
        zone_id=zone,
        chain_category_id=_chain_category(session, chain, "ECI-test", "pan_molde"),
        sku="test-bread",
        name="Pan de molde integral TRIGAL",
        price="3.10",
        quantity="0.4",
    )
    url = (
        "https://viewer.ipaper.io/el-corte-ingles/2026/eci/gc/ofertivos/supermercado/"
        "1216/ecisupermercado1226q2/"
    )
    edition = Edition(
        url,
        date(2026, 12, 16),
        date(2027, 1, 6),
        ("Test", "PAN DE MOLDE INTEGRAL TRIGAL 400 g. Unidad 2 ,99 € 7,48 € /kg"),
    )
    path = f"/api/products/{pid}"
    client.app.dependency_overrides[get_today] = lambda: edition.valid_from
    before = client.get(path).json()
    assert before["advertised_price"] is None
    assert "dry run" in read_edition(session, edition)
    assert not _scalar(session, "select count(*) from flyer where source = 'eci-ipaper'")
    for _ in range(2):
        assert "1 matched (saved)" in read_edition(session, edition, apply=True)
    assert _scalar(session, "select count(*) from flyer_offer") == 1
    assert _scalar(session, "select count(*) from promotion where chain_id = :id", id=chain) == 0
    after = client.get(path).json()
    assert after["advertised_price"] == {
        "price": "2.99",
        "valid_from": "2026-12-16",
        "valid_until": "2027-01-06",
        "page": 2,
        "url": url + "?page=2",
    }
    assert {**after, "advertised_price": None} == before
    for day in (date(2026, 12, 15), date(2027, 1, 7)):
        client.app.dependency_overrides[get_today] = lambda when=day: when
        assert client.get(path).json()["advertised_price"] is None
    client.app.dependency_overrides[get_today] = lambda: edition.valid_until
    assert client.get(path).json()["advertised_price"] == after["advertised_price"]
    session.execute(text("update chain_product set pack_count = 2 where id = :id"), {"id": pid})
    assert client.get(path).json()["advertised_price"] is None


def _flyer_product(session, chain):
    chain_id, zone_id = session.execute(
        text(
            "select c.id, z.id from chain c join zone z on z.chain_id = c.id "
            "where c.code = :chain and z.kind = 'chain'"
        ),
        {"chain": chain},
    ).one()
    session.execute(
        text(
            "insert into store (chain_id, zone_id, name, geom) values "
            "(:chain, :zone, 'Test', st_setsrid(st_makepoint(-5.57, 42.6), 4326)::geography)"
        ),
        {"chain": chain_id, "zone": zone_id},
    )
    product = _product(
        session,
        chain_id=chain_id,
        zone_id=zone_id,
        chain_category_id=_chain_category(session, chain_id, "test-flyer", "platano"),
        sku="test-flyer",
        name="Plátano de prueba",
        price="1.50",
    )
    return product, chain_id, zone_id


@pytest.mark.parametrize("chain", ["alcampo", "carrefour"])
def test_flyer_page_requires_a_current_product_on_the_same_chain(client, session, chain):
    product, chain_id, _ = _flyer_product(session, chain)
    path = f"/api/products/{product}"
    url = f"https://radarsuper.com/img/s/chain-leaflets/{chain}/123/page-004.jpg"
    flyer_id = _scalar(
        session,
        "insert into flyer (chain_id, source, slug, title, valid, pages, applies) "
        "values (:chain, 'radarsuper', 'test', 'Test', '[2026-12-01,2027-01-01)', 5, true) "
        "returning id",
        chain=chain_id,
    )
    session.execute(
        text(
            "insert into flyer_page (flyer_id, page, image_url, image_sha256, model, reading) "
            "values (:flyer, 4, :url, 'test', 'test', '{}')"
        ),
        {"flyer": flyer_id, "url": url},
    )
    client.app.dependency_overrides[get_today] = lambda: date(2026, 12, 12)
    assert client.get(path).json()["flyer_url"] is None
    session.execute(
        text(
            "insert into flyer_product "
            "(chain_product_id, flyer_id, page, position, valid, store_ids) "
            "values (:product, :flyer, 4, 0, '[2026-12-11,2026-12-13)', '{}')"
        ),
        {"product": product, "flyer": flyer_id},
    )
    detail = client.get(path).json()
    assert (detail["flyer_url"], detail["flyer_page"]) == (url, 4)
    # The availability flag from yesterday has not been updated by the morning worker.
    client.app.dependency_overrides[get_today] = lambda: date(2026, 12, 13)
    assert client.get(path).status_code == 404
    client.app.dependency_overrides[get_today] = lambda: date(2026, 12, 10)
    assert client.get(path).status_code == 404
    client.app.dependency_overrides[get_today] = lambda: date(2026, 12, 12)
    session.execute(
        text(
            "update flyer set chain_id = (select id from chain where code = 'lidl') where id = :id"
        ),
        {"id": flyer_id},
    )
    assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    ("chain", "url", "page"),
    [
        ("lidl", "https://www.lidl.es/l/folletos/alimentacion-21-12", None),
        ("lidl", "https://www.lidl.es/l/folletos/semana/view/flyer/page/14", 14),
        ("eleclerc", "https://folletos.e-leclerc.es/eleclerc-spain/leon/2026/navidad/", None),
        ("eleclerc", "https://folletos.e-leclerc.es/eleclerc-spain/leon/?page=29", 29),
    ],
)
def test_public_flyer_is_bound_to_the_observed_offer_not_the_retained_sku(
    client, session, chain, url, page
):
    product, chain_id, zone = _flyer_product(session, chain)
    path = f"/api/products/{product}"
    run = _scalar(
        session,
        "insert into ingest_run (chain_id, zone_id) values (:chain, :zone) returning id",
        chain=chain_id,
        zone=zone,
    )
    session.execute(
        text("update chain_product set url = :url where id = :id"), {"url": url, "id": product}
    )
    session.execute(
        text("update price_current set last_seen_run = :run where chain_product_id = :id"),
        {"run": run, "id": product},
    )
    promo = _scalar(
        session,
        "insert into promotion (chain_id, kind, promo_price, valid, source, source_ref, run_id) "
        "values (:chain, 'promo_price', 1.50, '[2026-12-11,2026-12-13)', 'flyer', "
        "'test-flyer', :run) returning id",
        chain=chain_id,
        run=run,
    )
    session.execute(
        text("insert into promotion_zone (promotion_id, zone_id) values (:promo, :zone)"),
        {"promo": promo, "zone": zone},
    )
    client.app.dependency_overrides[get_today] = lambda: date(2026, 12, 11)
    assert client.get(path).json()["flyer_url"] is None
    session.execute(
        text(
            "insert into promotion_target (promotion_id, chain_product_id) "
            "values (:promo, :product)"
        ),
        {"promo": promo, "product": product},
    )
    detail = client.get(path).json()
    assert (detail["flyer_url"], detail["flyer_page"]) == (url, page)
    for suffix in ("?next=1", "/../admin", "#extra"):
        session.execute(
            text("update chain_product set url = :url where id = :id"),
            {"url": url + suffix, "id": product},
        )
        assert client.get(path).json()["flyer_url"] is None
    session.execute(
        text("update chain_product set url = :url where id = :id"), {"url": url, "id": product}
    )
    client.app.dependency_overrides[get_today] = lambda: date(2026, 12, 13)
    assert client.get(path).json()["flyer_url"] is None
    client.app.dependency_overrides[get_today] = lambda: date(2026, 12, 11)
    session.execute(
        text("update chain_product set image_url = :url where id = :id"),
        {"url": IMAGE_ONE, "id": product},
    )
    assert client.get(path).json()["flyer_url"] is None


def test_unknown_or_unavailable_products_are_404(client, catalog):
    for product_id in (999_999, catalog.products["platano-hidden"]):
        response = client.get(f"/api/products/{product_id}")
        assert response.status_code == 404
        assert isinstance(response.json()["detail"], str)


def test_invalid_parameters_are_422_with_a_spanish_detail(client, catalog):
    cases = [
        {"size": 0},
        {"size": 61},
        {"page": 0},
        {"sort": "cheapest"},
        {"section": "no-existe"},
        {"category": "no-existe"},
    ]
    for params in cases:
        response = client.get("/api/products", params=params)
        assert response.status_code == 422, params
        assert isinstance(response.json()["detail"], str), params
