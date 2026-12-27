"""The recommendation endpoint against a synthetic catalog (database tests)."""

from __future__ import annotations

import copy
import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.api.recommendations import get_routing_engine
from smart_basket.config import Settings, get_settings
from smart_basket.navigation.sections import load_sections
from smart_basket.optimizer import ENGINE_VERSION, PriorityMode, Unit
from smart_basket.recommender import RecommendationQuery, catalog, recommend
from smart_basket.recommender.candidates import candidate_stores
from smart_basket.recommender.catalog import Item
from smart_basket.routing import GeoPoint, TravelMode

from .conftest import (
    ORIGIN,
    FakeRouting,
    _canonical,
    _category,
    _chain_category,
    _chain_product,
    _closure,
    _store,
)

pytestmark = pytest.mark.db


def item(
    text: str,
    category_key: str | None = None,
    quantity: str = "1",
    unit: str = "ud",
    *,
    product_id: int | None = None,
    accept: str = "equivalent",
    variants: list[str] | None = None,
    **extra,
) -> dict:
    body: dict = {
        "text": text,
        "quantity": quantity,
        "unit": unit,
        "brand": None,
        "private_label_ok": True,
        **extra,
    }
    if category_key is not None:
        body["category_key"] = category_key
    if product_id is not None:
        body["product_id"] = product_id
    if accept != "equivalent":
        body["accept"] = accept
    if variants is not None:
        body["variants"] = variants
    return body


FIVE_ITEMS = [
    item("leche semidesnatada", "leche", "2", "l"),
    item("yogur natural", "yogur", "4", "ud"),
    item("plátano", "platano", "1", "kg"),
    item("queso curado", "queso", "0.5", "kg"),
    item("huevos", "huevos", "12", "ud"),
]


def payload(items: list[dict], **overrides) -> dict:
    body = {
        "items": items,
        "origin": {"lat": 42.5987, "lon": -5.5671},
        "mode": "walk",
        "max_stores": 2,
        "priority_mode": "balanced",
        "return_to_origin": True,
        "degraded": False,
    }
    body.update(overrides)
    return body


def product_row(world, sku: str):
    return (
        world.connection.execute(
            text("select id, canonical_id from chain_product where chain_sku = :sku"), {"sku": sku}
        )
        .mappings()
        .one()
    )


@pytest.mark.parametrize(
    ("label", "count", "packs", "requested"),
    [
        ("2 cajas de huevos", "2", 2, None),
        ("2 cajas de 12 huevos", "2", 2, None),
        ("pack de 12 huevos", "12", 1, "12"),
        ("pack de 12 huevos", "24", 2, "24"),
        ("caja de 12 huevos", "1", 1, None),
        ("dos paquetes de huevos", "2", 2, None),
        ("una bandeja de huevos", "3", 3, None),
        ("pack de huevos", "2", 2, None),
        ("12 huevos", "12", 1, "12"),
        ("dos docenas de huevos", "24", 2, "24"),
        ("2 huevos", "2", 1, "2"),
    ],
)
def test_boxes_and_individual_eggs_are_not_interchangeable(world, label, count, packs, requested):
    body = payload([item(label, "huevos", count, "ud")])
    response = world.client.post("/api/recommendations", json=body)
    assert response.status_code == 200
    line = response.json()["stores"][0]["lines"][0]
    assert line["packs"] == packs
    assert line["quantity_bought"] == str(12 * packs)
    assert line.get("quantity_requested") == requested
    assert Decimal(line["cost"]) == Decimal("2.10") * packs


def test_requested_box_size_without_a_match_is_not_replaced_by_a_different_size(world):
    body = payload([item("2 cajas de 6 huevos", "huevos", "2", "ud")])
    response = world.client.post("/api/recommendations", json=body)
    assert response.status_code == 200
    assert not response.json()["stores"]
    assert response.json()["missing"][0]["line_id"] == 0


def test_two_multipacks_of_milk_cannot_be_filled_with_two_single_cartons(world):
    body = payload([item("2 packs de leche semidesnatada", "leche", "2", "ud")])
    assert not world.client.post("/api/recommendations", json=body).json()["stores"]
    world.connection.execute(text("update chain_product set pack_count = 6 where chain_sku = 'L1'"))
    result = world.client.post("/api/recommendations", json=body).json()
    line = result["stores"][0]["lines"][0]
    assert (line["packs"], line["quantity_bought"], line["base_unit"]) == (2, "12", "l")


def test_a_nested_pack_matches_both_piece_count_and_volume_without_a_secondary_measure(world):
    body = payload([item("2 packs de 6 briks de leche semidesnatada de 1 l", "leche", "12", "l")])
    for count, size in [(1, "6"), (6, "0.5"), (6, "1")]:
        world.connection.execute(
            text("update chain_product set pack_count=:n, base_quantity=:q where chain_sku='L1'"),
            {"n": count, "q": Decimal(size)},
        )
        answer = world.client.post("/api/recommendations", json=body).json()
        if (count, size) != (6, "1"):
            assert not answer["stores"]
            continue
        line = answer["stores"][0]["lines"][0]
        assert (line["packs"], line["quantity_bought"], line["base_unit"]) == (2, "12", "l")


def test_five_item_basket_has_prices_minutes_and_route(world):
    response = world.client.post("/api/recommendations", json=payload(FIVE_ITEMS))
    assert response.status_code == 200
    body = response.json()

    assert body["engine_version"] == ENGINE_VERSION
    assert body["data_as_of"] == "2026-11-13T05:07:00Z"
    assert body["total_cost"] == "11.70"
    assert body["minutes"] == "8.5"
    assert body["missing"] == []
    assert body["degraded"] is False
    assert body["flex_savings"] is None

    assert len(body["stores"]) == 1
    store = body["stores"][0]
    assert store["name"] == "Mercadona"
    assert store["chain"] == "Mercadona"
    assert store["address"] == "Calle Ancha 1, León"
    assert store["position"] == 1
    assert store["lat"] == pytest.approx(42.6)
    assert store["lon"] == pytest.approx(-5.57)
    assert store["subtotal"] == "11.70"

    assert [line["text"] for line in store["lines"]] == [i["text"] for i in FIVE_ITEMS]
    assert [line["line_id"] for line in store["lines"]] == [0, 1, 2, 3, 4]
    assert [line["category_name"] for line in store["lines"]] == [
        "Leche",
        "Yogur",
        "Plátano",
        "Queso",
        "Huevos",
    ]
    lines = [
        (line["product_name"], line["packs"], line["quantity_bought"], line["cost"])
        for line in store["lines"]
    ]
    assert lines == [
        ("Leche semidesnatada Hacendado", 2, "2", "1.90"),
        ("Yogur natural Hacendado", 1, "4", "1.20"),
        ("Plátano de Canarias", 1, "1", "1.50"),
        ("Queso curado Hacendado", 1, "0.5", "5.00"),
        ("Huevos frescos Hacendado", 1, "12", "2.10"),
    ]

    leche = store["lines"][0]
    leche_row = product_row(world, "L1")
    assert leche["product_id"] == leche_row["id"]
    assert leche["canonical_id"] == leche_row["canonical_id"]
    assert leche["brand"] == "Hacendado"
    assert leche["image_url"] == "https://example.test/l1.jpg"

    platano = store["lines"][2]
    assert platano["brand"] is None
    assert platano["image_url"] is None

    assert body["route"] == [
        [42.5987, -5.5671],
        [42.6, -5.57],
        [42.5987, -5.5671],
    ]
    assert body["explanation"] == (
        "Compra en Mercadona. Total: 11,70 € y 9 min de trayecto (ida y vuelta)."
    )


