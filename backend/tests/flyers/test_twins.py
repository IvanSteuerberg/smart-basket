"""A flyer offer the chain's shop lacks, matched to the same item in other chains' products.

Synthetic offers include the two Carrefour Extra range titles used for regression checks.
"""

import json
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any

import pytest

from smart_basket.flyers.reader import FlyerOffer
from smart_basket.flyers.service import GIFT_SET, flyer_product_name
from smart_basket.flyers.twins import (
    Measure,
    Twin,
    canonical_variety_name,
    choose_twins,
    groups,
    offer_measure,
    parse_count,
    wants_twin,
)
from smart_basket.ingestion.sizes import product_measures


def offer(**fields: Any) -> FlyerOffer:
    raw: dict[str, Any] = {
        "product": "Detergente líquido LIMPIO",
        "brand": "LIMPIO",
        "size": "40 lavados",
        "options": [{"variant": None, "price": 4.99, "regular_price": None}],
        "price_per": "unit",
        "mechanic": "price",
    }
    raw.update(fields)
    return FlyerOffer.from_reading(raw)


@pytest.mark.parametrize(
    ("product", "variant", "size", "short"),
    [
        (
            "Empanada cochinita pibil o carne al pastor Carrefour Extra",
            "Cochinita pibil o carne al pastor",
            "160 g",
            "Empanada cochinita pibil Carrefour Extra",
        ),
        (
            "Chocolate blanco con galleta al cacao o coco y limón Carrefour Extra",
            "Con galleta al cacao o coco y limón",
            "120 g",
            "Chocolate blanco con galleta Carrefour Extra",
        ),
    ],
)
def test_shared_carrefour_title_only_for_one_choice(
    product: str, variant: str, size: str, short: str
) -> None:
    item = offer(
        product=product,
        brand="Carrefour Extra",
        own_brand=True,
        size=size,
        covers_range=True,
        options=[{"variant": variant, "price": 2.49}],
    )
    assert flyer_product_name(item, 0, short, single_choice=True) == f"{product} {size}"
    assert flyer_product_name(item, 0, short) == f"{short} {size}"


def twin(id_: int, name: str, canonical: int, price: str, q: str, unit: str, pack: int = 1) -> Twin:
    return Twin(id_, "otra", name, canonical, D(price), D(q), unit, pack)


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("40 lavados", 40),
        ("30 + 30 dosis", 60),
        ("Papel higiénico 12 rollos", 12),
        ("30 ud.", 30),
        ("Variedades, 56 lavados", 56),
        ("Gel, 40 dosis o cápsulas, 33 dosis", None),
        ("650 ml", None),
        (None, None),
    ],
)
def test_counts_of_washes_doses_rolls_and_units(text: str | None, count: int | None) -> None:
    assert parse_count(text) == count


def test_the_measure_comes_from_the_option_the_size_or_the_name() -> None:
    assert offer_measure(offer(), offer().options[0]) == Measure("ud", D(40))
    gel = offer(product="Gel de baño LIMPIO", size="650 ml")
    assert offer_measure(gel, gel.options[0]) == Measure("l", D("0.65"))
    cans = offer(product="Comida para gato LIMPIO", size="12 ud. x 85 g")
    assert offer_measure(cans, cans.options[0]) == Measure("kg", D("0.085"), 12)
    # A pack whose printed price per kilo says its weight is the whole pack's.
    gildas = offer(
        product="Gilda LIMPIO",
        size="6 ud., 100 g",
        unit_price=29.90,
        options=[{"variant": None, "price": 2.99, "regular_price": None}],
    )
    assert offer_measure(gildas, gildas.options[0]) == Measure("kg", D("0.1"))
    assert offer_measure(offer(size=None, product="Estuche LIMPIO"), offer().options[0]) is None


@pytest.mark.parametrize(
    ("name", "size"),
    [
        (
            "Caja 2 botellas D.O.Ca. Rioja VIÑA + 2 botellas FINCA Tintos Reserva 75 cl",
            "Caja 2 botellas + 2 botellas 75cl",
        ),
        (
            "Caja 2 botellas D.O. TINTO + 2 botellas BODEGA Tinto 16 meses / Tinto 15 meses 75 cl",
            "75 cl",
        ),
    ],
)
def test_one_case_of_two_pairs_of_bottles(name: str, size: str) -> None:
    case = offer(product=name, size=size, brand=None)
    measure = offer_measure(case, case.options[0])
    assert measure == Measure("l", D("0.75"), 4)
    assert product_measures(
        measure.quantity, measure.unit, measure.pack_count, flyer_product_name(case, 0)
    ) == {"l": D(3), "ud": D(4)}


