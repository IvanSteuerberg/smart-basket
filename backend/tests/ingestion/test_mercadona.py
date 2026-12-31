"""Mercadona's drained and unglazed weights, based on archived run 332."""

from decimal import Decimal as D

import pytest

from smart_basket.ingestion.mercadona import parse_product


def _parse(**overrides: object) -> tuple:
    instructions = {
        "unit_size": 0.35,
        "size_format": "kg",
        "unit_price": "2.75",
        "bulk_price": "7.86",
        "drained_weight": 0.212,
        "reference_format": "kg",
        "reference_price": "12.972",
        "is_pack": True,
        "total_units": 2,
        "pack_size": 0.106,
        "approx_size": False,
        **overrides,
    }
    product = parse_product(
        {"id": "18615", "display_name": "Mejillones", "price_instructions": instructions}, "1"
    )
    assert product is not None
    return product.base_quantity, product.base_unit, product.pack_count, product.price_per_unit


def test_drained_total_divided_once_and_rate_recomputed_at_full_precision():
    assert _parse() == (D("0.106"), "kg", 2, D("12.9717"))


@pytest.mark.parametrize(
    "changes",
    [
        {"reference_format": "ud"},
        {"reference_price": "12.973"},
        {"reference_price": None},
        {"pack_size": 0.105},
        {"pack_size": None},
        {"drained_weight": None},
        {"drained_weight": "NaN"},
        {"approx_size": True},
        {"drained_weight": 0.5, "pack_size": 0.25, "reference_price": "5.500"},
    ],
)
def test_incomplete_or_conflicting_drained_pack_preserves_net_pricing(changes):
    assert _parse(**changes) == (D("0.175"), "kg", 2, D("7.86"))


def test_single_jar_reference_is_rounded_up_to_thousandths():
    assert _parse(
        unit_size=0.67,
        unit_price="1.65",
        bulk_price="2.46",
        drained_weight=0.36,
        reference_price="4.584",
        is_pack=False,
        total_units=None,
        pack_size=None,
    ) == (D("0.36"), "kg", 1, D("4.5833"))


@pytest.mark.parametrize(
    ("approx", "bulk", "reference", "expected"),
    [
        (False, "18.33", "18.334", (D("0.3"), "kg", 1, D("18.3333"))),
        (True, "18.33", "18.334", (None, None, 1, D("18.33"))),
        (False, "18.32", "18.334", (None, None, 1, D("18.32"))),
        (False, "18.33", "18.333", (None, None, 1, D("18.33"))),
    ],
)
def test_without_net_weight_both_rates_must_confirm_fixed_weight(approx, bulk, reference, expected):
    result = _parse(
        unit_size=None,
        unit_price="5.50",
        bulk_price=bulk,
        drained_weight=0.3,
        reference_price=reference,
        is_pack=False,
        total_units=None,
        pack_size=None,
        approx_size=approx,
    )
    assert result == expected