def test_each_line_dates_the_price_in_the_selected_zone(world):
    # A later sighting in another zone must not make our milk look fresher.
    world.connection.execute(
        text(
            "update price_current set last_seen_at = '2026-11-16 05:07+00' "
            "where chain_product_id <> :milk or zone_id <> :zone"
        ),
        {"milk": product_row(world, "L1")["id"], "zone": world.ids["z1"]},
    )
    response = world.client.post("/api/recommendations", json=payload(FIVE_ITEMS))
    assert response.status_code == 200
    body = response.json()
    assert body["data_as_of"] == "2026-11-13T05:07:00Z"
    milk, *others = body["stores"][0]["lines"]
    assert milk["price_seen_at"] == body["data_as_of"]
    assert {line["price_seen_at"] for line in others} == {"2026-11-16T05:07:00Z"}
    assert body["total_cost"] == "11.70"


def test_line_without_products_is_missing_with_its_reason(world):
    response = world.client.post(
        "/api/recommendations",
        json=payload([*FIVE_ITEMS, item("producto raro", "vacio", "1", "ud")]),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["missing"] == [
        {"line_id": 5, "text": "producto raro", "reason": "not_available", "stop": None}
    ]
    assert body["explanation"].endswith(
        "No hemos encontrado «producto raro» en las tiendas cercanas."
    )


def test_routing_failure_returns_503(world):
    world.client.app.dependency_overrides[get_routing_engine] = lambda: FakeRouting(fail=True)
    response = world.client.post("/api/recommendations", json=payload(FIVE_ITEMS))
    assert response.status_code == 503
    assert response.json() == {
        "detail": "No se ha podido calcular la ruta. Inténtalo de nuevo en unos minutos."
    }


def test_no_stores_near_returns_422(world):
    response = world.client.post(
        "/api/recommendations", json=payload(FIVE_ITEMS, origin={"lat": 0.0, "lon": 0.0})
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "No hay tiendas con precios cerca de este punto."}


def test_empty_items_are_rejected(world):
    response = world.client.post("/api/recommendations", json=payload([]))
    assert response.status_code == 422


def test_same_request_twice_gives_the_same_basket(world):
    first = world.client.post("/api/recommendations", json=payload(FIVE_ITEMS)).json()
    second = world.client.post("/api/recommendations", json=payload(FIVE_ITEMS)).json()
    assert first["id"] != second["id"]
    for body in (first, second):
        body.pop("id")
    assert first == second


def test_recommendation_is_stored_with_a_rounded_origin(world):
    body = world.client.post("/api/recommendations", json=payload(FIVE_ITEMS)).json()
    row = (
        world.connection.execute(
            text(
                "select id::text as id, origin_cell, engine_version, travel_mode, priority_mode, "
                "max_stores, request, result from recommendation where id = cast(:id as uuid)"
            ),
            {"id": body["id"]},
        )
        .mappings()
        .one()
    )
    assert row["id"] == body["id"]
    assert row["origin_cell"] == "42.600,-5.565"
    assert "42.5987" not in row["origin_cell"]
    assert "-5.5671" not in row["origin_cell"]
    assert row["engine_version"] == ENGINE_VERSION
    assert (row["travel_mode"], row["priority_mode"], row["max_stores"]) == (
        "walk",
        "balanced",
        2,
    )
    assert row["request"]["items"][0]["category_key"] == "leche"
    assert row["request"]["origin"] == "42.600,-5.565"
    assert row["result"]["total_cost"] == "11.70"
    assert "route" not in row["result"]

    request_text = world.connection.execute(
        text("select request::text from recommendation where id = cast(:id as uuid)"),
        {"id": body["id"]},
    ).scalar_one()
    result_text = world.connection.execute(
        text("select result::text from recommendation where id = cast(:id as uuid)"),
        {"id": body["id"]},
    ).scalar_one()
    for exact in ("42.5987", "-5.5671"):
        assert exact not in request_text
        assert exact not in result_text

    parts = (
        world.connection.execute(
            text(
                "select count(*) as total, count(canonical_id) as with_canonical "
                "from recommendation_item where recommendation_id = cast(:id as uuid)"
            ),
            {"id": body["id"]},
        )
        .mappings()
        .one()
    )
    assert parts["total"] == 5
    assert parts["with_canonical"] == 5


def test_request_body_is_not_mutated_by_the_endpoint(world):
    body = payload(FIVE_ITEMS)
    original = copy.deepcopy(body)
    assert world.client.post("/api/recommendations", json=body).status_code == 200
    assert body == original


@pytest.mark.parametrize(
    ("text", "category_key", "quantity", "unit", "variants", "expected"),
    [
        ("arroz basmati", "arroz_variedad", "1", "kg", None, "Arroz basmati Hacendado"),
        ("arroz", "arroz_variedad", "1", "kg", None, "Arroz redondo Hacendado"),
        ("pasta espaguetis", "pasta", "0.5", "kg", None, "Espaguetis Hacendado"),
        ("pasta/espaguetis", "pasta", "0.5", "kg", None, "Espaguetis Hacendado"),
        ("cerveza", "cerveza", "1", "ud", None, "Cerveza normal Hacendado"),
        ("coca-cola", "refresco_cola", "1", "ud", None, "Coca-Cola Hacendado"),
        ("yogur", "yogur", "4", "ud", None, "Yogur natural Hacendado"),
        ("pasta", "pasta", "0.5", "kg", ["integral"], "Macarrón rayado integral Hacendado"),
        ("atún", "atun", "1", "ud", ["al_natural"], "Atún al natural Hacendado"),
    ],
)
def test_line_words_and_plain_variants_pick_the_right_product(
    world, text, category_key, quantity, unit, variants, expected
):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item(text, category_key, quantity, unit, variants=variants)]),
    ).json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == expected


def test_brand_filter_matches_whole_words_only(world):
    response = world.client.post(
        "/api/recommendations",
        json=payload([item("refresco dia", "refresco", "1", "ud", brand="Dia")]),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Refresco Dia cola"
    assert body["total_cost"] == "2.00"


def test_private_label_from_the_brand_table_is_excluded(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("yogur natural", "yogur", "4", "ud", private_label_ok=False)]),
    ).json()
    assert body["stores"] == []
    assert body["total_cost"] == "0"
    assert body["minutes"] == "0"
    assert body["route"] == []
    assert body["data_as_of"] is None
    assert body["missing"] == [
        {"line_id": 0, "text": "yogur natural", "reason": "not_available", "stop": None}
    ]


def test_short_item_does_not_fall_back_to_a_substring(world):
    body = world.client.post(
        "/api/recommendations", json=payload([item("pan", "pan", "1", "kg")])
    ).json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Pan de pueblo"
    assert body["total_cost"] == "2.00"


