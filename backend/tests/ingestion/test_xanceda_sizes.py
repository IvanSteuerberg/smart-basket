"""Verify the volume of the two Xanceda tubs despite a conflicting shelf rate."""

from dataclasses import replace
from decimal import Decimal

import pytest

from smart_basket.ingestion.eci_visible import _product
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_sizes import observed_measures, verified_size


@pytest.mark.parametrize(
    ("sku", "flavour", "fat"),
    [
        ("B001020770501078", "chocolate", 6),
        ("B001020770501060", "arándanos", 3),
    ],
)
def test_xanceda_tub_uses_stated_volume_only(sku, flavour, fat):
    name = f"Helado de yogur con {flavour} ecológico {fat}% mg CASA GRANDE DE XANCEDA"
    row = [
        f"https://www.elcorteingles.es/supermercado/{sku}-helado-tarrina-500-ml/",
        name,
        "Tarrina | 500 Ml",
        "6,95 €",
        "23,17 € / Litro",
        [],
        "",
        True,
    ]
    parsed = _product(row, "nutricion-y-bienestar")
    assert parsed.base_quantity == Decimal("0.300")
    fixed = _quality_checked(parsed, chain_code="elcorteingles")
    assert (fixed.base_quantity, fixed.base_unit, fixed.pack_count) == (Decimal("0.500"), "l", 1)
    assert fixed.name == name
    assert fixed.packaging == parsed.packaging
    assert fixed.price == Decimal("6.95")
    assert fixed.price_per_unit == Decimal("13.9000")
    assert observed_measures("elcorteingles", fixed) == {"l": Decimal("0.5000")}
    assert _quality_checked(fixed, chain_code="elcorteingles") == fixed
    for changed in (
        replace(parsed, packaging="Tarrina | 300 Ml"),
        replace(parsed, base_unit="kg"),
        replace(parsed, pack_count=3),
        replace(parsed, name=name + " Junior"),
        replace(parsed, sku="other"),
        fixed,
    ):
        assert verified_size("elcorteingles", changed) is None