@pytest.mark.parametrize(
    ("product", "mechanic"),
    [
        ("Caja 2 botellas A 50 cl + 2 botellas B 75 cl", "price"),
        ("Caja 2 botellas A + 2 botellas B + copa 75 cl", "price"),
        ("Caja 2 botellas A + 2 botellas B gratis 75 cl", "price"),
        ("Caja 2 botellas A + 2 botellas B 75 cl", "nxm"),
        ("Caja 2 botellas A + 2 botellas B 75 cl", "nth_unit"),
        ("2 botellas A + 2 botellas B 75 cl", "price"),
    ],
)
def test_other_plus_signs_do_not_override_the_printed_size(product: str, mechanic: str) -> None:
    item = offer(product=product, size="75 cl", mechanic=mechanic)
    assert offer_measure(item, item.options[0]) == Measure("l", D("0.75"))


@pytest.mark.parametrize(
    ("size", "count", "price", "rate", "expected"),
    [
        ("90 g", 4, 8.99, 24.97, Measure("kg", D("0.090"), 4)),
        ("400 g", 2, 3.49, 8.73, Measure("kg", D("0.400"))),
        ("90 g", 4, 8.99, None, Measure("ud", D(4))),
        ("400 g", 2, 3.49, 7.99, Measure("ud", D(2))),
        ("400 g o 300 g", 2, 3.49, 8.73, Measure("ud", D(2))),
    ],
)
def test_variant_count_needs_a_unique_printed_kilo_rate(size, count, price, rate, expected):
    item = offer(
        product="Plato preparado",
        size=size,
        unit_price=rate,
        options=[{"variant": f"Pack {count} unidades", "price": price}],
    )
    measure = offer_measure(item, item.options[0])
    assert measure == expected
    if measure.unit == "kg":
        assert product_measures(
            measure.quantity, measure.unit, measure.pack_count, flyer_product_name(item, 0)
        ) == {"kg": measure.total, "ud": D(count)}


def test_a_conflicting_rate_alone_does_not_invent_a_pack() -> None:
    item = offer(product="Lasaña", size="250 g", unit_price=8.90, options=[{"price": 4.45}])
    assert offer_measure(item, item.options[0]) == Measure("kg", D("0.25"))


def test_a_twin_is_wanted_for_an_item_by_the_unit_with_its_size_or_a_fresh_one_by_the_kilo() -> (
    None
):
    assert wants_twin(offer())
    assert wants_twin(offer(own_brand=True))
    assert wants_twin(offer(brand=None))
    assert wants_twin(offer(brand=None, product="Berenjena", price_per="kg", size="El kg"))
    assert not wants_twin(offer(price_per="kg", size="el kg"))
    assert not wants_twin(offer(price_per="100g", brand=None))
    assert not wants_twin(offer(size=None, product="Estuche LIMPIO"))


class FakeClient:
    def __init__(self, matches: list[dict[str, int]]) -> None:
        self.matches = matches
        self.prompts: list[str] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> SimpleNamespace:
        self.prompts.append(request["messages"][0]["content"])
        answer = {"matches": self.matches, "reason": "misma ficha"}
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(answer))],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            stop_reason="end_turn",
        )


TWINS = [
    twin(10, "Detergente LIMPIO gel 40 lavados", 100, "9.50", "40", "ud"),
    twin(11, "LIMPIO Detergente gel azul 40 dosis", 100, "10.50", "40", "ud"),
    twin(12, "Detergente LIMPIO gel 20 lavados", 200, "5.20", "20", "ud"),
    twin(13, "Lavavajillas LIMPIO 30+30 pastillas", 300, "14.00", "30", "ud"),
    twin(14, "Detergente OTRO 40 lavados", 400, "6.00", "40", "ud"),
]


def test_the_brands_canonicals_go_to_the_model_with_their_products() -> None:
    found = groups(offer(), TWINS)

    assert {canonical for canonical, _ in found} == {100, 200, 300}
    assert [t.id for t in dict(found)[100]] == [10, 11]