def test_a_chain_category_without_canonicals_only_offers_the_matched_product(world):
    body = world.client.post(
        "/api/recommendations", json=payload([item("papel de horno", "papel_horno", "1", "ud")])
    ).json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Papel de horno Bosque Verde"
    assert body["total_cost"] == "1.20"


def test_no_line_with_products_gives_an_empty_answer(world):
    body = world.client.post(
        "/api/recommendations", json=payload([item("producto raro", "vacio", "1", "ud")])
    ).json()
    assert body["stores"] == []
    assert body["total_cost"] == "0"
    assert body["minutes"] == "0"
    assert body["route"] == []
    assert body["data_as_of"] is None
    assert body["missing"] == [
        {"line_id": 0, "text": "producto raro", "reason": "not_available", "stop": None}
    ]
    assert body["explanation"] == (
        "No hemos encontrado nada de tu lista en las tiendas cercanas. "
        "No hemos encontrado «producto raro» en las tiendas cercanas."
    )


def test_unknown_categories_give_an_empty_answer(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("producto misterioso", "no-existe", "1", "ud")]),
    ).json()
    assert body["stores"] == []
    assert body["total_cost"] == "0"
    assert body["minutes"] == "0"
    assert body["route"] == []
    assert body["data_as_of"] is None
    assert body["missing"] == [
        {"line_id": 0, "text": "producto misterioso", "reason": "not_available", "stop": None}
    ]
    assert body["explanation"].startswith(
        "No hemos encontrado nada de tu lista en las tiendas cercanas."
    )


def test_lines_of_the_same_leaf_keep_their_own_brand(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload(
            [
                item("leche semidesnatada", "leche", "2", "l"),
                item("leche pascual", "leche", "1", "l", brand="Pascual"),
            ]
        ),
    ).json()
    assert body["missing"] == []
    lines = [(line["text"], line["product_name"]) for line in body["stores"][0]["lines"]]
    assert lines == [
        ("leche semidesnatada", "Leche semidesnatada Hacendado"),
        ("leche pascual", "Leche entera Pascual"),
    ]


def test_a_brand_without_products_is_reported_as_missing(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("leche puleva", "leche", "1", "l", brand="Puleva")]),
    ).json()
    assert body["missing"] == [
        {"line_id": 0, "text": "leche puleva", "reason": "not_available", "stop": None}
    ]


def test_brand_alias_finds_the_brand_products(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("refresco", "refresco", "1", "ud", brand="cocacola")]),
    ).json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Coca Cola Zero"


def test_product_of_another_dimension_is_not_offered(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("leche semidesnatada", "leche", "1", "ud")]),
    ).json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Leche semidesnatada Hacendado"
    assert body["total_cost"] == "0.95"


def test_a_leaf_compares_by_the_measure_its_products_are_sold_in(world):
    # The leaf says kilos, but its milk is sold by the litre: the line compares litres and
    # does not fall back on the one powdered milk.
    world.connection.execute(text("update category set base_unit = 'kg' where key = 'leche'"))
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("leche semidesnatada", "leche", "1", "ud")]),
    ).json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Leche semidesnatada Hacendado"
    assert body["total_cost"] == "0.95"


def test_a_line_that_states_a_measure_keeps_it(world):
    # «Leche en polvo, 900 g» asks for mass: the powder is the one product that can take it.
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("leche", "leche", "900", "g", accept="any")]),
    ).json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Leche en polvo desnatada"


def test_a_counter_product_priced_per_kilo_is_weighed_to_order(world):
    # Minced pork at the counter, 6 €/kg: the line asks for the usual 500 g pack and pays
    # 3 €, not the 6 € of a whole kilogram.
    chain_category = world.connection.execute(
        text("select id from chain_category where category_id = :carne"),
        {"carne": world.ids["carne"]},
    ).scalar_one()
    _chain_product(
        world.connection,
        world.ids,
        chain_category,
        "CA4",
        "Carne picada de cerdo el kilo",
        "1",
        "kg",
        1,
        "6.00",
        "6.10",
        canonical_category=world.ids["carne"],
    )
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("carne picada", "carne", "1", "ud")]),
    ).json()
    line = body["stores"][0]["lines"][0]
    assert line["product_name"] == "Carne picada de cerdo el kilo"
    assert (line["quantity_bought"], line["cost"]) == ("0.5", "3.00")


def test_a_kilo_bag_outside_the_fresh_departments_stays_a_bag(world):
    # Rice is not weighed at a counter: «Arroz redondo kilo» is a bag of one kilogram.
    chain_category = world.connection.execute(
        text("select id from chain_category where category_id = :arroz"),
        {"arroz": world.ids["arroz"]},
    ).scalar_one()
    _chain_product(
        world.connection,
        world.ids,
        chain_category,
        "AR9",
        "Arroz redondo kilo",
        "1",
        "kg",
        1,
        "0.50",
        "0.50",
        canonical_category=world.ids["arroz"],
    )
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("arroz redondo", "arroz", "0.5", "kg")]),
    ).json()
    lines = [line for store in body["stores"] for line in store["lines"]]
    assert all(
        line["product_name"] != "Arroz redondo kilo" or line["cost"] == "0.50" for line in lines
    )


def _carrefour_milk(world, price: str) -> int:
    category = _chain_category(
        world.connection, world.ids["chain2"], "31", "Leche", world.ids["leche"]
    )
    return _chain_product(
        world.connection,
        world.ids,
        world.ids["leche"],
        "C2",
        "Leche semidesnatada Carrefour",
        "1",
        "l",
        1,
        price,
        price,
        chain=world.ids["chain2"],
        chain_category=category,
        # The same canonical as the Mercadona milk.
        canonical_id=product_row(world, "L1")["canonical_id"],
        zones=(world.ids["z3"],),
    )


def test_a_cheaper_plan_with_more_minutes_is_offered(world):
    # The nearby Mercadona sells the milk at 0,95 € (8,5 min there and back); the Carrefour,
    # 18 min away, at 0,40 €. «Equilibrado» keeps the nearby store and offers the other one.
    _carrefour_milk(world, "0.40")
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("leche semidesnatada", "leche", "1", "ud")]),
    ).json()
    assert [store["chain"] for store in body["stores"]] == ["Mercadona"]
    assert body["cheaper"] == {
        "store_names": ["Carrefour"],
        "total_cost": "0.40",
        "minutes": "18",
        "savings": "0.55",
        "extra_minutes": "9.5",
    }

    # Asking again with «ahorro» gives that plan, with nothing more to offer.
    taken = world.client.post(
        "/api/recommendations",
        json=payload([item("leche semidesnatada", "leche", "1", "ud")], priority_mode="savings"),
    ).json()
    assert ([s["chain"] for s in taken["stores"]], taken["total_cost"]) == (["Carrefour"], "0.40")
    assert taken["cheaper"] is None


def test_a_cheaper_plan_that_saves_little_is_not_offered(world):
    _carrefour_milk(world, "0.50")
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("leche semidesnatada", "leche", "1", "ud")]),
    ).json()
    assert [store["chain"] for store in body["stores"]] == ["Mercadona"]
    assert body["cheaper"] is None


