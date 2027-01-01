"""Exercise reviewed labels at the boundary shared by live and archived products."""

from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

import pytest

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_listings import LISTINGS
from smart_basket.ingestion.verified_sizes import (
    measures_for_sku,
    observed_measures,
    reviewed_input_size,
    verified_size,
)


def _observed(chain, sku):
    rule = LISTINGS[chain, sku]
    return ProductObservation(
        sku=sku,
        category_code="",
        name=rule.title,
        packaging=rule.label,
        url=None,
        image_url=f"https://example.org/assets/{rule.photo}",
        base_quantity=rule.parsed[0],
        base_unit=rule.parsed[1],
        pack_count=rule.parsed[2],
        price=Decimal("3.00"),
        price_per_unit=None,
    )


@pytest.mark.parametrize(("chain", "sku"), sorted(LISTINGS))
def test_checked_package_identity(chain, sku):
    p = _observed(chain, sku)
    rule = LISTINGS[chain, sku]
    assert verified_size(chain, p) == rule.verified
    if chain == "elcorteingles" and p.packaging:
        assert verified_size(chain, replace(p, packaging=p.packaging.lower())) == rule.verified
    for changes in (
        {"image_url": None},
        {"image_url": "https://example.org/another/public"},
        {"name": p.name + " plus"},
        {"packaging": "Another edition"},
        {"pack_count": p.pack_count + 1},
        {"sku": "OTHER-" + p.sku},
    ):
        assert verified_size(chain, replace(p, **changes)) is None
    assert verified_size("unrelated", p) is None
    quantity, unit, count = rule.verified
    expected_name = rule.name or p.name
    label = rule.packaging or p.packaging
    stored = _quality_checked(p, chain_code=chain)
    assert (stored.base_quantity, stored.base_unit, stored.pack_count) == rule.verified
    assert stored.name == expected_name
    assert stored.packaging == label
    assert stored.price == p.price
    measures = observed_measures(chain, stored)
    assert measures[unit] == quantity * count
    if (chain, sku) == ("froiz", "9515"):
        assert measures == {"ud": 1}
        assert measures_for_sku(
            chain, sku, stored.name, label, quantity, unit, count, image_url=p.image_url
        ) == {"ud": 1}
    if rule.parsed != rule.verified:
        assert stored.price_per_unit == (p.price / (quantity * count)).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        assert (
            reviewed_input_size(chain, sku, expected_name, label, rule.verified, stored.image_url)
            == rule.parsed
        )
    assert (
        reviewed_input_size(
            chain, sku, expected_name, label, rule.verified, "https://example.org/another/public"
        )
        is None
    )
    if rule.extra:
        assert measures[rule.extra[0]] == rule.extra[1]
    if rule.exclude:
        assert rule.exclude not in measures


def test_a_different_photo_cannot_supply_a_missing_secondary_measure():
    # The number of tablets is unchanged. Only the matching photograph and listing
    # attest to the total weight, which is not part of the title or the label.
    table = next(
        key
        for key, row in LISTINGS.items()
        if row.title == "Pastillas antical para lavadora Bosque Verde"
    )
    p = _observed(*table)
    assert observed_measures(table[0], p)["kg"] == Decimal("0.48")
    assert "kg" not in observed_measures(table[0], replace(p, image_url=None))
    args = (*table, p.name, p.packaging, p.base_quantity, p.base_unit, p.pack_count)
    assert measures_for_sku(*args, image_url=p.image_url)["kg"] == Decimal("0.48")
    assert "kg" not in measures_for_sku(*args, image_url="https://example.org/new.jpg")
    assert "kg" not in measures_for_sku(*args)