def test_the_model_s_canonical_is_kept_when_its_size_and_price_fit() -> None:
    client = FakeClient([{"canonical": 100, "option": 0}])

    chosen, rejected, _ = choose_twins(client, "m", offer(), groups(offer(), TWINS), effort="high")

    assert rejected == []
    assert [(c.canonical_id, c.index, c.measure, c.price) for c in chosen] == [
        (100, 0, Measure("ud", D(40)), D("4.99"))
    ]
    assert "ficha 100" in client.prompts[0]


@pytest.mark.parametrize(
    ("chosen_offer", "canonical", "reason"),
    [
        (
            offer(options=[{"variant": None, "price": 1.99, "regular_price": None}]),
            200,
            "price per unit",
        ),
        (offer(size="2 kg"), 100, "no twin measured alike"),
        (offer(options=[{"variant": None, "price": 2.50, "regular_price": None}]), 100, "price"),
        (offer(options=[{"variant": None, "price": 19.99, "regular_price": None}]), 100, "price"),
        (
            offer(options=[{"variant": "Club Alcampo 20%", "price": 3.99, "regular_price": None}]),
            100,
            "card price",
        ),
    ],
    ids=["other-size-too-cheap", "other-measure", "price-too-low", "price-too-high", "card-option"],
)
def test_the_guards_drop_a_canonical_whatever_the_model_said(
    chosen_offer: FlyerOffer, canonical: int, reason: str
) -> None:
    client = FakeClient([{"canonical": canonical, "option": 0}])

    chosen, rejected, _ = choose_twins(
        client, "m", chosen_offer, groups(chosen_offer, TWINS), effort="high"
    )

    assert chosen == []
    assert len(rejected) == 1
    assert reason in rejected[0]


def test_a_twin_of_another_size_checks_the_price_per_wash() -> None:
    client = FakeClient([{"canonical": 200, "option": 0}])

    chosen, rejected, _ = choose_twins(client, "m", offer(), groups(offer(), TWINS), effort="high")

    # 4.99 € for 40 washes against 5.20 € for 20: 0.12 € a wash against 0.26 €.
    assert rejected == []
    assert [(c.canonical_id, c.measure, c.twin_id) for c in chosen] == [
        (200, Measure("ud", D(40)), 12)
    ]


def test_doses_printed_as_two_packs_count_as_their_sum() -> None:
    tablets = offer(
        product="Lavavajillas a máquina LIMPIO",
        size="30 + 30 dosis",
        options=[{"variant": None, "price": 7.49, "regular_price": None}],
    )
    client = FakeClient([{"canonical": 300, "option": 0}])

    chosen, rejected, _ = choose_twins(client, "m", tablets, groups(tablets, TWINS), effort="high")

    assert rejected == []
    assert [c.measure for c in chosen] == [Measure("ud", D(60))]


def test_no_canonical_of_the_brand_asks_nothing() -> None:
    client = FakeClient([])

    chosen, rejected, reason = choose_twins(
        client, "m", offer(brand="NINGUNA"), groups(offer(brand="NINGUNA"), TWINS), effort="high"
    )

    assert (chosen, rejected, client.prompts) == ([], [], [])
    assert reason == "no twins in other chains"


def own(id_: int, name: str, canonical: int, price: str, q: str, unit: str) -> Twin:
    return Twin(id_, "esta", name, canonical, D(price), D(q), unit, 1, own=True)


def test_the_chain_s_own_products_of_a_canonical_go_to_the_model_beside_the_twins() -> None:
    mine = [own(50, "MARCA LIMPIA detergente 40 lavados", 100, "9.90", "40", "ud")]

    found = groups(offer(), TWINS + mine)

    assert [t.id for t in dict(found)[100]] == [10, 11, 50]
    client = FakeClient([])
    choose_twins(client, "m", offer(), found, effort="high")
    assert "ESTA CADENA (producto 50)" in client.prompts[0]


def test_an_item_the_chain_sells_under_another_name_takes_the_offer_itself() -> None:
    mine = [own(50, "MARCA LIMPIA detergente 40 lavados", 100, "9.90", "40", "ud")]
    client = FakeClient([{"canonical": 100, "option": 0, "producto_propio": 50}])

    chosen, rejected, _ = choose_twins(
        client, "m", offer(), groups(offer(), TWINS + mine), effort="high"
    )

    assert rejected == []
    assert [(c.canonical_id, c.own_product_id) for c in chosen] == [(100, 50)]