def test_counted_line_of_a_weighed_leaf_picks_by_price_per_kilo(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("pollo", "pollo", "1", "ud")]),
    ).json()
    assert body["missing"] == []
    line = body["stores"][0]["lines"][0]
    assert line["product_name"] == "Pollo entero"
    assert line["quantity_bought"] == "0.63"
    assert line["base_unit"] == "kg"
    assert line["quantity_requested"] is None


def test_line_without_a_matching_name_keeps_every_product(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("pollo", "aves", "1", "kg")]),
    ).json()
    assert body["stores"][0]["lines"][0]["product_name"] == "Muslo de pavo"
    assert body["total_cost"] == "2.50"


def test_chains_filter_limits_the_candidate_stores(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("arroz redondo", "arroz", "1", "kg")], chains=["carrefour"]),
    ).json()
    assert body["missing"] == []
    assert [store["chain"] for store in body["stores"]] == ["Carrefour"]
    assert body["total_cost"] == "1.30"

    only_mercadona = world.client.post(
        "/api/recommendations",
        json=payload([item("arroz redondo", "arroz", "1", "kg")], chains=["mercadona"]),
    ).json()
    assert only_mercadona["stores"] == []
    assert only_mercadona["missing"][0]["text"] == "arroz redondo"


def test_the_candidates_are_the_nearest_store_of_each_chain_and_zone(world):
    ids = world.ids
    # Two more Mercadonas of zone one, nearer than the Carrefour: they would fill a limit of
    # three nearest stores and leave Carrefour out, although they price nothing new.
    _store(world.connection, ids["chain"], ids["z1"], "Mercadona dos", (42.5990, -5.5672))
    _store(world.connection, ids["chain"], ids["z1"], "Mercadona tres", (42.5992, -5.5673))
    with Session(bind=world.connection) as session:
        stores = candidate_stores(session, ORIGIN, TravelMode.CAR, Settings(candidate_stores=3))
    assert [(store.name, store.zone_id) for store in stores] == [
        ("Mercadona dos", ids["z1"]),
        ("Mercadona Centro", ids["z2"]),
        ("Carrefour", ids["z3"]),
    ]


def test_an_unknown_chain_that_leaves_no_stores_returns_422(world):
    response = world.client.post(
        "/api/recommendations",
        json=payload(FIVE_ITEMS, chains=["no-existe"]),
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "No hay tiendas con precios cerca de este punto."}


def test_a_vague_line_is_rejected_before_calculating_the_basket(world):
    response = world.client.post(
        "/api/recommendations",
        json=payload([item("pollo preparado", "vague", "1", "kg")]),
    )
    assert response.status_code == 422
    assert response.json() == {
        "detail": {
            "code": "VAGUE_LINE",
            "line_id": 0,
            "category_key": "vague",
            "message": "Elige qué pollo preparado quieres antes de calcular la cesta.",
        }
    }


def test_a_generic_line_that_accepts_any_canonical_buys_from_the_whole_category(world):
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("yogur", "vague_any", "1", "kg", accept="any")]),
    ).json()
    assert body["missing"] == []
    line = body["stores"][0]["lines"][0]
    # The cheapest canonical of the category is a variant ("griego"), not the plain one.
    assert line["product_name"] == "Yogur griego Hacendado"
    assert body["total_cost"] == "3.00"


def test_a_bare_word_buys_what_it_usually_means(world):
    _add_cheese_family(world)
    world.connection.execute(
        text("update category set usual = '{queso_vaca}', forms = '{queso}' where key = 'quesos'")
    )

    def bought(words: str) -> str:
        line = item(words, "quesos", "1", "kg", accept="any")
        body = world.client.post("/api/recommendations", json=payload([line])).json()
        assert body["missing"] == []
        return body["stores"][0]["lines"][0]["product_name"]

    # The sheep cheese is cheaper, but «queso» means the other one here.
    assert "vaca" in bought("queso").lower()
    assert "vaca" in bought("1 kg de queso").lower()
    # A line that says more keeps its meaning.
    assert "oveja" in bought("queso de oveja").lower()

    # With nothing on sale in its usual leaf, the word takes the family, as before.
    world.connection.execute(
        text(
            "update chain_product set is_active = false where canonical_id in (select k.id from "
            "canonical_product k join category c on c.id = k.category_id where c.key = :key)"
        ),
        {"key": "queso_vaca"},
    )
    assert "oveja" in bought("queso").lower()


def _add_cheese_family(world) -> None:
    """A vague cheese family with two canonicals whose facets name a different milk.

    The sheep cheese is cheaper, so a view that does not ask for cow milk buys it.
    """
    connection = world.connection
    ids = world.ids
    family = _category(connection, "quesos", "Quesos", 2, ids["lacteos"], "kg", is_vague=True)
    _closure(connection, ids["lacteos"], family, 1)
    _closure(connection, family, family, 0)
    for key, name, milk, price in (
        ("queso_vaca", "Queso de vaca", "vaca", "2.00"),
        ("queso_oveja", "Queso de oveja", "oveja", "1.00"),
    ):
        leaf = _category(connection, key, name, 3, family, "kg")
        _closure(connection, leaf, leaf, 0)
        _closure(connection, family, leaf, 1)
        _closure(connection, ids["lacteos"], leaf, 2)
        canonical = _canonical(connection, leaf, name, "", "kg")
        connection.execute(
            text("update canonical_product set facets = cast(:facets as jsonb) where id = :id"),
            {"facets": json.dumps({"leche": [milk]}), "id": canonical},
        )
        chain_category = _chain_category(connection, ids["chain"], key, name, leaf)
        _chain_product(
            connection,
            ids,
            leaf,
            key,
            f"{name} Hacendado",
            "1",
            "kg",
            1,
            price,
            price,
            canonical_id=canonical,
            chain_category=chain_category,
        )


