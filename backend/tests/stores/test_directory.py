"""A chain's own store list matched against the map: by street, distance or streets around.

Every store, street and page here is made up for the test. The database test is skipped unless
TEST_DATABASE_URL points at a disposable database (CI sets it).
"""

import json
import os
import re
from collections.abc import Iterator
from dataclasses import replace

import httpx
import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text

from smart_basket.db.migrate import alembic_config
from smart_basket.stores.directory import (
    KnownStore,
    ListedStore,
    geocoded,
    house_number,
    listed_format,
    parse_store,
    reconcile,
    same_street,
    store_links,
    street_named,
    sync_directory,
)
from smart_basket.stores.osm import BoundingBox, OverpassClient
from smart_basket.stores.places import street_key

URL = os.environ.get("TEST_DATABASE_URL")
BBOX = BoundingBox.parse("42.56,-5.62,42.63,-5.52")


def listed(ref: str, street: str, lat: float, lon: float, name: str = "Cadena") -> ListedStore:
    return ListedStore("dia", ref, name, street, "24001", "León", lat, lon)


def page(name: str, street: str, lat: float, lon: float) -> str:
    data = {
        "@context": "https://schema.org",
        "@graph": [
            {"@type": "WebSite", "name": "x"},
            {
                "@type": "GroceryStore",
                "name": name,
                "address": {
                    "@type": "PostalAddress",
                    "streetAddress": street,
                    "postalCode": "24001",
                    "addressLocality": "León",
                },
                "geo": {"@type": "GeoCoordinates", "latitude": lat, "longitude": lon},
            },
        ],
    }
    return f'<html><script type="application/ld+json">{json.dumps(data)}</script></html>'


def test_a_province_page_links_its_stores_only() -> None:
    html = (
        '<a href="/d/leon/leon/dia-leon-1">a</a><a href="/d/leon/san-andres/dia-2">b</a>'
        '<a href="/d/zamora/zamora/dia-3">c</a><a href="/folletos/dia">d</a>'
    )

    assert store_links(html, "leon") == ["/d/leon/leon/dia-leon-1", "/d/leon/san-andres/dia-2"]


def test_a_store_page_gives_name_street_and_point() -> None:
    found = parse_store(page("Tienda Uno", "Cl Mayor, 3", 42.6, -5.57), "dia", "/d/leon/leon/x")

    assert found == ListedStore(
        "dia", "/d/leon/leon/x", "Tienda Uno", "Cl Mayor, 3", "24001", "León", 42.6, -5.57
    )
    assert found.address == "Cl Mayor, 3, 24001 León"
    assert parse_store("<html></html>", "dia", "/x") is None


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("Av Padre Isla, 10", "Avenida del Padre Isla 10, 24002 León", True),
        ("Cl Mayor Esq C/ Ancha, 16", "Calle Mayor 16, 24005 León", True),
        ("Calle Mayor, 16", "Calle Mayor 18", False),
        ("Avda. Peregrinos (C.C. Plaza)", "Avenida de los Peregrinos", True),
        ("Calle Mayor, 16", None, False),
        ("Calle Mayor, 24001 León", "Calle Menor, 24001 León", False),
    ],
)
def test_streets_are_the_same_whatever_their_type_and_spelling(
    one: str, other: str | None, same: bool
) -> None:
    assert same_street(one, other) is same


def test_a_house_number_is_not_a_postcode() -> None:
    assert house_number("c/ Colada, 7-9-11") == "7"
    assert house_number("Avda. Padre Isla, 24002 León") is None


def test_a_street_is_found_among_the_names_around_a_point() -> None:
    assert street_named(
        street_key("c/ San Ignacio de Loyola nº 40"), ["Calle San Ignacio de Loyola"]
    )
    assert not street_named(street_key("Calle Ancha, 7"), ["Calle Mayor", "Calle Ancharia"])


def test_listed_stores_meet_ours_by_street_then_distance_then_the_streets_around() -> None:
    items = [
        # Geocoded 1.3 km away from its number: the street decides.
        listed("/a", "Av Padre Isla, 10", 42.6089, -5.5813),
        # No street of ours to compare: 30 m away is the same store.
        listed("/b", "Calle Lejana, 2", 42.6001, -5.5600),
        # Ours has no address and stands on its street.
        listed("/c", "Calle Ancha, 7", 42.5900, -5.5800),
        # Nothing of ours: a store the map lacks.
        listed("/d", "Calle Nueva, 1", 42.6100, -5.5900),
    ]
    ours = [
        KnownStore(1, "dia", None, "Avenida del Padre Isla 10, 24002 León", 42.5991, -5.5725),
        KnownStore(2, "dia", None, None, 42.6003, -5.5601),
        KnownStore(3, "dia", None, None, 42.5985, -5.5682),
        KnownStore(4, "dia", None, "Calle Cerrada 9", 42.6200, -5.5400),
    ]
    asked: list[list[int]] = []

    def around(stores):
        asked.append([s.id for s in stores])
        return {3: ["Calle Ancha", "Calle Varillas"]}

    result = reconcile(items, ours, around)

    assert result.matched == {"/a": 1, "/b": 2, "/c": 3}
    assert [s.ref for s in result.new] == ["/d"]
    assert result.unlisted == [4]
    assert asked == [[3]]


def test_a_store_already_matched_keeps_its_reference() -> None:
    items = [listed("/a", "Calle Mudada, 1", 42.7, -5.7)]
    ours = [KnownStore(1, "dia", "/a", "Calle Antigua 3", 42.6, -5.57)]

    assert reconcile(items, ours, lambda stores: {}).matched == {"/a": 1}


