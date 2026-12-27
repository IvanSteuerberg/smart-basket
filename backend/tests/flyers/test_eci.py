"""Synthetic printed prices. Never fetch retailer pages in tests."""

from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from smart_basket.flyers.eci import Listing, Pack, match_prices, printed_prices
from smart_basket.worker import jobs

PRINTED = "2ª UNIDAD PIZZA TOMATE GRAN VIA 330 g. Unidad 3 ,95 € 11,97 € /kg"
BOX = Pack(Decimal("0.330"), "kg", 1, False)
PRODUCT = Listing(1, "A", "Pizza de tomate al horno GRAN VIA", BOX)


def test_printed_price_excludes_multi_buy_average() -> None:
    page = PRINTED + " Comprando 2, cada unidad sale a 2 ,96 € 8,97 € /kg"
    (price,) = printed_prices(["Cover", page])
    assert (price.page, price.name, price.price) == (2, "PIZZA TOMATE GRAN VIA", Decimal("3.95"))
    assert price.pack == BOX
    assert match_prices([price], [PRODUCT]) == [(price, PRODUCT)]


@pytest.mark.parametrize(
    "change",
    [
        {"name": "Pizza de tomate Gran Via"},
        {"name": "Pizza de tomate PRODUCTO LOCAL"},
        {"name": "Pizza de atún GRAN VIA"},
        {"name": "Pizza de tomate con regalo GRAN VIA"},
        {"pack": replace(BOX, count=2)},
        {"pack": replace(BOX, size=Decimal("0.3"))},
        {"pack": replace(BOX, unit="l")},
        {"pack": replace(BOX, drained=True)},
    ],
)
def test_product_needs_brand_name_and_exact_pack(change) -> None:
    assert not match_prices(printed_prices([PRINTED]), [replace(PRODUCT, **change)])


def test_multiple_candidates_or_repeated_product_remain_unmatched() -> None:
    assert not match_prices(printed_prices([PRINTED]), [PRODUCT, replace(PRODUCT, id=2)])
    assert not match_prices(printed_prices([PRINTED, PRINTED]), [PRODUCT])


@pytest.mark.parametrize(
    "page",
    [
        PRINTED.replace("330 g", "330 ml"),
        PRINTED.replace("11,97", "11,96"),
        PRINTED.replace("3 ,95", "0 ,00"),
        PRINTED.replace(" 330 g", " 0 g"),
        PRINTED.replace("Unidad", "Comprando 2, cada unidad sale a"),
        PRINTED.replace("PIZZA", "PIZZA O LASAÑA"),
        PRINTED + " Hasta el 20 de diciembre.",
        "Solo en algunos centros. " + PRINTED,
        "Con tarjeta " + PRINTED,
        PRINTED.rsplit(" €", 1)[0],
    ],
)
def test_skip_incomplete_or_conditional_prices(page: str) -> None:
    assert not list(printed_prices([page]))


def test_drained_weight_and_price_per_litre() -> None:
    drained, oil = printed_prices(
        [
            "ATÚN CLARO MAR AZUL Pack de 6 x 48 gne. 10 ,85 € 37,67 € /kg",
            "ACEITE DE OLIVA VALLE VERDE 5 L. 17 ,95 € 3 El litro sale a ,59 €",
        ]
    )
    assert drained.pack == Pack(Decimal("0.048"), "kg", 6, True)
    assert oil.pack == Pack(Decimal(5), "l", 1, False)
    assert oil.unit_price == Decimal("3.59")


def test_eci_no_retry_and_independent_of_vision(monkeypatch) -> None:
    calls = []
    config = SimpleNamespace(eci_flyer_url="test", flyer_reader_enabled=False)

    def denied(url, *, apply):
        calls.append((url, apply))
        raise ValueError("Edition unavailable (HTTP 403)")

    monkeypatch.setattr(jobs, "get_settings", lambda: config)
    monkeypatch.setattr(jobs, "refresh_eci", denied)
    jobs.refresh_flyers()
    config.eci_flyer_url = ""
    jobs.refresh_flyers()
    assert calls == [("test", True)]
