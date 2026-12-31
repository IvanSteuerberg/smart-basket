"""Regression cases for labelled volumes and gift boxes sold as a single lot."""

from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

import pytest

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_beverages import ECI_BEVERAGES
from smart_basket.ingestion.verified_preserves import ECI_PRESERVES
from smart_basket.ingestion.verified_sizes import (
    _VERIFIED,
    observed_measures,
    reviewed_input_size,
    verified_size,
)


def listing(shop: str, sku: str, price: str) -> ProductObservation:
    name, packaging, parsed, _ = _VERIFIED[shop, sku]
    q, _, n = parsed
    assert q is not None
    image = None
    if sku in ECI_BEVERAGES:
        image = f"https://cdn.grupoelcorteingles.es/SGFM/{ECI_BEVERAGES[sku].photo}"
    return ProductObservation(
        sku,
        name,
        packaging,
        "url",
        "section",
        *parsed,
        Decimal(price),
        (Decimal(price) / (q * n)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
        image_url=image,
    )


@pytest.mark.parametrize("sku", sorted(ECI_BEVERAGES))
def test_eci_volume_is_specific_to_the_reading_and_revision(sku):
    chain = "elcorteingles"
    assert sku not in ECI_PRESERVES
    original = listing(chain, sku, "7.20")
    rule = ECI_BEVERAGES[sku]
    assert verified_size(chain, original) == rule.verified
    assert verified_size("dia", original) is None
    for other in (
        replace(original, image_url=None),
        replace(original, image_url="https://cdn.grupoelcorteingles.es/SGFM/new.jpg"),
        replace(original, name=original.name + " nueva edición"),
        replace(original, packaging="Otro envase"),
        replace(original, base_quantity=original.base_quantity + Decimal("0.005")),
        replace(original, pack_count=2),
    ):
        assert verified_size(chain, other) is None
    fixed = _quality_checked(original, chain_code=chain)
    assert _quality_checked(fixed, chain_code=chain) == fixed
    assert (fixed.base_quantity, fixed.base_unit, fixed.pack_count) == rule.verified
    assert fixed.name == (rule.corrected_name or original.name)
    assert fixed.packaging == (rule.corrected_label or original.packaging)
    archived = replace(original, packaging=original.packaging.lower())
    assert _quality_checked(archived, chain_code=chain) == fixed
    assert verified_size(chain, replace(archived, image_url=None)) is None
    assert fixed.price == original.price
    measures = observed_measures(chain, fixed)
    assert measures["l"] * 1000 == rule.ml * rule.count
    if rule.count > 1:
        assert measures["ud"] == rule.count
    if rule.parsed != rule.verified:
        assert (
            reviewed_input_size(
                chain, sku, fixed.name, fixed.packaging, rule.verified, fixed.image_url
            )
            == rule.parsed
        )
        assert (
            reviewed_input_size(chain, sku, fixed.name, fixed.packaging, rule.verified, None)
            is None
        )


@pytest.mark.parametrize(
    ("chain", "sku", "price", "total", "bottles"),
    [
        ("elcorteingles", "B001018766302253", "25.95", "3", 4),
        ("elcorteingles", "B001018784212500", "27.99", "2.25", 3),
        ("alimerka", "10029787", "6.99", "1.98", 6),
        ("lupa", "410236", "3.95", "4", 2),
        ("gadis", "8725789", "10.75", "1.5", 2),
        (
            "alcampo",
            "bitter-kas-zero-bitter-sin-azucar-sin-alcohol-pack-6x250-ml-alcampo",
            "5.59",
            "1.2",
            6,
        ),
    ],
)
def test_price_covers_all_drinks_and_no_free_glasses(chain, sku, price, total, bottles):
    fixed = _quality_checked(listing(chain, sku, price), chain_code=chain)
    assert observed_measures(chain, fixed) == {"l": Decimal(total), "ud": Decimal(bottles)}
    assert fixed.price == Decimal(price)
    assert fixed.price_per_unit == (fixed.price / Decimal(total)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )


@pytest.mark.parametrize(
    ("prefix", "volume"),
    [
        (
            "estuche-de-2-botellas-de-vino-tinto-crianza-75-cl-1-botella-tinto-crianza-marques",
            "1.875",
        ),
        ("estuche-de-2-botellas-de-vino-tinto-reserva-75-cl-1-botella-tinto-reserva-coto", "2.0"),
    ],
)
def test_mixed_bottle_sizes_keep_one_combined_volume_and_the_actual_count(prefix, volume):
    (sku,) = [key for chain, key in _VERIFIED if chain == "carrefour" and key.startswith(prefix)]
    fixed = _quality_checked(listing("carrefour", sku, "15.79"), chain_code="carrefour")
    assert fixed.pack_count == 1
    assert observed_measures("carrefour", fixed) == {"l": Decimal(volume), "ud": Decimal("3")}


def test_protein_is_not_a_secondary_weight():
    skus = [
        sku
        for chain, sku in _VERIFIED
        if chain == "alcampo" and sku.startswith("starbucks-bebida-cafe-proteina-20-g")
    ]
    assert len(skus) == 2
    for sku in skus:
        fixed = _quality_checked(listing("alcampo", sku, "3.29"), chain_code="alcampo")
        assert observed_measures("alcampo", fixed) == {"l": Decimal("0.33")}
        assert fixed.price_per_unit == Decimal("9.9697")
