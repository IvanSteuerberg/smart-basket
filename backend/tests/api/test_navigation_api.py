"""Navigation endpoints over a small family with hand-written facets (iteration 23, 0035).

The taxonomy, chains and brands come from the packaged seed. A level-2 family with two leaves,
its canonicals, their facets and the sections file exist only for these tests: the packaged
`sections_es.json` is never touched, the cache is injected with a temporary one.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.navigation import service
from tests.api.test_photos import CAMERA, WHITE
from tests.api.test_products import _canonical, _product, _scalar

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

FAMILY = "e2_lacteos"
EMPTY_FAMILY = "e2_vacio"
SECTION = "despensa"
IMAGE_FIRST = "https://cdn.example/e2-yogur-1.jpg"
IMAGE_SECOND = "https://cdn.example/e2-yogur-2.jpg"
IMAGE_GRIEGO = "https://cdn.example/e2-griego.jpg"
IMAGE_UNSIZED = "https://cdn.example/e2-sin-tamano.jpg"
IMAGE_AGUA = "https://cdn.example/e2-agua.jpg"
IMAGE_COLA = "https://cdn.example/e2-cola.jpg"

#: The navigation of the family under test: three sections with rows and one empty one.
SECTIONS = {
    "version": 1,
    "families": [
        {
            "family": FAMILY,
            "sections": [
                {
                    "key": "naturales",
                    "name": "Naturales",
                    "rule": {"values": {"tipo": ["natural"]}},
                },
                {
                    "key": "griegos",
                    "name": "Griegos",
                    "rule": {"values": {"tipo": ["griego"]}},
                },
                {
                    "key": "sin_lactosa",
                    "name": "Sin lactosa",
                    "rule": {"values": {"sin_lactosa": ["si"]}},
                },
                {
                    "key": "vacia",
                    "name": "Vacía",
                    "rule": {"values": {"tipo": ["nada"]}},
                },
            ],
            "facets": [
                {"characteristic": "tipo", "label": "Tipo", "kind": "pick"},
                {"characteristic": "grasa", "label": "Grasa", "kind": "pick"},
                {
                    "characteristic": "sin_lactosa",
                    "label": "Sin lactosa",
                    "kind": "flag",
                    "value": "si",
                },
            ],
        }
    ],
}


@dataclass(frozen=True)
class NavCatalog:
    family_id: int
    canonicals: dict[str, int]


def _category(session: Session, key: str, name: str, parent_id: int, level: int) -> int:
    return _scalar(
        session,
        "insert into category (key, name, parent_id, level)"
        " values (:key, :name, :parent, :level) returning id",
        key=key,
        name=name,
        parent=parent_id,
        level=level,
    )


def _closure(session: Session, ancestor_id: int, descendant_id: int, depth: int) -> None:
    session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth)"
            " values (:ancestor, :descendant, :depth)"
            " on conflict do nothing"
        ),
        {"ancestor": ancestor_id, "descendant": descendant_id, "depth": depth},
    )


def _facets(session: Session, canonical_id: int, facets: dict[str, list[str]]) -> None:
    session.execute(
        text("update canonical_product set facets = cast(:facets as jsonb) where id = :id"),
        {"facets": json.dumps(facets), "id": canonical_id},
    )


def _characteristic(
    session: Session, family_id: int, key: str, name: str, values: dict[str, str]
) -> None:
    characteristic_id = _scalar(
        session,
        "insert into characteristic (family_category_id, key, name, role, schema_version)"
        " values (:family, :key, :name, 'filter', 1) returning id",
        family=family_id,
        key=key,
        name=name,
    )
    for value_key, value_name in values.items():
        session.execute(
            text(
                "insert into characteristic_value (characteristic_id, key, name)"
                " values (:characteristic, :key, :name)"
            ),
            {"characteristic": characteristic_id, "key": value_key, "name": value_name},
        )


def _mercadona(session: Session) -> tuple[int, int]:
    """The Mercadona chain and the zone the store of the fixture makes current."""
    chain_id = _scalar(session, "select id from chain where code = 'mercadona'")
    zone_id = _scalar(
        session,
        "select z.id from zone z join chain c on c.id = z.chain_id"
        " where c.code = 'mercadona' and z.kind = 'warehouse' order by z.id limit 1",
    )
    return chain_id, zone_id


def _chain_category_of(session: Session, chain_id: int, category_key: str) -> int:
    """The chain category of a leaf, coded after it."""
    return _scalar(
        session,
        "insert into chain_category (chain_id, code, name, category_id)"
        " select :chain, :code, :code, id from category where key = :key returning id",
        chain=chain_id,
        code=f"T-{category_key}",
        key=category_key,
    )


@pytest.fixture
def nav_catalog(session: Session) -> NavCatalog:
    """A family of two leaves with three listable canonicals and three hidden ones.

    A canonical merged away, one without a priced product and one whose only product has no
    size are not listable, so they count nowhere; a sibling family lists nothing at all.
    """
    section_id = _scalar(
        session, "select id from category where key = :key and level = 1", key=SECTION
    )
    family_id = _category(session, FAMILY, "E2 Lácteos", section_id, 2)
    _closure(session, section_id, family_id, 1)
    _closure(session, family_id, family_id, 0)
    empty_family_id = _category(session, EMPTY_FAMILY, "E2 Vacío", section_id, 2)
    _closure(session, section_id, empty_family_id, 1)
    _closure(session, empty_family_id, empty_family_id, 0)
    empty_leaf_id = _category(session, "e2_vacio_hoja", "E2 Vacío Hoja", empty_family_id, 3)
    _closure(session, empty_family_id, empty_leaf_id, 1)
    _closure(session, section_id, empty_leaf_id, 2)
    _closure(session, empty_leaf_id, empty_leaf_id, 0)
    leaves = {}
    for key, name in (("e2_hoja_a", "E2 Hoja A"), ("e2_hoja_b", "E2 Hoja B")):
        leaves[key] = _category(session, key, name, family_id, 3)
        _closure(session, family_id, leaves[key], 1)
        _closure(session, section_id, leaves[key], 2)
        _closure(session, leaves[key], leaves[key], 0)

    _characteristic(session, family_id, "tipo", "Tipo", {"natural": "Natural", "griego": "Griego"})
    _characteristic(
        session, family_id, "grasa", "Grasa", {"entera": "Entera", "desnatado": "Desnatado"}
    )
    _characteristic(session, family_id, "sin_lactosa", "Sin lactosa", {"si": "Sí"})

    chain_id, zone_id = _mercadona(session)
    # The listing reads the products of the chain's chosen zone, which a store decides.
    session.execute(
        text(
            "insert into store (chain_id, zone_id, name, geom)"
            " values (:chain, :zone, 'Mercadona León E2',"
            "  st_setsrid(st_makepoint(-5.57, 42.6), 4326)::geography)"
        ),
        {"chain": chain_id, "zone": zone_id},
    )

    # One chain category per leaf is enough: every product of the fixture uses these two.
    chain_categories = {
        "e2_hoja_a": _chain_category_of(session, chain_id, "e2_hoja_a"),
        "e2_hoja_b": _chain_category_of(session, chain_id, "e2_hoja_b"),
    }

    canonicals = {
        "natural_entero": _canonical(session, "e2_hoja_a", "Yogur natural entero"),
        "natural_desnatado": _canonical(session, "e2_hoja_a", "Yogur natural desnatado"),
        "griego": _canonical(session, "e2_hoja_b", "Yogur griego"),
        "merged": _canonical(session, "e2_hoja_b", "Yogur antiguo"),
        "sin_precio": _canonical(session, "e2_hoja_a", "Yogur sin precio"),
        "sin_tamano": _canonical(session, "e2_hoja_b", "Yogur griego suelto"),
    }
    _facets(
        session,
        canonicals["natural_entero"],
        {"tipo": ["natural"], "grasa": ["entera"]},
    )
    _facets(
        session,
        canonicals["natural_desnatado"],
        {"tipo": ["natural"], "grasa": ["desnatado"], "sin_lactosa": ["si"]},
    )
    _facets(session, canonicals["griego"], {"tipo": ["griego"], "grasa": ["entera"]})
    _facets(session, canonicals["merged"], {"tipo": ["natural"]})
    _facets(session, canonicals["sin_precio"], {"tipo": ["natural"]})
    _facets(session, canonicals["sin_tamano"], {"tipo": ["griego"], "grasa": ["entera"]})
    # A canonical merged away and one without a priced product are not listed.
    session.execute(
        text("update canonical_product set merged_into = :target where id = :id"),
        {"target": canonicals["natural_entero"], "id": canonicals["merged"]},
    )

    def add(
        key: str,
        leaf: str,
        sku: str,
        name: str,
        price: str | None,
        *,
        image_url: str | None = None,
        quantity: str | None = "1",
    ) -> None:
        _product(
            session,
            chain_id=chain_id,
            chain_category_id=chain_categories[leaf],
            zone_id=zone_id,
            sku=sku,
            name=name,
            price=price,
            quantity=quantity,
            unit="kg",
            image_url=image_url,
            canonical_id=canonicals[key],
        )

    add(
        "natural_entero",
        "e2_hoja_a",
        "e2-natural-1",
        "Yogur natural entero Hacendado",
        "1.00",
        image_url=IMAGE_FIRST,
    )
    add(
        "natural_entero",
        "e2_hoja_a",
        "e2-natural-2",
        "Yogur natural entero Hacendado pack",
        "2.00",
        image_url=IMAGE_SECOND,
        quantity="2",
    )
    add(
        "natural_desnatado",
        "e2_hoja_a",
        "e2-desnatado",
        "Yogur natural desnatado Pascual",
        "1.50",
    )
    add(
        "griego",
        "e2_hoja_b",
        "e2-griego",
        "Yogur griego Hacendado",
        "2.50",
        image_url=IMAGE_GRIEGO,
    )
    add("merged", "e2_hoja_b", "e2-antiguo", "Yogur antiguo Hacendado", "1.20")
    add("sin_precio", "e2_hoja_a", "e2-sin-precio", "Yogur sin precio Hacendado", None)
    # Active and priced, but without a size: the listing cannot show it.
    add(
        "sin_tamano",
        "e2_hoja_b",
        "e2-sin-tamano",
        "Yogur griego suelto Hacendado",
        "3.00",
        image_url=IMAGE_UNSIZED,
        quantity=None,
    )
    session.flush()
    return NavCatalog(family_id=family_id, canonicals=canonicals)


@pytest.fixture
def nav_linked_families(session: Session, nav_catalog: NavCatalog) -> dict[str, int]:
    """Two more families of the section, with a link of decision 0030 between them.

    The canonical of the cola lives in `e2_otros` and is linked to the leaf of `e2_bebidas`:
    a family lists what its article types hold and nothing else (decision 0036).
    """
    chain_id, zone_id = _mercadona(session)
    section_id = _scalar(session, "select id from category where key = :key", key=SECTION)
    leaf_by_family = {}
    for family_key, name in (("e2_bebidas", "E2 Bebidas"), ("e2_otros", "E2 Otros")):
        family_id = _category(session, family_key, name, section_id, 2)
        _closure(session, section_id, family_id, 1)
        _closure(session, family_id, family_id, 0)
        leaf_key = f"{family_key}_hoja"
        leaf_by_family[family_key] = _category(session, leaf_key, f"{name} Hoja", family_id, 3)
        _closure(session, family_id, leaf_by_family[family_key], 1)
        _closure(session, section_id, leaf_by_family[family_key], 2)
        _closure(session, leaf_by_family[family_key], leaf_by_family[family_key], 0)

    canonicals = {
        "agua": _canonical(session, "e2_bebidas_hoja", "Agua mineral"),
        "cola": _canonical(session, "e2_otros_hoja", "Refresco de cola"),
    }
    session.execute(
        text(
            "insert into canonical_category_link (canonical_id, category_id, accepted, source)"
            " values (:canonical, :category, true, 'author')"
        ),
        {"canonical": canonicals["cola"], "category": leaf_by_family["e2_bebidas"]},
    )

    def add(key: str, leaf: str, sku: str, price: str, image_url: str) -> None:
        _product(
            session,
            chain_id=chain_id,
            chain_category_id=_chain_category_of(session, chain_id, leaf),
            zone_id=zone_id,
            sku=sku,
            name=f"{sku} Mercadona",
            price=price,
            quantity="1.5",
            unit="l",
            image_url=image_url,
            canonical_id=canonicals[key],
        )

    add("agua", "e2_bebidas_hoja", "e2-agua", "0.60", IMAGE_AGUA)
    add("cola", "e2_otros_hoja", "e2-cola", "1.20", IMAGE_COLA)
    session.flush()
    return canonicals


@pytest.fixture
def nav_sections(monkeypatch, tmp_path) -> None:
    """Point the process-wide navigation cache at a temporary sections file."""
    path = tmp_path / "sections.json"
    path.write_text(json.dumps(SECTIONS, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(service, "default_catalog", service.NavCatalogCache(path))


def _items(response) -> dict[str, dict]:
    return {item["name"]: item for item in response.json()["items"]}


def test_families_of_a_section_with_count_and_photo(client, nav_catalog, nav_sections):
    response = client.get("/api/families", params={"section": SECTION})

    assert response.status_code == 200, response.text
    assert response.json() == [
        {
            "key": FAMILY,
            "name": "E2 Lácteos",
            "count": 3,
            "image_url": IMAGE_FIRST,
        }
    ]


@pytest.mark.parametrize("both", [False, True])
def test_navigation_skips_placeholders_before_ranking_photos(
    client, session, nav_catalog, nav_sections, both
):
    session.execute(
        text("update chain_product set image_url = :url where chain_sku = :sku"),
        [
            {"sku": "e2-natural-1", "url": CAMERA + "?new"},
            {"sku": "e2-natural-2", "url": WHITE if both else IMAGE_SECOND},
        ],
    )
    expected = IMAGE_GRIEGO if both else IMAGE_SECOND
    sections = client.get("/api/sections").json()["sections"]
    assert next(row for row in sections if row["key"] == SECTION)["image_url"] == expected
    mosaic = client.get("/api/families", params={"section": SECTION}).json()
    assert mosaic[0]["image_url"] == expected
    family = client.get(f"/api/families/{FAMILY}").json()
    assert family["image_url"] == expected
    assert family["count"] == mosaic[0]["count"] == 3

    canonical_id = nav_catalog.canonicals["natural_entero"]
    detail = client.get(f"/api/canonicals/{canonical_id}").json()
    assert detail["image_url"] == (None if both else IMAGE_SECOND)
    assert [row["image_url"] for row in detail["products"]] == [
        None,
        None if both else IMAGE_SECOND,
    ]


def test_families_of_an_unknown_section_is_404(client, nav_sections):
    response = client.get("/api/families", params={"section": "no_existe"})

    assert response.status_code == 404


def test_the_mosaic_of_a_section_agrees_with_the_family_page_and_the_listing(
    client, nav_catalog, nav_sections
):
    mosaic = client.get("/api/families", params={"section": SECTION})
    family = client.get(f"/api/families/{FAMILY}")
    listing = client.get("/api/canonicals", params={"family": FAMILY, "size": 1})

    assert mosaic.status_code == 200, mosaic.text
    # The sibling family lists no canonical, so it has no card and never shows a zero.
    assert [(card["key"], card["count"], card["image_url"]) for card in mosaic.json()] == [
        (FAMILY, family.json()["count"], family.json()["image_url"])
    ]
    assert mosaic.json()[0]["count"] == listing.json()["total"] == 3


def test_every_card_of_the_mosaic_counts_what_its_family_page_counts(
    client, nav_catalog, nav_linked_families, nav_sections
):
    mosaic = client.get("/api/families", params={"section": SECTION})

    assert mosaic.status_code == 200, mosaic.text
    # Most canonicals first and the empty family nowhere; a tie goes by name.
    assert [(card["key"], card["count"]) for card in mosaic.json()] == [
        (FAMILY, 3),
        ("e2_bebidas", 1),
        ("e2_otros", 1),
    ]
    for card in mosaic.json():
        page = client.get(f"/api/families/{card['key']}").json()
        listed = client.get("/api/canonicals", params={"family": card["key"], "size": 1}).json()
        assert card["count"] == page["count"] == listed["total"]
        assert card["image_url"] == page["image_url"]


def test_a_family_lists_only_what_its_own_types_hold(
    client, nav_catalog, nav_linked_families, nav_sections
):
    listed = client.get("/api/canonicals", params={"family": "e2_bebidas", "size": 5})
    others = client.get("/api/canonicals", params={"family": "e2_otros", "size": 5})

    assert listed.status_code == others.status_code == 200
    assert [item["name"] for item in listed.json()["items"]] == ["Agua mineral"]
    assert [item["name"] for item in others.json()["items"]] == ["Refresco de cola"]


def test_a_priced_product_without_a_size_counts_nowhere(client, nav_catalog, nav_sections):
    """Only the products the listing shows are counted: one without a size counts nowhere."""
    data = client.get(f"/api/families/{FAMILY}").json()

    assert data["count"] == 3
    sections = {section["key"]: section["count"] for section in data["sections"]}
    assert sections == {"naturales": 2, "griegos": 1, "sin_lactosa": 1}

    facets = {facet["key"]: facet for facet in data["facets"]}
    assert [(value["key"], value["count"]) for value in facets["tipo"]["values"]] == [
        ("natural", 2),
        ("griego", 1),
    ]
    assert [(value["key"], value["count"]) for value in facets["grasa"]["values"]] == [
        ("entera", 2),
        ("desnatado", 1),
    ]

    listed = client.get("/api/canonicals", params={"family": FAMILY, "size": 1}).json()
    assert [(brand["name"], brand["count"]) for brand in listed["brands"]] == [
        ("Hacendado", 2),
        ("Pascual", 1),
    ]


def test_family_counts_equal_the_listing_total_with_and_without_nav(
    client, nav_catalog, nav_sections
):
    family = client.get(f"/api/families/{FAMILY}").json()
    sections = {section["key"]: section["count"] for section in family["sections"]}

    whole = client.get("/api/canonicals", params={"family": FAMILY, "size": 1})
    natural = client.get(
        "/api/canonicals", params={"family": FAMILY, "nav": "naturales", "size": 1}
    )
    greek = client.get("/api/canonicals", params={"family": FAMILY, "nav": "griegos", "size": 1})

    assert whole.status_code == natural.status_code == greek.status_code == 200
    assert family["count"] == whole.json()["total"] == 3
    assert sections["naturales"] == natural.json()["total"] == 2
    assert sections["griegos"] == greek.json()["total"] == 1


def test_family_navigation_with_sections_and_unfiltered_facets(client, nav_catalog, nav_sections):
    response = client.get(f"/api/families/{FAMILY}")

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["key"] == FAMILY
    assert data["name"] == "E2 Lácteos"
    assert data["section_key"] == SECTION
    assert data["section_name"] == "Despensa"
    assert data["count"] == 3
    assert data["image_url"] == IMAGE_FIRST

    sections = {section["key"]: section for section in data["sections"]}
    assert list(sections) == ["naturales", "griegos", "sin_lactosa"]
    assert sections["naturales"]["count"] == 2
    assert sections["griegos"]["count"] == 1
    assert sections["sin_lactosa"]["count"] == 1
    assert sections["griegos"]["image_url"] == IMAGE_GRIEGO

    facets = {facet["key"]: facet for facet in data["facets"]}
    assert [(value["key"], value["count"]) for value in facets["tipo"]["values"]] == [
        ("natural", 2),
        ("griego", 1),
    ]
    assert facets["tipo"]["values"][0]["label"] == "Natural"
    assert [(value["key"], value["count"]) for value in facets["grasa"]["values"]] == [
        ("entera", 2),
        ("desnatado", 1),
    ]
    assert facets["sin_lactosa"]["kind"] == "flag"
    assert [(value["key"], value["count"]) for value in facets["sin_lactosa"]["values"]] == [
        ("si", 1)
    ]


def test_what_no_section_expects_falls_in_the_one_that_takes_the_rest(
    client, session, nav_catalog, tmp_path, monkeypatch
):
    by_type = {
        "version": 1,
        "families": [
            {
                "family": FAMILY,
                "sections": [
                    {"key": "hoja_a", "name": "Hoja A", "rule": {"leaves": ["e2_hoja_a"]}},
                    {"key": "raros", "name": "Raros", "rule": {"name": "no existe"}},
                ],
                "rest": {"raros": ["e2_hoja_b"]},
            }
        ],
    }
    path = tmp_path / "sections.json"
    path.write_text(json.dumps(by_type), encoding="utf-8")
    monkeypatch.setattr(service, "default_catalog", service.NavCatalogCache(path))

    data = client.get(f"/api/families/{FAMILY}").json()
    counts = {section["key"]: section["count"] for section in data["sections"]}
    assert counts == {"hoja_a": 2, "raros": 1}
    assert sum(counts.values()) == data["count"]


def test_a_family_without_navigation_answers_with_empty_sections_and_facets(
    client, nav_catalog, nav_sections
):
    response = client.get("/api/families/yogures")

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["count"] == 0
    assert data["sections"] == []
    assert data["facets"] == []


def test_family_navigation_of_an_unknown_family_is_404(client, nav_sections):
    response = client.get("/api/families/no_existe")

    assert response.status_code == 404


def test_canonicals_of_a_section_with_values(client, nav_catalog, nav_sections):
    response = client.get(
        "/api/canonicals",
        params={"family": FAMILY, "nav": "naturales", "v": ["grasa:desnatado"]},
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 1
    assert [item["name"] for item in data["items"]] == ["Yogur natural desnatado"]
    assert [(brand["name"], brand["count"]) for brand in data["brands"]] == [("Pascual", 1)]

    facets = {facet["key"]: facet for facet in data["facets"]}
    assert [(value["key"], value["count"]) for value in facets["tipo"]["values"]] == [
        ("natural", 1)
    ]
    assert [(value["key"], value["count"]) for value in facets["grasa"]["values"]] == [
        ("desnatado", 1),
        ("entera", 1),
    ]
    assert [(value["key"], value["count"]) for value in facets["sin_lactosa"]["values"]] == [
        ("si", 1)
    ]


def test_canonicals_or_within_a_characteristic(client, nav_catalog, nav_sections):
    response = client.get(
        "/api/canonicals",
        params={"family": FAMILY, "v": ["tipo:natural", "tipo:griego"]},
    )

    assert response.status_code == 200, response.text
    assert response.json()["total"] == 3


def test_view_values_are_stripped_around_the_colon(client, nav_catalog, nav_sections):
    plain = client.get("/api/canonicals", params={"family": FAMILY, "v": ["tipo:natural"]})
    spaced = client.get("/api/canonicals", params={"family": FAMILY, "v": [" tipo : natural "]})

    assert spaced.status_code == 200, spaced.text
    assert spaced.json()["items"] == plain.json()["items"]
    assert spaced.json()["total"] == 2


def test_canonicals_combine_navigation_with_search_and_brand(client, nav_catalog, nav_sections):
    searched = client.get("/api/canonicals", params={"family": FAMILY, "q": "desnatado"})
    assert searched.status_code == 200, searched.text
    assert [item["name"] for item in searched.json()["items"]] == ["Yogur natural desnatado"]

    branded = client.get("/api/canonicals", params={"family": FAMILY, "brand": "hacendado"})
    assert branded.status_code == 200, branded.text
    assert branded.json()["total"] == 2


def test_the_sections_count_what_they_list_with_the_filters_in_force(
    client, nav_catalog, nav_sections
):
    filters = [
        {},
        {"v": ["grasa:desnatado"]},
        {"v": ["tipo:natural", "grasa:entera"]},
        {"q": "desnatado"},
        {"brand": "hacendado"},
        {"brand": "pascual", "v": ["tipo:natural"]},
        {"max_price": "1.00"},
    ]
    keys = [s["key"] for s in client.get(f"/api/families/{FAMILY}").json()["sections"]]
    assert keys
    for params in filters:
        whole = client.get("/api/canonicals", params={"family": FAMILY, **params}).json()
        assert whole["family_count"] == whole["total"], params
        for key in keys:
            opened = client.get(
                "/api/canonicals", params={"family": FAMILY, "nav": key, **params}
            ).json()
            assert whole["section_counts"].get(key, 0) == opened["total"], (params, key)
            # Opening a section does not change what its siblings would list.
            assert opened["section_counts"] == whole["section_counts"], (params, key)


def test_the_filters_count_only_what_a_product_filter_leaves(client, nav_catalog, nav_sections):
    params = {"family": FAMILY, "q": "desnatado"}
    data = client.get("/api/canonicals", params=params).json()
    for facet in data["facets"]:
        for value in facet["values"]:
            chosen = client.get(
                "/api/canonicals", params={**params, "v": [f"{facet['key']}:{value['key']}"]}
            ).json()
            assert chosen["total"] == value["count"], (facet["key"], value["key"])


def test_a_value_without_canonicals_returns_an_empty_page(client, nav_catalog, nav_sections):
    response = client.get("/api/canonicals", params={"family": FAMILY, "v": ["tipo:nada"]})

    assert response.status_code == 200, response.text
    assert response.json()["total"] == 0


def test_canonicals_total_counts_the_whole_navigation(client, nav_catalog, nav_sections):
    response = client.get("/api/canonicals", params={"family": FAMILY, "size": 1})

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 3
    assert len(data["items"]) == 1


@pytest.mark.parametrize(
    "params",
    [
        {"family": FAMILY, "category": "fruta"},
        {"nav": "naturales"},
        {"v": ["tipo:natural"]},
        {"family": FAMILY, "v": ["sin_separador"]},
        {"family": FAMILY, "nav": "no_existe"},
        {"family": "no_existe"},
    ],
)
def test_invalid_navigation_parameters_are_422(client, nav_sections, params):
    response = client.get("/api/canonicals", params=params)

    assert response.status_code == 422, response.text


def test_without_family_the_listing_keeps_facets_and_brands_null(client, nav_catalog, nav_sections):
    response = client.get("/api/canonicals", params={"category": FAMILY})

    assert response.status_code == 200, response.text
    data = response.json()
    assert "Yogur natural desnatado" in {item["name"] for item in data["items"]}
    assert data["facets"] is None
    assert data["brands"] is None