def test_an_own_product_of_another_size_does_not_take_the_offer_and_the_twins_decide() -> None:
    mine = [own(51, "MARCA LIMPIA detergente 20 lavados", 100, "5.10", "20", "ud")]
    client = FakeClient([{"canonical": 100, "option": 0, "producto_propio": 51}])

    chosen, rejected, _ = choose_twins(
        client, "m", offer(), groups(offer(), TWINS + mine), effort="high"
    )

    assert "own product 51 size differs" in rejected[0]
    assert [(c.canonical_id, c.own_product_id, c.twin_id) for c in chosen] == [(100, None, 10)]


def test_an_own_product_of_the_printed_size_takes_the_offer_without_a_twin_of_that_size() -> None:
    mine = [own(53, "MARCA LIMPIA detergente 20 lavados", 200, "4.10", "20", "ud")]
    twenty = offer(
        size="20 lavados", options=[{"variant": None, "price": 3.49, "regular_price": None}]
    )
    others = [twin(15, "Detergente LIMPIO gel 30 lavados", 200, "6.90", "30", "ud")]
    client = FakeClient([{"canonical": 200, "option": 0, "producto_propio": 53}])

    chosen, rejected, _ = choose_twins(
        client, "m", twenty, groups(twenty, others + mine), effort="high"
    )

    assert rejected == []
    assert [(c.canonical_id, c.own_product_id) for c in chosen] == [(200, 53)]


def test_alternative_sizes_for_one_price_give_no_measure() -> None:
    either = offer(size="8 ud. x 20 g o 12 ud. x 18 g")

    assert offer_measure(either, either.options[0]) is None


def test_own_products_alone_do_not_make_a_twin() -> None:
    mine = [own(52, "Detergente LIMPIO gel 40 lavados", 500, "9.90", "40", "ud")]

    assert 500 not in dict(groups(offer(), TWINS + mine))


FRESH = [
    Twin(
        20, "otra", "Berenjena al peso", 700, D("2.20"), D(1), "kg", 1, canonical_name="Berenjena"
    ),
    Twin(21, "otra2", "Berenjena", 700, D("2.60"), D(1), "kg", 1, canonical_name="Berenjena"),
    Twin(
        22,
        "otra",
        "Berenjenas rellenas de carne",
        701,
        D("4.50"),
        D("0.4"),
        "kg",
        1,
        canonical_name="Berenjenas rellenas",
    ),
    Twin(23, "otra", "Zumo de naranja 1 l", 702, D("1.20"), D(1), "l", 1, canonical_name="Zumo"),
]


def berenjena(price: float) -> FlyerOffer:
    return offer(
        product="Berenjena",
        brand=None,
        size="El kg",
        price_per="kg",
        options=[{"variant": None, "price": price, "regular_price": None}],
    )


def test_a_fresh_item_without_a_brand_finds_its_canonicals_by_name() -> None:
    found = dict(groups(berenjena(1.99), FRESH))

    assert set(found) == {700, 701}
    assert 702 not in found


def test_a_fresh_item_by_the_kilo_is_one_kilo_checked_by_the_price_per_kilo() -> None:
    client = FakeClient([{"canonical": 700, "option": 0}])

    chosen, rejected, _ = choose_twins(
        client, "m", berenjena(1.99), groups(berenjena(1.99), FRESH), effort="high"
    )

    assert rejected == []
    assert [(c.canonical_id, c.measure, c.price) for c in chosen] == [
        (700, Measure("kg", D(1)), D("1.99"))
    ]
    assert "ficha 700 «Berenjena»" in client.prompts[0]


def test_a_fresh_item_far_below_its_twins_per_kilo_is_refused() -> None:
    client = FakeClient([{"canonical": 700, "option": 0}])

    chosen, rejected, _ = choose_twins(
        client, "m", berenjena(0.49), groups(berenjena(0.49), FRESH), effort="high"
    )

    assert chosen == []
    assert "price does not fit" in rejected[0]


def test_a_brand_priced_by_the_kilo_gets_no_twin() -> None:
    cheese = offer(product="Queso viejo MARCA", brand="MARCA", size=None, price_per="kg")

    assert not wants_twin(cheese)