def test_a_listed_name_says_the_format() -> None:
    assert listed_format("Carrefour Express Calle Ancha") == "Express"
    assert listed_format("Alcampo Supermercado") == "supermarket"


def test_the_geocoder_answer_counts_only_on_the_store_street_in_its_town() -> None:
    store = listed("/g", "Cl Gran Capitan Esq C/ Azorin, 14 18", 42.6077, -5.5951)
    store = replace(store, locality="San Andrés del Rabanedo", postal_code="24010")

    def result(road: str, municipality: str, lat: str) -> dict:
        return {
            "lat": lat,
            "lon": "-5.5926",
            "address": {"road": road, "suburb": "Trobajo del Camino", "town": municipality},
        }

    # A namesake street in León does not place it; the one in its town does.
    assert geocoded(store, [result("Calle Gran Capitán", "León", "42.60")]) is None
    assert geocoded(store, [result("Calle de Azorín", "San Andrés del Rabanedo", "42.59")]) is None
    found = [
        result("Calle Gran Capitán", "León", "42.60"),
        result("Calle Gran Capitán", "San Andrés del Rabanedo", "42.5992"),
    ]
    assert geocoded(store, found) == (42.5992, -5.5926)


# -- against the database --------------------------------------------------------------------


class FakeDirectory:
    def __init__(self, stores: list[ListedStore]) -> None:
        self.listed = stores

    def stores(self, chain: str, province: str) -> list[ListedStore]:
        return [s for s in self.listed if s.chain == chain]


def overpass(streets: dict[tuple[float, float], list[str]]) -> OverpassClient:
    """A fake Overpass: the streets around each point the query asks about."""

    def handler(request: httpx.Request) -> httpx.Response:
        query = httpx.QueryParams(request.content.decode()).get("data", "")
        elements = []
        for radius, lat, lon, key in re.findall(
            r"way\(around:(\d+),([-0-9.]+),([-0-9.]+)\).*?key=\"(\d+)\"", query
        ):
            del radius
            for name in streets.get((round(float(lat), 4), round(float(lon), 4)), []):
                elements.append({"type": "street", "tags": {"key": key, "name": name}})
        return httpx.Response(200, json={"elements": elements})

    return OverpassClient(
        httpx.Client(transport=httpx.MockTransport(handler)),
        url="https://overpass.test/api",
        sleep=lambda _: None,
    )


@pytest.fixture
def engine() -> Iterator[Engine]:
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    with eng.begin() as conn:
        conn.execute(text("truncate table chain restart identity cascade"))
        chain = conn.execute(
            text("insert into chain (code, name) values ('dia', 'Dia') returning id")
        ).scalar_one()
        conn.execute(
            text("insert into zone (chain_id, kind, code) values (:c, 'postal_code', '24001')"),
            {"c": chain},
        )
        conn.execute(
            text(
                "insert into store (chain_id, zone_id, osm_id, name, format, geom) "
                "select :c, z.id, 'node/1', 'Dia', 'supermarket', "
                "st_setsrid(st_makepoint(-5.5682, 42.5985), 4326)::geography "
                "from zone z where z.chain_id = :c"
            ),
            {"c": chain},
        )
    yield eng
    eng.dispose()


@pytest.mark.db
def test_the_sync_fills_addresses_adds_placed_stores_and_drops_closed_ones(engine) -> None:
    found = [
        listed("/ancha", "Calle Ancha, 7", 42.5900, -5.5800, "Dia Ancha"),
        listed("/nueva", "Calle Nueva, 1", 42.6100, -5.5900, "Dia Nueva"),
        listed("/perdida", "Calle Perdida, 5", 42.6150, -5.6000, "Dia Perdida"),
    ]
    streets = {
        (42.5985, -5.5682): ["Calle Ancha"],
        (42.61, -5.59): ["Calle Nueva"],
        (42.615, -5.6): ["Calle Otra"],
    }

    summary = sync_directory(
        FakeDirectory(found), overpass(streets), BBOX, "leon", chains=["dia"], database_url=URL
    )

    assert (summary.matched, summary.addresses, summary.errors) == (1, 1, [])
    assert summary.added == ["dia: Dia Nueva, Calle Nueva, 1, 24001 León"]
    assert len(summary.unplaced) == 1
    with engine.connect() as conn:
        stores = conn.execute(
            text("select osm_id, directory_ref, address, is_active from store order by id")
        ).all()
    assert [tuple(s) for s in stores] == [
        ("node/1", "/ancha", "Calle Ancha, 7, 24001 León", True),
        (None, "/nueva", "Calle Nueva, 1, 24001 León", True),
    ]

    # The lost store is placed where the geocoder finds its street.
    class Geocoder:
        def locate(self, store):
            return (42.6160, -5.6010) if store.ref == "/perdida" else None

    summary = sync_directory(
        FakeDirectory(found),
        overpass(streets),
        BBOX,
        "leon",
        chains=["dia"],
        database_url=URL,
        geocoder=Geocoder(),
    )

    assert summary.added == ["dia: Dia Perdida, Calle Perdida, 5, 24001 León"]
    with engine.connect() as conn:
        point = conn.execute(
            text(
                "select st_y(geom::geometry), st_x(geom::geometry) from store "
                "where directory_ref = '/perdida'"
            )
        ).one()
    assert tuple(round(v, 4) for v in point) == (42.616, -5.601)

    # The new stores leave the list: they closed.
    summary = sync_directory(
        FakeDirectory(found[:1]), overpass(streets), BBOX, "leon", chains=["dia"], database_url=URL
    )

    assert summary.removed == 2
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("select is_active from store where directory_ref = '/nueva'")
            ).scalar_one()
            is False
        )