def _write_sections(tmp_path, monkeypatch) -> None:
    path = tmp_path / "sections_es.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "families": [
                    {
                        "family": "quesos",
                        "sections": [
                            {
                                "key": "de_vaca",
                                "name": "De vaca",
                                "rule": {"values": {"leche": ["vaca"]}},
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(catalog, "navigation_sections", lambda: load_sections(path))


def test_a_view_line_buys_the_cheapest_cheese_with_the_requested_value(world):
    _add_cheese_family(world)
    response = world.client.post(
        "/api/recommendations",
        json=payload(
            [
                item(
                    "Añadir cualquier queso de vaca en lonchas",
                    "quesos",
                    "1",
                    "kg",
                    family="quesos",
                    values=["leche:vaca"],
                )
            ]
        ),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["missing"] == []
    # The sheep cheese is cheaper, but the view asks for cow milk.
    assert body["stores"][0]["lines"][0]["product_name"] == "Queso de vaca Hacendado"


def test_a_view_line_without_values_buys_the_cheapest_cheese_of_the_family(world):
    _add_cheese_family(world)
    response = world.client.post(
        "/api/recommendations",
        json=payload([item("Añadir cualquier queso", "quesos", "1", "kg", family="quesos")]),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Queso de oveja Hacendado"


def test_a_view_line_honours_the_section_of_its_family(world, tmp_path, monkeypatch):
    _add_cheese_family(world)
    _write_sections(tmp_path, monkeypatch)
    body = world.client.post(
        "/api/recommendations",
        json=payload(
            [
                item(
                    "Añadir cualquier queso de vaca",
                    "quesos",
                    "1",
                    "kg",
                    family="quesos",
                    nav="de_vaca",
                )
            ]
        ),
    ).json()
    assert body["missing"] == []
    assert body["stores"][0]["lines"][0]["product_name"] == "Queso de vaca Hacendado"


def test_a_view_line_with_an_unknown_section_is_rejected(world, tmp_path, monkeypatch):
    _add_cheese_family(world)
    _write_sections(tmp_path, monkeypatch)
    response = world.client.post(
        "/api/recommendations",
        json=payload(
            [
                item(
                    "Añadir cualquier queso de vaca",
                    "quesos",
                    "1",
                    "kg",
                    family="quesos",
                    nav="no-existe",
                )
            ]
        ),
    )
    assert response.status_code == 422
    assert "unknown navigation section" in response.json()["detail"]


def test_accepting_any_product_on_a_concrete_line_is_rejected(world):
    row = product_row(world, "L1")
    response = world.client.post(
        "/api/recommendations",
        json=payload([item("leche", product_id=row["id"], quantity="1", unit="ud", accept="any")]),
    )
    assert response.status_code == 422
    assert "a concrete product line cannot accept any product" in response.text


def test_an_any_line_of_an_exact_only_category_is_rejected(world):
    _make_exact_only(world, "leche")
    response = world.client.post(
        "/api/recommendations",
        json=payload([item("leche", "leche", "1", "l", accept="any")]),
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "EXACT_ONLY"


def _make_exact_only(world, key: str) -> None:
    world.connection.execute(
        text("update category set exact_only = true where key = :key"), {"key": key}
    )


def test_a_generic_line_of_an_exact_only_category_is_rejected(world):
    _make_exact_only(world, "leche")
    response = world.client.post(
        "/api/recommendations",
        json=payload([item("yogur", "yogur", "1", "ud"), item("leche", "leche", "1", "l")]),
    )
    assert response.status_code == 422
    assert response.json() == {
        "detail": {
            "code": "EXACT_ONLY",
            "line_id": 1,
            "category_key": "leche",
            "message": (
                "Elige el producto concreto: en «leche» los tonos no se cambian uno por otro."
            ),
        }
    }


def test_an_equivalent_concrete_line_of_an_exact_only_category_buys_that_product(world):
    _make_exact_only(world, "leche")
    row = product_row(world, "L4")
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("leche sin lactosa", product_id=row["id"], quantity="1", unit="ud")]),
    ).json()
    line = body["stores"][0]["lines"][0]
    assert line["product_id"] == row["id"]
    assert body["total_cost"] == "1.05"
    assert body["flex_savings"] is None


def test_exact_only_lines_do_not_count_in_flex_savings(world):
    _make_exact_only(world, "leche")
    row = product_row(world, "L4")
    body = world.client.post(
        "/api/recommendations",
        json=payload(
            [
                item(
                    "leche sin lactosa",
                    product_id=row["id"],
                    accept="exact",
                    quantity="1",
                    unit="ud",
                )
            ]
        ),
    ).json()
    assert body["total_cost"] == "1.05"
    assert body["flex_savings"] is None


def test_exact_only_lines_never_trigger_the_flexible_recalculation(world, monkeypatch):
    from smart_basket.recommender import service

    _make_exact_only(world, "leche")
    calls = []
    original = service.build_catalog

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "build_catalog", counting)
    row = product_row(world, "L4")
    body = world.client.post(
        "/api/recommendations",
        json=payload(
            [item("leche", product_id=row["id"], accept="exact", quantity="1", unit="ud")]
        ),
    ).json()
    assert body["flex_savings"] is None
    # Only the basket itself is built: no line can pass to equivalents.
    assert len(calls) == 1


def test_a_basket_line_says_whether_its_product_has_shades(world):
    _make_exact_only(world, "leche")
    shades = product_row(world, "L4")["id"]
    body = world.client.post(
        "/api/recommendations",
        json=payload(
            [
                item("leche", product_id=shades, quantity="1", unit="ud"),
                item("yogur natural", "yogur", "4", "ud"),
            ]
        ),
    ).json()
    flags = {line["text"]: line["exact_only"] for line in body["stores"][0]["lines"]}
    assert flags == {"leche": True, "yogur natural": False}


def test_a_line_needs_exactly_one_of_category_and_product(world):
    both = item("leche", "leche", "1", "l", product_id=1)
    neither = item("leche", "1", "l")
    for line in (both, neither):
        assert world.client.post("/api/recommendations", json=payload([line])).status_code == 422


def test_an_unknown_product_is_rejected(world):
    response = world.client.post(
        "/api/recommendations",
        json=payload([item("no existe", product_id=999999, quantity="1", unit="ud")]),
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Producto desconocido."}


def test_repeating_a_purchase_reprices_the_packs_without_rewriting_the_first_plan(world):
    milk = product_row(world, "L1")["id"]
    yogurt = product_row(world, "Y1")["id"]
    request = payload(
        [
            item("leche", product_id=milk, quantity="2", accept="exact"),
            item("yogur", product_id=yogurt, accept="exact"),
        ]
    )
    first = world.client.post("/api/recommendations", json=request).json()
    assert first["total_cost"] == "3.10"
    # A missing product can reappear in the next crawl. The saved request must
    # still ask for it, without charging the old shelf price during its absence.
    world.connection.execute(
        text("update chain_product_zone set is_available = false where chain_product_id = :id"),
        {"id": yogurt},
    )
    partial = world.client.post("/api/recommendations", json=request).json()
    assert partial["total_cost"] == "1.90"
    assert [(m["line_id"], m["reason"]) for m in partial["missing"]] == [(1, "not_available")]
    world.connection.execute(
        text("update chain_product_zone set is_available = true where chain_product_id = :id"),
        {"id": yogurt},
    )
    world.connection.execute(
        text(
            "update price_current set price = case when chain_product_id = :milk then 1.25 "
            "else 1.15 end, last_seen_at = '2026-11-13 08:00+00' "
            "where chain_product_id in (:milk, :yogurt)"
        ),
        {"milk": milk, "yogurt": yogurt},
    )
    second = world.client.post("/api/recommendations", json=request).json()
    assert not second["missing"]
    assert second["id"] != first["id"]
    assert second["data_as_of"] == "2026-11-13T08:00:00Z"
    assert second["total_cost"] == "3.65"
    assert {
        line["product_id"]: (line["packs"], line["cost"])
        for store in second["stores"]
        for line in store["lines"]
    } == {milk: (2, "2.50"), yogurt: (1, "1.15")}
    saved = world.connection.execute(
        text("select result from recommendation where id = cast(:id as uuid)"), {"id": first["id"]}
    ).scalar_one()
    assert saved["total_cost"] == first["total_cost"]


@pytest.mark.parametrize(
    ("accept", "exact_only", "substitute"),
    [("exact", False, False), ("equivalent", False, True), ("equivalent", True, False)],
)
def test_a_retired_product_on_a_saved_list_does_not_block_the_other_lines(
    world, accept, exact_only, substitute
):
    retired = product_row(world, "Y1")["id"]
    alternative = product_row(world, "Y2")["id"]
    milk = product_row(world, "L1")["id"]
    if exact_only:
        _make_exact_only(world, "yogur")
    request = payload(
        [
            item("yogur", product_id=retired, quantity="2", accept=accept),
            item("leche", product_id=milk, accept="exact"),
        ]
    )
    # Leave the old zone price and availability in place to catch stale purchases.
    world.connection.execute(
        text("update chain_product set is_active = false where id = :id"), {"id": retired}
    )
    response = world.client.post("/api/recommendations", json=request)
    assert response.status_code == 200, response.text
    plan = response.json()
    lines = {line["line_id"]: line for store in plan["stores"] for line in store["lines"]}
    assert lines[1]["product_id"] == milk
    if substitute:
        assert plan["missing"] == []
        assert (lines[0]["product_id"], lines[0]["packs"]) == (alternative, 2)
    else:
        assert set(lines) == {1}
        assert [(m["line_id"], m["reason"]) for m in plan["missing"]] == [(0, "not_available")]
        # The single-store reference covers only the milk, as in FR-17.
        assert plan["total_cost"] == plan["reference_cost"] == "0.95"
        assert plan["savings"] == "0.00"


def test_a_smaller_equivalent_reports_the_original_package_content(world):
    retired = product_row(world, "Y1")["id"]
    world.connection.execute(
        text("update chain_product set is_active = false, pack_count = 5 where id = :id"),
        {"id": retired},
    )
    request = payload([item("yogur", product_id=retired, accept="equivalent")])
    plan = world.client.post("/api/recommendations", json=request).json()
    line = plan["stores"][0]["lines"][0]
    assert line["product_id"] == product_row(world, "Y2")["id"]
    assert line["packs"] == 1
    assert (line["quantity_requested"], line["quantity_bought"], line["base_unit"]) == (
        "5",
        "4",
        "ud",
    )


@pytest.mark.parametrize(
    ("original", "other", "expected"),
    [
        ({"ud": "32"}, {"l": "0.576"}, None),
        ({"ud": "32"}, {"l": "0.576", "ud": "1"}, None),
        ({"ud": "32"}, {"l": "0.576", "ud": "2"}, None),
        ({"ud": "32"}, {"l": "0.576", "ud": "32"}, (2, "ud", "64", "64")),
        ({"ud": "32", "l": "0.648"}, {"l": "0.576"}, (3, "l", "1.296", "1.728")),
        ({"ud": "32", "kg": "0.648"}, {"l": "0.576"}, None),
    ],
)
def test_equivalent_pack_counts_need_a_common_measure(world, original, other, expected):
    retired = product_row(world, "Y1")["id"]
    offered = product_row(world, "Y2")["id"]
    world.connection.execute(
        text(
            "update chain_product set is_active = false, pack_count = 1, base_quantity = 32, "
            "measures = cast(:data as jsonb) where id = :id"
        ),
        {"data": json.dumps(original), "id": retired},
    )
    world.connection.execute(
        text(
            "update chain_product set base_unit = 'l', pack_count = 1, base_quantity = 0.576, "
            "measures = cast(:data as jsonb) where id = :id"
        ),
        {"data": json.dumps(other), "id": offered},
    )
    request = payload([item("32 lavados", product_id=retired, quantity="2")])
    plan = world.client.post("/api/recommendations", json=request).json()
    if expected is None:
        assert plan["stores"] == []
        assert plan["missing"][0]["reason"] == "not_available"
        assert "no podemos comparar las cantidades" in plan["explanation"]
        assert "No hemos encontrado" not in plan["explanation"]
        return
    line = plan["stores"][0]["lines"][0]
    assert line["product_id"] == offered
    # Three 576 ml bottles cover 1,296 ml within the band, whereas two fall short.
    fields = ("packs", "base_unit", "quantity_requested", "quantity_bought")
    assert tuple(line[key] for key in fields) == expected


def test_suspect_secondary_multipack_measure_does_not_buy_twenty_boxes(world):
    retired = product_row(world, "Y1")["id"]
    world.connection.execute(
        text(
            "update chain_product set is_active = false, pack_count = 1, base_quantity = 20, "
            "stated_quantity = 0.104, stated_unit = 'kg', stated_pack_count = 20, "
            "measures = cast(:data as jsonb) where id = :id"
        ),
        {"data": json.dumps({"ud": "20", "kg": "2.08"}), "id": retired},
    )
    world.connection.execute(
        text(
            "update chain_product set base_unit = 'kg', pack_count = 1, base_quantity = 0.104 "
            "where chain_sku = 'Y2'"
        )
    )
    request = payload([item("20 uds x 104 g", product_id=retired)])
    plan = world.client.post("/api/recommendations", json=request).json()
    assert plan["stores"] == []
    assert plan["missing"][0]["reason"] == "not_available"


def test_equivalent_can_use_the_stated_weight_of_a_counted_pack(world):
    retired = product_row(world, "Y1")["id"]
    world.connection.execute(
        text(
            "update chain_product set is_active = false, base_unit = 'kg', "
            "base_quantity = 0.125 where id = :id"
        ),
        {"id": retired},
    )
    world.connection.execute(
        text("update chain_product set measures = cast(:data as jsonb) where chain_sku = 'Y2'"),
        {"data": json.dumps({"ud": "4", "kg": "0.5"})},
    )
    request = payload([item("4 yogures", product_id=retired)])
    plan = world.client.post("/api/recommendations", json=request).json()
    line = plan["stores"][0]["lines"][0]
    assert (line["packs"], line["base_unit"], line["quantity_bought"]) == (1, "kg", "0.5")


def test_a_retired_exact_item_on_its_own_stays_missing_even_with_active_equivalents(world):
    retired = product_row(world, "Y1")["id"]
    world.connection.execute(
        text("update chain_product set is_active = false where id = :id"), {"id": retired}
    )
    request = payload([item("yogur", product_id=retired, accept="exact")])
    response = world.client.post("/api/recommendations", json=request)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["stores"] == []
    assert Decimal(plan["total_cost"]) == 0
    assert plan["reference_cost"] is plan["savings"] is None
    assert [m["line_id"] for m in plan["missing"]] == [0]


def test_a_concrete_line_counts_units_and_unknown_variants_are_rejected(world):
    puleva = product_row(world, "L1")["id"]
    bad_unit = item("leche", product_id=puleva, quantity="1", unit="l")
    unknown_variant = item("leche", "leche", "1", "l", variants=["no-existe"])
    for line in (bad_unit, unknown_variant):
        assert world.client.post("/api/recommendations", json=payload([line])).status_code == 422


def test_an_exact_concrete_line_reports_what_equivalents_would_save(world):
    row = product_row(world, "L4")
    product_id, canonical_id = row["id"], row["canonical_id"]
    body = world.client.post(
        "/api/recommendations",
        json=payload(
            [
                item(
                    "leche sin lactosa",
                    product_id=product_id,
                    accept="exact",
                    quantity="1",
                    unit="ud",
                )
            ]
        ),
    ).json()
    assert body["missing"] == []
    line = body["stores"][0]["lines"][0]
    assert line["line_id"] == 0
    assert line["product_id"] == product_id
    assert line["canonical_id"] == canonical_id
    assert line["product_name"] == "Leche sin lactosa Hacendado"
    assert line["packs"] == 1
    assert body["total_cost"] == "1.05"
    assert body["flex_savings"] == {
        "total": "0.15",
        "lines": [{"line_id": 0, "savings": "0.15"}],
    }


def test_flex_savings_discloses_a_smaller_equivalent_before_switching(world):
    exact = product_row(world, "Y2")["id"]
    world.connection.execute(
        text("update chain_product set pack_count = 5 where id = :id"), {"id": exact}
    )
    world.connection.execute(
        text("update price_current set price = 2 where chain_product_id = :id"), {"id": exact}
    )
    request = item("yogur", product_id=exact, accept="exact", quantity="1", unit="ud")
    current = world.client.post("/api/recommendations", json=payload([request])).json()
    request["accept"] = "equivalent"
    other = world.client.post("/api/recommendations", json=payload([request])).json()
    assert current["total_cost"] == "2.00"
    assert other["total_cost"] == "1.20"
    assert current["flex_savings"]["total"] == "0.80"
    assert current["flex_savings"]["quantity_changes"] == [
        {"line_id": 0, "current": "5", "alternative": "4", "base_unit": "ud"}
    ]


def test_exact_lines_do_not_offer_savings_without_a_cheaper_equivalent(world):
    product_id = product_row(world, "L1")["id"]
    body = world.client.post(
        "/api/recommendations",
        json=payload(
            [
                item(
                    "leche semidesnatada",
                    product_id=product_id,
                    accept="exact",
                    quantity="1",
                    unit="ud",
                )
            ]
        ),
    ).json()
    assert body["total_cost"] == "0.95"
    assert body["flex_savings"] is None


def test_an_equivalent_concrete_line_offers_no_flex_savings(world):
    product_id = product_row(world, "L4")["id"]
    body = world.client.post(
        "/api/recommendations",
        json=payload([item("leche sin lactosa", product_id=product_id, quantity="1", unit="ud")]),
    ).json()
    assert body["total_cost"] == "0.90"
    assert body["flex_savings"] is None


def _query(return_to_origin: bool) -> RecommendationQuery:
    return RecommendationQuery(
        items=tuple(
            Item(
                text=line["text"],
                category_key=line["category_key"],
                quantity=Decimal(line["quantity"]),
                unit=Unit(line["unit"]),
            )
            for line in FIVE_ITEMS
        ),
        origin=GeoPoint(42.5987, -5.5671),
        mode=TravelMode.WALK,
        max_stores=2,
        priority_mode=PriorityMode.BALANCED,
        return_to_origin=return_to_origin,
        degraded=False,
        payload={},
    )


def test_route_goes_origin_stores_origin_when_returning(world):
    session = Session(bind=world.connection)
    body = recommend(session, _query(True), FakeRouting(), date(2026, 11, 13), get_settings())
    assert body.route == [
        [42.5987, -5.5671],
        [42.6, -5.57],
        [42.5987, -5.5671],
    ]


def test_route_goes_origin_store_when_not_returning(world):
    session = Session(bind=world.connection)
    body = recommend(session, _query(False), FakeRouting(), date(2026, 11, 13), get_settings())
    assert body.route == [
        [42.5987, -5.5671],
        [42.6, -5.57],
    ]


def _offer(world, product_id: int, zone_id: int, kind: str, **values) -> None:
    columns = {
        "promo_price": None,
        "percent": None,
        "requires_loyalty": False,
        "applied_in_price": False,
        **values,
    }
    dates = {"start": "2026-11-01", "end": None, **values}
    promotion_id = world.connection.execute(
        text(
            "insert into promotion (chain_id, kind, promo_price, percent, requires_loyalty, "
            "applied_in_price, valid, source, raw_text) select chain_id, :kind, :promo_price, "
            ":percent, :requires_loyalty, :applied_in_price, "
            "daterange(cast(:start as date), cast(:end as date)), 'web', :label "
            "from chain_product where id = :product returning id"
        ),
        {"kind": kind, "product": product_id, "label": values.get("label"), **dates, **columns},
    ).scalar_one()
    world.connection.execute(
        text("insert into promotion_target (promotion_id, chain_product_id) values (:p, :c)"),
        {"p": promotion_id, "c": product_id},
    )
    world.connection.execute(
        text("insert into promotion_zone (promotion_id, zone_id) values (:p, :z)"),
        {"p": promotion_id, "z": zone_id},
    )


@pytest.mark.parametrize(
    "label",
    [
        "2ª unidad: 100 % a tu tarjeta E.Leclerc",
        "2x1 acumulado en tu ChequeAhorro (Club Carrefour)",
    ],
)
def test_legacy_card_balance_never_reduces_the_amount_due_or_promises_savings(world, label):
    milk = _carrefour_milk(world, "1.20")
    _offer(
        world,
        milk,
        world.ids["z3"],
        "second_unit",
        percent=Decimal(100),
        requires_loyalty=True,
        label=label,
    )
    items = [item("leche", product_id=milk, accept="exact", quantity="2")]
    for cards in ([], ["carrefour"]):
        body = world.client.post(
            "/api/recommendations", json=payload(items, loyalty_chains=cards)
        ).json()
        assert body["total_cost"] == "2.40"
        assert not body["card_savings"]
        assert body["stores"][0]["lines"][0]["offer"] is None


def test_a_card_price_applies_only_with_the_card_and_is_hinted_without_it(world):
    # The Carrefour milk costs 1,20 € to everyone and 0,40 € with the card.
    milk = _carrefour_milk(world, "1.20")
    _offer(
        world,
        milk,
        world.ids["z3"],
        "loyalty_price",
        promo_price=Decimal("0.40"),
        requires_loyalty=True,
        label="Tarjeta Carrefour",
    )
    world.connection.execute(
        text(
            "update price_current set last_seen_at = '2026-11-09 07:00+00' "
            "where chain_product_id = :milk"
        ),
        {"milk": milk},
    )
    milk_line = [item("leche semidesnatada", "leche", "1", "ud")]

    without = world.client.post(
        "/api/recommendations", json=payload(milk_line, priority_mode="savings")
    ).json()
    assert ([s["chain"] for s in without["stores"]], without["total_cost"]) == (
        ["Mercadona"],
        "0.95",
    )
    assert without["card_savings"] == [
        {
            "chain": "carrefour",
            "program": "Club Carrefour",
            "savings": "0.55",
            "price_seen_at": "2026-11-09T07:00:00Z",
        }
    ]

    with_card = world.client.post(
        "/api/recommendations",
        json=payload(milk_line, priority_mode="savings", loyalty_chains=["carrefour"]),
    ).json()
    assert ([s["chain"] for s in with_card["stores"]], with_card["total_cost"]) == (
        ["Carrefour"],
        "0.40",
    )
    line = with_card["stores"][0]["lines"][0]
    assert (line["offer_kind"], line["offer"]) == ("loyalty_price", "Tarjeta Carrefour")
    assert with_card["card_savings"] == []


def test_a_multi_buy_that_needs_no_card_applies_to_everyone(world):
    milk = product_row(world, "L1")
    _offer(world, milk["id"], world.ids["z1"], "second_unit", percent=Decimal("50"))

    body = world.client.post(
        "/api/recommendations", json=payload([item("leche semidesnatada", "leche", "2", "ud")])
    ).json()

    line = body["stores"][0]["lines"][0]
    # Two packs at 0,95 €, the second at half price.
    assert (line["packs"], line["cost"], line["offer_kind"]) == (2, "1.43", "second_unit")
    assert body["card_savings"] == []


def test_a_trial_is_answered_but_not_stored(world):
    def stored() -> int:
        return world.connection.execute(text("select count(*) from recommendation")).scalar_one()

    request = payload([item("leche semidesnatada", "leche", "1", "ud")])
    before = stored()

    trial = world.client.post(
        "/api/recommendations", json=request, headers={"X-Smart-Basket-Trial": "true"}
    )
    assert trial.status_code == 200
    assert trial.json()["stores"]
    assert stored() == before

    world.client.post("/api/recommendations", json=request)
    assert stored() == before + 1


def test_an_announced_offer_says_what_waiting_saves(world):
    # Today is 13 November; the Carrefour milk goes from 1,20 € to 0,40 € on the 16th.
    milk = _carrefour_milk(world, "1.20")
    offer = {"promo_price": Decimal("0.40"), "start": "2026-11-16", "end": "2026-11-23"}
    _offer(world, milk, world.ids["z3"], "promo_price", **offer)
    request = payload([item("leche semidesnatada", "leche", "1", "ud")], priority_mode="savings")

    body = world.client.post("/api/recommendations", json=request).json()

    assert body["total_cost"] == "0.95"
    assert (body["wait"]["starts_on"], body["wait"]["total_cost"], body["wait"]["savings"]) == (
        "2026-11-16",
        "0.40",
        "0.55",
    )
    (waited,) = body["wait"]["items"]
    assert (waited["product_id"], waited["chain"], waited["price"], waited["ends_on"]) == (
        milk,
        "Carrefour",
        "0.40",
        "2026-11-22",
    )


@pytest.mark.parametrize(
    "offer",
    [
        pytest.param({"start": "2026-11-23"}, id="too far away"),
        pytest.param({"promo_price": Decimal("0.60")}, id="saves too little"),
        pytest.param({"kind": "loyalty_price", "requires_loyalty": True}, id="needs a card"),
    ],
)
def test_waiting_is_not_suggested_when_it_does_not_pay(world, offer):
    milk = _carrefour_milk(world, "1.20")
    values = {"promo_price": Decimal("0.40"), "start": "2026-11-16", "end": None, **offer}
    _offer(world, milk, world.ids["z3"], values.pop("kind", "promo_price"), **values)
    request = payload([item("leche semidesnatada", "leche", "1", "ud")], priority_mode="savings")

    assert world.client.post("/api/recommendations", json=request).json()["wait"] is None


@pytest.mark.parametrize("ends", ["2026-11-14", "2026-11-16", "2026-11-18"])
def test_waiting_is_not_suggested_past_the_end_of_an_offer_in_the_new_plan(world, ends):
    # The yogurt of both days is on offer today, and that offer is over by the 18th, when the
    # milk gets cheaper: nobody knows what the yogurt will cost then.
    _offer(
        world,
        _carrefour_milk(world, "1.20"),
        world.ids["z3"],
        "promo_price",
        promo_price=Decimal("0.40"),
        start="2026-11-18",
    )
    request = payload(
        [
            item("leche semidesnatada", "leche", "1", "ud"),
            item("yogur natural", "yogur", "4", "ud"),
        ],
        priority_mode="savings",
    )
    before = world.client.post("/api/recommendations", json=request).json()
    assert before["wait"]["starts_on"] == "2026-11-18"

    _offer(
        world,
        product_row(world, "Y1")["id"],
        world.ids["z1"],
        "promo_price",
        promo_price=Decimal("1.20"),
        applied_in_price=True,
        end=ends,
    )
    assert world.client.post("/api/recommendations", json=request).json()["wait"] is None


def test_an_announced_price_is_known_even_when_todays_price_is_an_offer_too(world):
    # Two offers in a row on the same milk: what it costs from the 18th is published.
    milk = _carrefour_milk(world, "1.20")
    on_shelf = {"promo_price": Decimal("1.20"), "applied_in_price": True, "end": "2026-11-18"}
    _offer(world, milk, world.ids["z3"], "promo_price", **on_shelf)
    _offer(
        world,
        milk,
        world.ids["z3"],
        "promo_price",
        promo_price=Decimal("0.40"),
        start="2026-11-18",
    )
    request = payload([item("leche semidesnatada", "leche", "1", "ud")], priority_mode="savings")

    wait = world.client.post("/api/recommendations", json=request).json()["wait"]
    assert (wait["starts_on"], wait["total_cost"]) == ("2026-11-18", "0.40")


def test_a_day_whose_prices_are_not_known_does_not_hide_an_earlier_one(world):
    # The yogurt is on offer until the 17th: the 18th, with a cheaper milk, is unknown, but
    # the plan of the 16th buys everything at published prices.
    milk = _carrefour_milk(world, "1.20")
    for start, end, price in (
        ("2026-11-16", "2026-11-18", "0.40"),
        ("2026-11-18", None, "0.30"),
    ):
        _offer(
            world,
            milk,
            world.ids["z3"],
            "promo_price",
            promo_price=Decimal(price),
            start=start,
            end=end,
        )
    _offer(
        world,
        product_row(world, "Y1")["id"],
        world.ids["z1"],
        "promo_price",
        promo_price=Decimal("1.20"),
        applied_in_price=True,
        end="2026-11-18",
    )
    request = payload(
        [
            item("leche semidesnatada", "leche", "1", "ud"),
            item("yogur natural", "yogur", "4", "ud"),
        ],
        priority_mode="savings",
    )

    wait = world.client.post("/api/recommendations", json=request).json()["wait"]
    assert (wait["starts_on"], wait["total_cost"]) == ("2026-11-16", "1.60")
    assert [found["price"] for found in wait["items"]] == ["0.40"]


@pytest.mark.parametrize(("grams", "cost"), [("2000", "8.00"), ("500", "2.00"), ("1000", "4.00")])
def test_the_card_price_of_a_weighed_product_is_per_kilo(world, grams, cost):
    # Minced pork at the counter: 6 €/kg, 4 €/kg with the card.
    chain_category = world.connection.execute(
        text("select id from chain_category where category_id = :carne"),
        {"carne": world.ids["carne"]},
    ).scalar_one()
    pork = _chain_product(
        world.connection,
        world.ids,
        chain_category,
        "CA4",
        "Carne picada de cerdo el kilo",
        "1",
        "kg",
        1,
        "6.00",
        "6.00",
        canonical_category=world.ids["carne"],
    )
    _offer(
        world,
        pork,
        world.ids["z1"],
        "loyalty_price",
        promo_price=Decimal("4.00"),
        requires_loyalty=True,
    )
    lines = [item("carne picada de cerdo el kilo", "carne", grams, "g")]

    body = world.client.post(
        "/api/recommendations",
        json=payload(lines, priority_mode="savings", loyalty_chains=["mercadona"]),
    ).json()

    line = body["stores"][0]["lines"][0]
    assert line["product_name"] == "Carne picada de cerdo el kilo"
    assert (line["cost"], line["offer_kind"]) == (cost, "loyalty_price")