@pytest.mark.parametrize(
    ("fields", "name"),
    [
        (
            {"product": "Berenjena", "brand": None, "size": "El kg", "price_per": "kg"},
            "Berenjena al peso",
        ),
        (
            {
                "product": "Chuletas de lomo",
                "brand": None,
                "size": "Mostrador, el kg",
                "price_per": "kg",
            },
            "Chuletas de lomo Mostrador al peso",
        ),
        ({}, "Detergente líquido LIMPIO 40 lavados"),
        (
            {
                "product": "Pack 3 botellas Rioja EL COTO Tinto Crianza 18,7 cl",
                "brand": "EL COTO",
                "size": "3 botellas 18,7 cl",
            },
            "Pack 3 botellas Rioja EL COTO Tinto Crianza 18,7 cl",
        ),
        (
            {
                "product": "Saquitos de marisco MARCA",
                "brand": "MARCA",
                "size": "150 g (1) o 200 g (2)",
                "options": [
                    {
                        "variant": "Saquitos de marisco 150 g (1)",
                        "price": 3.65,
                        "regular_price": None,
                    }
                ],
            },
            "Saquitos de marisco MARCA 150 g (1)",
        ),
    ],
)
def test_a_flyer_product_is_named_as_printed(fields: dict[str, Any], name: str) -> None:
    assert flyer_product_name(offer(**fields), 0) == name


def test_a_variety_is_named_without_the_printed_alternatives() -> None:
    huevas = offer(
        product="Huevas de lumpo MARCA",
        brand="MARCA",
        size="80 g",
        options=[{"variant": "Rojas o negras", "price": 3.75, "regular_price": None}],
    )

    assert flyer_product_name(huevas, 0, "Huevas rojas de lumpo MARCA") == (
        "Huevas rojas de lumpo MARCA 80 g"
    )


def test_a_variety_takes_its_own_option_s_size() -> None:
    saquitos = offer(
        product="Saquitos de marisco o de setas MARCA",
        brand="MARCA",
        size="150 g (1) o 200 g (2)",
        options=[
            {"variant": "Saquitos de marisco 150 g (1)", "price": 3.65, "regular_price": None},
            {"variant": "Saquitos de setas 200 g (2)", "price": 3.65, "regular_price": None},
        ],
    )

    assert flyer_product_name(saquitos, 1, "Saquitos de setas MARCA") == (
        "Saquitos de setas MARCA 200 g"
    )


def test_a_size_loses_its_price_per_kilo_and_an_option_keeps_only_its_own() -> None:
    snacks = offer(
        product="Bolitas o Palitos MARCA",
        brand="MARCA",
        size="130 g (kg 9,92€) / 75 g (kg 17,20€)",
        options=[
            {"variant": "Bolitas 130 g", "price": 1.29, "regular_price": None},
            {"variant": "Palitos 75 g", "price": 1.29, "regular_price": None},
        ],
    )
    tuna = offer(product="Atún claro MARCA", brand="MARCA", size="3 ud. x 52 g (kg 12,75€)")

    assert flyer_product_name(snacks, 1, "Palitos MARCA") == "Palitos MARCA 75 g"
    assert flyer_product_name(tuna, 0) == "Atún claro MARCA 3 ud. x 52 g"


@pytest.mark.parametrize(
    ("product", "gift"),
    [
        ("Lote Nº 3 (1 Botella Espumoso seco)", True),
        ("Cesta Estrella 1 (Vino Espumoso)", True),
        ("Estrella 2 (lote: 1 Botella Cava)", True),
        ("Estuche DORALL", True),
        ("Neceser Lima MOUSSEL", True),
        ("Huevos camperos estuche 12 ud.", False),
        ("Turrón de Alicante", False),
    ],
)
def test_gift_sets_are_told_apart_from_list_items(product: str, gift: bool) -> None:
    assert bool(GIFT_SET.search(product)) is gift


def test_an_item_without_a_brand_finds_the_canonical_named_for_it_first() -> None:
    oranges = offer(product="Naranja Navelinas y otras", brand=None, size="Malla 2 kg")
    twins = [
        Twin(
            30,
            "otra",
            "Bífidus sabor naranja y fresa",
            800,
            D("1.9"),
            D("0.5"),
            "kg",
            1,
            canonical_name="Bífidus de frutas",
        ),
        Twin(
            31,
            "otra",
            "Zumo de naranja 1 l",
            801,
            D("1.2"),
            D(1),
            "l",
            1,
            canonical_name="Zumo de naranja",
        ),
        Twin(
            32,
            "otra",
            "Naranja de mesa malla 2 kg",
            802,
            D("2.9"),
            D(2),
            "kg",
            1,
            canonical_name="Naranja de mesa",
        ),
    ]

    assert [canonical for canonical, _ in groups(oranges, twins)] == [802, 801]


