"""What a flyer offer read from a page becomes for one product: checks and promotion terms."""

from decimal import Decimal as D
from typing import Any

import pytest

from smart_basket.flyers.reader import (
    FlyerOffer,
    Terms,
    media_type,
    price_agrees,
    promotion_terms,
    saved_for_later,
    town_listed,
)


def offer(**fields: Any) -> FlyerOffer:
    raw: dict[str, Any] = {
        "product": "Leche PRUEBA",
        "brand": "PRUEBA",
        "own_brand": False,
        "size": "1 L",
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


def terms(
    found: FlyerOffer, shelf: str, measure: str | None = None, *, accumulates: bool = False
) -> list[Terms]:
    return promotion_terms(
        found,
        found.options[0],
        shelf_price=D(shelf),
        measure_quantity=D(measure) if measure else None,
        card_accumulates=accumulates,
    )


def agrees(found: FlyerOffer, shelf: str, measure: str | None = None) -> bool:
    return price_agrees(
        found,
        found.options[0],
        shelf_price=D(shelf),
        measure_quantity=D(measure) if measure else None,
    )


def test_a_flyer_price_below_the_shelf_is_a_promo_price() -> None:
    assert terms(
        offer(options=[{"variant": None, "price": 1.99, "regular_price": 2.49}]), "2.49"
    ) == [Terms("promo_price", promo_price=D("1.99"))]


def test_a_flyer_price_the_shelf_already_charges_makes_nothing() -> None:
    assert (
        terms(offer(options=[{"variant": None, "price": 1.49, "regular_price": None}]), "1.49")
        == []
    )


def test_a_three_for_two_keeps_the_shelf_price_and_adds_the_mechanic() -> None:
    found = offer(mechanic="nxm", buy_n=3, pay_m=2, label="3x2")

    assert terms(found, "1.00") == [Terms("nxm", buy_n=3, pay_m=2)]


def test_effective_price_cannot_be_discounted_again_or_inverted_into_a_single() -> None:
    found = offer(
        mechanic="nxm",
        buy_n=3,
        pay_m=2,
        options=[{"price": 1.50}],
        multi_price=1.50,
    )
    assert found.flyer_price(found.options[0], deferred=False) is None
    assert terms(found, "1.50") == []
    assert terms(found, "1.75") == []
    assert terms(found, "0.75") == []
    # A store that actually sells one for 2.25 independently confirms the 3x2.
    assert agrees(found, "2.25")
    assert terms(found, "2.25") == [Terms("nxm", buy_n=3, pay_m=2)]


def test_a_shelf_already_at_the_effective_price_gets_no_second_discount() -> None:
    found = offer(
        mechanic="nxm",
        buy_n=3,
        pay_m=2,
        options=[{"price": 2.25}],
        multi_price=1.50,
    )
    assert terms(found, "2.25") == [Terms("nxm", buy_n=3, pay_m=2)]
    assert terms(found, "1.50") == []
    assert terms(found, "1.49") == []
    assert terms(found, "4.00") == []


@pytest.mark.parametrize(
    ("buy", "pay", "price", "regular", "multi", "expected"),
    [
        (3, 2, 2.25, None, 1.50, "2.25"),
        (3, 2, 1.50, 2.25, 1.50, "2.25"),
        (3, 2, 3.17, 4.75, 9.50, "4.75"),  # group total
        (2, 1, 14.95, None, 7.49, "14.95"),
        (4, 3, 4.00, None, 3.00, "4.00"),
        (3, 2, 4.00, None, None, "4.00"),
        (2, 1, 4.00, None, 4.00, None),
        (4, 3, 3.00, None, 3.00, None),
        (3, 2, 1.50, None, 1.20, None),
        (3, 2, None, None, 1.50, None),
    ],
)
def test_flyer_only_nxm_needs_a_consistent_single(
    buy: int,
    pay: int,
    price: float | None,
    regular: float | None,
    multi: float | None,
    expected: str | None,
) -> None:
    found = offer(
        mechanic="nxm",
        buy_n=buy,
        pay_m=pay,
        options=[{"price": price, "regular_price": regular}],
        multi_price=multi,
    )
    assert found.flyer_price(found.options[0], deferred=False) == (
        D(expected) if expected else None
    )


def test_a_deferred_credit_does_not_discount_the_printed_single_at_checkout() -> None:
    found = offer(mechanic="nxm", buy_n=2, pay_m=1, multi_price=1.00, requires_card=True)
    assert found.flyer_price(found.options[0], deferred=True) == D("1.00")
    assert terms(found, "1.00", accumulates=True) == []


def test_non_stackable_is_not_the_same_as_saved_credit() -> None:
    assert not saved_for_later(offer(label="2x1 no acumulable con otros descuentos"))
    assert not saved_for_later(offer(label="2x1"), "Promociones señaladas con 2x1 no acumulables.")
    assert saved_for_later(offer(label="No acumulable. Cupón para tu próxima compra"))


def test_the_nth_unit_discount_carries_its_position_beyond_the_second() -> None:
    second = offer(mechanic="nth_unit", unit_index=2, percent=50)
    third = offer(mechanic="nth_unit", unit_index=3, percent=15)

    assert terms(second, "1.00") == [Terms("second_unit", percent=D("50.00"))]
    assert terms(third, "1.00") == [Terms("second_unit", percent=D("15.00"), buy_n=3)]


def test_the_single_price_of_a_multi_buy_is_the_larger_of_the_two_printed() -> None:
    # The model put «when you take two» first and the single price as the old one.
    found = offer(
        mechanic="nth_unit",
        unit_index=2,
        percent=50,
        options=[{"variant": None, "price": 4.69, "regular_price": 9.39}],
    )

    assert found.single_price(found.options[0]) == D("9.39")
    assert agrees(found, "9.39")
    assert not agrees(found, "4.69")


def test_a_card_price_needs_the_card_and_a_plain_price_beside_it_is_for_everyone() -> None:
    found = offer(
        mechanic="card_price",
        requires_card=True,
        card_price=7.52,
        options=[{"variant": None, "price": 8.85, "regular_price": None}],
    )

    assert terms(found, "9.40") == [
        Terms("loyalty_price", promo_price=D("7.52"), requires_loyalty=True),
        Terms("promo_price", promo_price=D("8.85")),
    ]


def test_a_card_percentage_on_a_tray_of_unknown_weight_is_a_card_percentage() -> None:
    found = offer(
        mechanic="card_percent",
        percent=15,
        requires_card=True,
        card_price=3.95,
        price_per="kg",
        options=[{"variant": None, "price": 4.65, "regular_price": None}],
    )

    assert agrees(found, "4.12")
    assert terms(found, "4.12") == [Terms("percent_off", percent=D("15.00"), requires_loyalty=True)]


@pytest.mark.parametrize("mechanic", ["card_percent", "card_price", "price"])
def test_price_repeated_from_the_card_badge_never_becomes_a_public_price(mechanic) -> None:
    found = offer(
        mechanic=mechanic,
        requires_card=mechanic != "price",
        percent=10 if mechanic == "card_percent" else None,
        options=[{"price": 6.26}],
        card_price=6.26,
        price_per="kg",
    )
    option = found.options[0]
    assert found.single_price(option) is None
    assert found.flyer_price(option, deferred=True) is None
    assert found.flyer_price(option, deferred=False) is None
    assert terms(found, "6.95", measure="1", accumulates=True) == []
    assert terms(found, "6.95", measure="1") == [
        Terms("loyalty_price", promo_price=D("6.26"), requires_loyalty=True)
    ]
    assert terms(found, "6.26", measure="1") == []


def test_repeated_card_price_per_kilo_cannot_be_a_public_pack_discount() -> None:
    found = offer(
        mechanic="card_percent",
        percent=15,
        requires_card=True,
        options=[{"price": 5.91}],
        card_price=5.91,
        price_per="kg",
    )
    assert terms(found, "7.55", measure="0.5997", accumulates=True) == []
    assert terms(found, "7.55", measure="0.5997") == []


def test_separate_regular_price_can_still_support_a_flyer_product() -> None:
    found = offer(
        mechanic="card_percent",
        percent=10,
        requires_card=True,
        options=[{"price": 6.26, "regular_price": 6.95}],
        card_price=6.26,
    )
    assert found.flyer_price(found.options[0], deferred=True) == D("6.95")
    assert terms(found, "7.50", accumulates=True) == [Terms("promo_price", promo_price=D("6.95"))]
    assert terms(found, "6.26") == []


def test_card_discounts_saved_as_balance_take_nothing_off_at_the_till() -> None:
    # «Promoción Club Alcampo: acumula en tu tarjeta el descuento sobre el precio en tienda».
    card_price = offer(
        mechanic="card_price",
        requires_card=True,
        card_price=7.52,
        options=[{"variant": None, "price": 8.85, "regular_price": None}],
    )
    card_percent = offer(mechanic="card_percent", percent=15, requires_card=True)
    card_second = offer(mechanic="nth_unit", unit_index=2, percent=50, requires_card=True)
    plain_beside_card = offer(
        card_price=0.80, options=[{"variant": None, "price": 0.90, "regular_price": None}]
    )

    assert terms(card_price, "9.40", accumulates=True) == [
        Terms("promo_price", promo_price=D("8.85"))
    ]
    assert terms(card_percent, "1.00", accumulates=True) == []
    assert terms(card_second, "1.00", accumulates=True) == []
    assert terms(plain_beside_card, "1.00", accumulates=True) == [
        Terms("promo_price", promo_price=D("0.90"))
    ]
    # Without the note, the same card offers lower the price for a card holder.
    assert Terms("percent_off", percent=D("15.00"), requires_loyalty=True) in terms(
        card_percent, "1.00"
    )


def test_a_price_per_kilo_is_scaled_to_the_pack() -> None:
    found = offer(price_per="kg", options=[{"variant": None, "price": 6.0, "regular_price": None}])

    assert terms(found, "3.50", measure="0.5") == [Terms("promo_price", promo_price=D("3.00"))]


def test_a_price_per_100_g_is_scaled_to_the_pack() -> None:
    found = offer(
        mechanic="card_percent",
        percent=15,
        requires_card=True,
        card_price=2.12,
        price_per="100g",
        options=[{"variant": None, "price": 2.49, "regular_price": None}],
    )

    assert terms(found, "6.00", measure="0.225") == [
        Terms("loyalty_price", promo_price=D("4.77"), requires_loyalty=True),
        Terms("promo_price", promo_price=D("5.60")),
    ]


def test_a_per_kilo_label_printed_over_a_packs_price_is_read_as_the_packs() -> None:
    # «Malla 500 g (kg 3,98 €)» with «1,99 €/kg» in the price badge: the shop sells it at 1,99.
    found = offer(
        mechanic="card_percent",
        percent=20,
        requires_card=True,
        card_price=1.59,
        price_per="kg",
        options=[{"variant": None, "price": 1.99, "regular_price": None}],
    )

    assert agrees(found, "1.99", measure="0.5")
    assert terms(found, "1.99", measure="0.5") == [
        Terms("loyalty_price", promo_price=D("1.59"), requires_loyalty=True)
    ]


@pytest.mark.parametrize(("shelf", "fits"), [("2.00", True), ("4.00", True), ("4.60", False)])
def test_a_plain_flyer_price_fits_from_the_shelf_down_to_under_half(shelf: str, fits: bool) -> None:
    found = offer(options=[{"variant": None, "price": 1.99, "regular_price": None}])

    assert agrees(found, shelf) is fits


def test_a_plain_price_far_above_the_shelf_is_another_product() -> None:
    assert not agrees(
        offer(options=[{"variant": None, "price": 2.29, "regular_price": None}]), "1.15"
    )


def test_a_price_per_kilo_cannot_price_a_product_of_unknown_weight() -> None:
    found = offer(price_per="kg", options=[{"variant": None, "price": 6.99, "regular_price": None}])

    assert not agrees(found, "5.59")
    assert terms(found, "5.59") == []


def test_unknown_mechanics_and_odd_numbers_are_read_safely() -> None:
    found = offer(mechanic="flash", price_per="dozen", buy_n=None, percent="x")

    assert found.mechanic == "other"
    assert found.price_per == "unit"
    assert found.buy_n == 0
    assert found.percent is None


def test_webp_pictures_are_told_from_jpeg() -> None:
    assert media_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert media_type(b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert media_type(b"\x89PNG\r\n\x1a\n") == "image/png"


def test_towns_are_compared_without_accents_articles_or_addresses() -> None:
    centers = ["Aguilar de Campoo", "San Andrés de Rabanedo*", "Vigo (Coia; Avda. Madrid)", "León"]

    assert town_listed("San Andrés del Rabanedo", centers)
    assert town_listed("Leon", centers)
    assert town_listed("Vigo", centers)
    assert not town_listed("Villaquilambre", centers)
    assert not town_listed(None, centers)
    assert not town_listed("León", ["Astorga", "La Robla"])


@pytest.mark.parametrize(
    ("size", "printed", "price", "unit_price", "basis"),
    [
        # «El kg sale a» under a pack: the price is the pack's.
        ("500 g", "kg", 5.99, 11.98, "unit"),
        ("100 g, Pack 4 unidades", "kg", 2.29, 5.73, "unit"),
        ("135 g (1) / 125 g (2)", "kg", 1.49, 11.04, "unit"),
        ("Malla 2 kg", "kg", 2.59, 1.30, "unit"),
        ("100 g", "100g", 2.29, 22.9, "unit"),
        # A bottle, whatever price per litre the flyer prints.
        ("75 cl", "l", 3.89, 4.19, "unit"),
        # Sold by weight: the price is the kilo's.
        ("El kg", "kg", 1.69, 1.69, "kg"),
        ("400/600 g pieza. El kg", "kg", 8.95, 8.95, "kg"),
        ("500 g", "kg", 5.99, None, "kg"),
        ("El litro", "l", 1.99, 1.99, "l"),
    ],
)
def test_a_price_per_kilo_that_fits_the_printed_pack_is_the_packs(
    size: str, printed: str, price: float, unit_price: float | None, basis: str
) -> None:
    offer = FlyerOffer.from_reading(
        {
            "product": "Artículo PRUEBA",
            "size": size,
            "price_per": printed,
            "unit_price": unit_price,
            "options": [{"variant": None, "price": price, "regular_price": None}],
        }
    )

    assert offer.price_per == basis


LEGEND = (
    "En promociones señalizadas con 3x2: Elige 3 artículos de cada oferta, iguales o "
    "combinados, y TE REGALAMOS el de menor precio. En promociones señaladas con 2x1 "
    "Acumulación: Elige 2 artículos de cada oferta, iguales o combinados, y ahorra el de menor "
    "importe acumulándolo en tu próximo ChequeAhorro."
)


@pytest.mark.parametrize(
    ("label", "mechanic", "notes", "later"),
    [
        ("2x1", "nxm", LEGEND, True),
        ("3x2", "nxm", LEGEND, False),
        ("2x1", "nxm", None, False),
        ("2x1 Acumulación", "nxm", None, True),
        (
            "-20% descuento en cupón: cupón de 3,25 € para tu próxima compra",
            "card_percent",
            None,
            True,
        ),
        ("2ª unidad -50%", "nth_unit", LEGEND, False),
        # Carrefour writes «señalizadas» on some pages and «señaladas» on others.
        ("2x1", "nxm", LEGEND.replace("señaladas", "señalizadas"), True),
    ],
)
def test_a_saving_paid_on_a_later_purchase_is_told_from_one_at_the_till(
    label: str, mechanic: str, notes: str | None, later: bool
) -> None:
    offer = FlyerOffer.from_reading(
        {"product": "Vino PRUEBA", "label": label, "mechanic": mechanic, "options": []}
    )

    assert saved_for_later(offer, notes) is later


def test_a_saving_paid_on_a_later_purchase_makes_no_promotion() -> None:
    two_for_one = offer(mechanic="nxm", buy_n=2, pay_m=1, label="2x1")

    found = promotion_terms(
        two_for_one,
        two_for_one.options[0],
        shelf_price=D("1.50"),
        measure_quantity=None,
        saved_later=True,
    )

    assert found == []
