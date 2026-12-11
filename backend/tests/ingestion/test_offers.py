"""Multi-buy wordings of the chains read into one offer shape."""

from decimal import Decimal as D

import pytest

from smart_basket.ingestion.offers import multibuy_offer


@pytest.mark.parametrize(
    ("text", "kind", "percent", "buy_pay"),
    [
        # Dia
        ("2ª UD AL 50% DTO. CERVEZA 0,0 CORONA 33 CL", "second_unit", D("50"), (None, None)),
        ("2ª UD 70% DTO HELLMANS,CALVE,LIGERESA,MAIZENA", "second_unit", D("70"), (None, None)),
        ("3 X 2 PEPSI ZERO AZÚCAR SABOR LIMA 330 ML", "nxm", None, (3, 2)),
        ("2 UD A 3 EURO GALLETAS", "second_unit", D("49.25"), (None, None)),
        ("2 UDS A 3 EUROS MASA", "second_unit", D("49.25"), (None, None)),
        # Gadis
        ("2da unidad al 70%", "second_unit", D("70"), (None, None)),
        ("2da unidad mitad precio", "second_unit", D("50"), (None, None)),
        ("2x1", "nxm", None, (2, 1)),
        # Aldi, Froiz, Alimerka
        ("2ª ud al -50%", "second_unit", D("50"), (None, None)),
        ("2.ª unidad -70 %", "second_unit", D("70"), (None, None)),
        ("2ª Unidad al 80%", "second_unit", D("80"), (None, None)),
        ("2ª unidad gratis", "nxm", None, (2, 1)),
        ("8x7", "nxm", None, (8, 7)),
        ("3ª UD 15%", "second_unit", D("15"), (3, None)),
        ("3ª unidad al 50%", "second_unit", D("50"), (3, None)),
        ("3a ud mitad de precio", "second_unit", D("50"), (3, None)),
        ("3ª unidad gratis", "nxm", None, (3, 2)),
        ("4ª ud al 100%", "nxm", None, (4, 3)),
    ],
)
def test_a_multi_buy_wording_is_read(text, kind, percent, buy_pay):
    offer = multibuy_offer(text, D("1.99"), source="web")

    assert offer is not None
    assert (offer.kind, offer.percent, (offer.buy_n, offer.pay_m)) == (kind, percent, buy_pay)
    assert offer.label == text


@pytest.mark.parametrize(
    "text",
    [
        "20% DTO. PAPEL HIGIÉNICO",  # a discount already in the price, not a second unit
        "3 EUR DTO COMPRANDO 12 EUR",  # a basket threshold
        "3 uds -15%",  # maybe all three units: a later unit needs a written ordinal
        "3 UD A 5 EUROS",  # a price for three is not a pair
        "3 a 2,50 €",  # a price for three, not a third unit
        "Pack 6x1 l",  # a pack size
        "1x2",  # paying more than taking
        "TBO ROJO (tienes buen ojo)",
    ],
)
def test_other_texts_are_left_out(text):
    assert multibuy_offer(text, D("1.99"), source="web") is None


def test_the_offer_keeps_its_card_and_dates():
    offer = multibuy_offer(
        "2x1",
        D("3.99"),
        source="web",
        requires_loyalty=True,
        valid_from="2026-12-01",
        valid_until="2026-12-13",
    )

    assert offer is not None
    assert (offer.requires_loyalty, offer.valid_from, offer.valid_until) == (
        True,
        "2026-12-01",
        "2026-12-13",
    )