def test_a_multi_buy_s_price_each_can_fit_the_twins_when_its_single_price_does_not() -> None:
    two_for_one = offer(
        size="30 + 30 dosis",
        mechanic="nxm",
        buy_n=2,
        pay_m=1,
        multi_price=7.49,
        options=[{"variant": None, "price": 14.95, "regular_price": None}],
    )
    twins = [twin(40, "LIMPIO pastillas 30+30", 900, "8.99", "30", "ud")]
    client = FakeClient([{"canonical": 900, "option": 0}])

    chosen, rejected, _ = choose_twins(
        client, "m", two_for_one, groups(two_for_one, twins), effort="high"
    )

    assert rejected == []
    assert [c.canonical_id for c in chosen] == [900]


def test_one_item_in_two_canonicals_makes_one_choice_and_varieties_take_their_names() -> None:
    pates = offer(
        product="Paté con faisán y trufa, ciervo, jabalí o perdiz MARCA",
        brand=None,
        own_brand=True,
        size="110 g",
        options=[{"variant": None, "price": 1.99, "regular_price": None}],
    )
    twins = [
        twin(50, "OTRA Paté de perdiz 110 g", 950, "2.10", "0.11", "kg"),
        twin(51, "OTRA Paté de jabalí 110 g", 951, "2.20", "0.11", "kg"),
        twin(52, "OTRA2 Paté de perdiz 100 g", 952, "1.90", "0.1", "kg"),
    ]
    client = FakeClient(
        [
            {"canonical": 950, "option": 0, "variedad": "perdiz", "nombre": "Paté de perdiz MARCA"},
            {"canonical": 951, "option": 0, "variedad": "jabalí", "nombre": "Paté de jabalí MARCA"},
            # The same partridge paté in a second canonical.
            {"canonical": 952, "option": 0, "variedad": "Perdiz", "nombre": "Paté de perdiz"},
        ]
    )

    chosen, rejected, _ = choose_twins(
        client, "m", pates, [(950, twins[:1]), (951, twins[1:2]), (952, twins[2:])], effort="high"
    )

    assert [(c.canonical_id, c.name) for c in chosen] == [
        (950, "Paté de perdiz MARCA"),
        (951, "Paté de jabalí MARCA"),
    ]
    assert rejected == ["ficha 952: same item as ficha 950"]


def test_a_variety_name_with_words_the_flyer_does_not_print_is_not_used() -> None:
    pates = offer(
        product="Paté de perdiz o jabalí MARCA",
        brand=None,
        own_brand=True,
        size="110 g",
        options=[{"variant": None, "price": 1.99, "regular_price": None}],
    )
    client = FakeClient(
        [{"canonical": 950, "option": 0, "variedad": "perdiz", "nombre": "Paté trufado de perdiz"}]
    )
    found = [(950, [twin(50, "OTRA Paté de perdiz 110 g", 950, "2.10", "0.11", "kg")])]

    (choice,), _, _ = choose_twins(client, "m", pates, found, effort="high")

    assert choice.name == ""


def test_a_plural_in_es_finds_the_canonical_named_in_the_singular() -> None:
    mussels = offer(
        product="Mejillón vivo PRODUCTO Alcampo",
        brand=None,
        own_brand=True,
        size="Bandeja 1 kg",
        price_per="kg",
        options=[{"variant": None, "price": 3.99, "regular_price": None}],
    )
    fresh = Twin(60, "otra", "Mejillón vivo", 900, D("3.50"), D(1), "kg", 1, False, "Mejillones")

    assert [canonical for canonical, _ in groups(mussels, [fresh])] == [900]


@pytest.mark.parametrize(
    ("product", "canonical", "name"),
    [
        (
            "Flan de turrón o plátano y dulce de leche MARCA",
            "Flan de dulce de leche y plátano",
            "Flan de dulce de leche y plátano",
        ),
        # A canonical that says more than the flyer prints is not used.
        ("Flan de turrón o plátano y dulce de leche MARCA", "Flan de plátano sin gluten", ""),
        # Without printed alternatives the printed name stays.
        ("Flan de plátano y dulce de leche MARCA", "Flan de dulce de leche y plátano", ""),
    ],
)
def test_an_item_printed_among_alternatives_takes_its_canonical_s_name(
    product: str, canonical: str, name: str
) -> None:
    flan = offer(product=product, brand="MARCA", size="100 g, Pack 4 unidades")

    assert canonical_variety_name(flan, flan.options[0], canonical) == name
