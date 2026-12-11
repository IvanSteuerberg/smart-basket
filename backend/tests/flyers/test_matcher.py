"""Matching a flyer offer to a chain's products: sizes, brands, candidates and the guards."""

import json
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any

import pytest

from smart_basket.flyers.matcher import (
    ShopProduct,
    Size,
    brand_in_name,
    candidates,
    choose,
    guard,
    is_own_brand,
    parse_size,
    parse_sizes,
    sizes_agree,
)
from smart_basket.flyers.reader import FlyerOffer


def offer(**fields: Any) -> FlyerOffer:
    raw: dict[str, Any] = {
        "product": "Producto",
        "brand": None,
        "own_brand": False,
        "size": None,
        "options": [{"variant": None, "price": 1.0, "regular_price": None}],
        "price_per": "unit",
        "unit_price": None,
        "covers_range": False,
        "mechanic": "price",
        "buy_n": 0,
        "pay_m": 0,
        "percent": None,
        "unit_index": 0,
        "card_price": None,
        "multi_price": None,
        "requires_card": False,
        "label": None,
    }
    raw.update(fields)
    return FlyerOffer.from_reading(raw)


def product(
    pid: int,
    name: str,
    price: str,
    quantity: str | None = None,
    unit: str | None = None,
    pack: int = 1,
) -> ShopProduct:
    return ShopProduct(
        id=pid,
        name=name,
        price=D(price),
        base_quantity=D(quantity) if quantity else None,
        base_unit=unit,
        pack_count=pack,
    )


@pytest.mark.parametrize(
    ("text", "size"),
    [
        ("6 ud. x 100 g", Size(6, D("0.1"), D("0.1"))),
        ("2 ud. x 2 L", Size(2, D(2), D(2))),
        ("12 ud. x 33 cl", Size(12, D("0.33"), D("0.33"))),
        ("De 150 g a 190 g", Size(1, D("0.15"), D("0.19"))),
        ("Pieza de 7,5 kg a 8,5 kg aprox.", Size(1, D("7.5"), D("8.5"))),
        ("Pieza 7,75 kg a 8,25 kg aprox.", Size(1, D("7.75"), D("8.25"))),
        ("Jamón ibérico 7,75 - 8,25 kg.", Size(1, D("7.75"), D("8.25"))),
        ("Pack 2 - 500 g", Size(1, D("0.5"), D("0.5"))),
        ("Malla 1,5 kg", Size(1, D("1.5"), D("1.5"))),
        ("Atún claro pack 3 uds., 52 g.", Size(3, D("0.052"), D("0.052"))),
        ("Cervezas pack de 6 botellas de 25 cl.", Size(6, D("0.25"), D("0.25"))),
        ("430 ml", Size(1, D("0.43"), D("0.43"))),
        ("100 g, Pack 4 unidades", Size(4, D("0.1"), D("0.1"))),
        ("80 g. Pack 2 unidades", Size(2, D("0.08"), D("0.08"))),
        ("90 g, pack de 4", Size(4, D("0.09"), D("0.09"))),
        ("El kg", None),
        ("20 ud.", None),
        (None, None),
    ],
)
def test_sizes_are_read_from_flyers_and_product_names(text: str | None, size: Size | None) -> None:
    assert parse_size(text) == size


def test_a_pack_of_two_is_not_one_bottle_but_a_pack_stored_as_its_total_is() -> None:
    two_bottles = Size(2, D(2), D(2))

    assert not sizes_agree(two_bottles, Size(1, D(2), D(2)))
    assert sizes_agree(two_bottles, Size(2, D(2), D(2)))
    assert sizes_agree(two_bottles, Size(1, D(4), D(4)))


def test_sizes_printed_as_alternatives_are_each_read() -> None:
    assert parse_sizes("8 ud. x 20 g o 12 ud. x 18 g") == [
        Size(8, D("0.02"), D("0.02")),
        Size(12, D("0.018"), D("0.018")),
    ]
    assert parse_sizes("Turrón duro o blando 250 g") == [Size(1, D("0.25"), D("0.25"))]
    assert parse_sizes(None) == []


def test_a_product_in_any_printed_alternative_size_passes_the_size_guard() -> None:
    portions = offer(
        product="Porciones MARCA",
        brand="MARCA",
        size="8 ud. x 20 g o 12 ud. x 18 g",
        options=[{"variant": None, "price": 2.99, "regular_price": None}],
    )
    twelve = product(1, "MARCA Quesos en porciones 12 x 18g.", "3.40", "0.018", "kg", 12)
    six = product(2, "MARCA Quesos en porciones 6 x 18g.", "1.90", "0.018", "kg", 6)

    assert guard("alcampo", portions, portions.options[0], twelve) is None
    assert guard("alcampo", portions, portions.options[0], six) == "size differs"


def test_a_printed_range_takes_sizes_inside_it_only() -> None:
    piece = Size(1, D("7.5"), D("8.5"))

    assert sizes_agree(piece, Size(1, D(8), D(8)))
    assert not sizes_agree(piece, Size(1, D(7), D(7)))


def test_brands_match_in_the_name_whatever_the_spacing_or_order() -> None:
    assert brand_in_name("FINCA CASANUEVA", "FINCA CASA NUEVA Aceite de oliva 5 l.")
    assert brand_in_name("LA MASÍA o LA ESPAÑOLA", "LA ESPAÑOLA Aceite de oliva suave 1 l.")
    assert brand_in_name("Clásica MAHOU", "MAHOU CLASICA Cervezas pack de 6")
    assert brand_in_name("COCA-COLA", "Refresco de cola Coca Cola botella 2 l.")
    assert not brand_in_name("DELAVIUDA", "VALOR Bombones surtidos 200 g.")


def test_the_chains_own_brands_are_known_by_name() -> None:
    assert is_own_brand("alcampo", "PRODUCTO ALCAMPO Tableta de chocolate negro 72 %")
    assert is_own_brand("alcampo", "AUCHAN Tarrina de helado 850 ml")
    assert is_own_brand("carrefour", "Galletas de barquillo Carrefour 210 g.")
    assert not is_own_brand("alcampo", "CLAVILEÑO Chocolate negro 85% 100 g.")


def test_the_candidates_of_an_own_brand_offer_start_with_the_chains_products() -> None:
    products = [
        product(1, "CLAVILEÑO Chocolate negro 85% 100 g.", "2.51", "0.1", "kg"),
        product(2, "VALOR Chocolate negro 85%, sin azúcares añadidos 100 g.", "3.39", "0.1", "kg"),
        product(
            3, "PRODUCTO ALCAMPO Chocolate negro 85 % cacao tableta 100 g.", "1.49", "0.1", "kg"
        ),
        product(4, "PRODUCTO ALCAMPO Leche entera 1 l.", "0.89", "1", "l"),
    ]
    found = candidates(
        offer(product="Chocolate negro 72% u 85%", own_brand=True, size="100 g"),
        "alcampo",
        products,
    )

    assert found[0].id == 3


@pytest.mark.parametrize(
    ("fields", "shop", "reason"),
    [
        (
            {"brand": "DELAVIUDA", "size": "250 g"},
            product(1, "VALOR Turrón de chocolate 250 g.", "3.00", "0.25", "kg"),
            "brand not in the name",
        ),
        (
            {"brand": "Producto Alcampo", "own_brand": True, "size": "100 g"},
            product(1, "VALOR Chocolate negro 100 g.", "1.00", "0.1", "kg"),
            "not the chain's own brand",
        ),
        (
            {"brand": "LUENGO", "size": "400 g"},
            product(1, "LUENGO Garbanzo cocido frasco 200 g.", "1.00", "0.2", "kg"),
            "size differs",
        ),
        (
            {
                "brand": "GRANJA",
                "size": "El kg",
                "price_per": "kg",
                "options": [{"variant": "Mollar", "price": 2.29, "regular_price": None}],
            },
            product(1, "GRANJA Granada al peso.", "1.15", "1", "kg"),
            "price does not fit",
        ),
    ],
)
def test_the_guards_reject_what_the_flyer_rules_out(
    fields: dict[str, Any], shop: ShopProduct, reason: str
) -> None:
    found = offer(**fields)

    assert guard("alcampo", found, found.options[0], shop) == reason


def test_the_guards_let_a_product_that_is_the_offer_through() -> None:
    found = offer(
        brand="CALVO",
        size="3 ud. x 52 g",
        options=[{"variant": None, "price": 1.99, "regular_price": None}],
    )
    # The shop stored one can of 52 g, but its name says it is a pack of three.
    shop = product(
        1, "CALVO Atún claro aceite de girasol pack 3 uds., 52 g.", "3.33", "0.052", "kg"
    )

    assert guard("alcampo", found, found.options[0], shop) is None


class FakeClient:
    """An Anthropic client whose answer is fixed; it records the request."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.requests: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> SimpleNamespace:
        self.requests.append(request)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(self.answer))],
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            stop_reason="end_turn",
        )


def test_the_models_choice_goes_through_the_guards_with_its_option() -> None:
    found = offer(
        product="Leche PASCUAL",
        brand="PASCUAL",
        size="1 L",
        options=[
            {"variant": "Entera", "price": 1.22, "regular_price": None},
            {"variant": "Desnatada", "price": 1.08, "regular_price": None},
        ],
    )
    shop = [
        product(10, "PASCUAL Leche entera de vaca 1 l.", "1.22", "1", "l"),
        product(11, "PASCUAL Leche desnatada 1 l.", "1.08", "1", "l"),
        product(12, "PULEVA Leche entera 1 l.", "1.10", "1", "l"),
    ]
    client = FakeClient(
        {
            "matches": [{"id": 10, "option": 0}, {"id": 11, "option": 1}, {"id": 12, "option": 0}],
            "reason": "las dos variantes",
        }
    )

    chosen, rejected, reason = choose(
        client, "claude-haiku-5-5", "alcampo", found, shop, effort="high"
    )

    assert [(c.product.id, c.index) for c in chosen] == [(10, 0), (11, 1)]
    assert rejected == ["12: brand not in the name"]
    assert reason == "las dos variantes"
    assert client.requests[0]["thinking"] == {"type": "adaptive"}
    assert client.requests[0]["output_config"]["effort"] == "high"


def test_a_choice_outside_the_candidates_or_the_options_is_not_trusted() -> None:
    found = offer(brand="PASCUAL", size="1 L")
    shop = [product(10, "PASCUAL Leche entera 1 l.", "1.00", "1", "l")]
    client = FakeClient(
        {"matches": [{"id": 99, "option": 0}, {"id": 10, "option": 7}], "reason": ""}
    )

    chosen, _, _ = choose(client, "claude-haiku-5-5", "alcampo", found, shop, effort="high")

    assert [(c.product.id, c.index) for c in chosen] == [(10, 0)]


def test_no_candidates_asks_no_model() -> None:
    client = FakeClient({"matches": [], "reason": ""})

    assert choose(client, "m", "alcampo", offer(), [], effort="high") == ([], [], "no candidates")
    assert client.requests == []
