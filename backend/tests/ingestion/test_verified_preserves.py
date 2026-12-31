"""Preserve reviewed drained weights without making the tariff the only evidence."""

from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

import pytest

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_preserves import ECI_PRESERVES
from smart_basket.ingestion.verified_sizes import observed_measures, verified_size


def _listing(sku: str, price: str = "4.23") -> ProductObservation:
    food = ECI_PRESERVES[sku]
    q, _, n = food.parsed
    return ProductObservation(
        sku,
        food.name,
        food.label,
        "url",
        "section",
        *food.parsed,
        Decimal(price),
        (Decimal(price) / (q * n)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
        image_url=f"https://cdn.grupoelcorteingles.es/SGFM/{food.photo}" if food.photo else None,
    )


@pytest.mark.parametrize("sku", sorted(ECI_PRESERVES))
def test_preserved_foods_match_only_the_reviewed_reading(sku):
    product = _listing(sku)
    rule = ECI_PRESERVES[sku]
    assert verified_size("elcorteingles", product) == rule.verified
    assert verified_size("gadis", product) is None
    for changed in (
        replace(product, sku=sku + "1"),
        replace(product, name=product.name + " extra"),
        replace(product, packaging="Other package"),
        replace(product, pack_count=product.pack_count + 1),
        replace(product, base_quantity=product.base_quantity + Decimal("0.001")),
    ):
        assert verified_size("elcorteingles", changed) is None
    fixed = _quality_checked(product, chain_code="elcorteingles")
    assert _quality_checked(fixed, chain_code="elcorteingles") == fixed
    assert fixed.name == (rule.corrected_name or product.name)
    assert fixed.packaging == (rule.corrected_label or product.packaging)
    archived = replace(product, packaging=product.packaging.lower())
    assert _quality_checked(archived, chain_code="elcorteingles") == fixed
    assert (
        verified_size("elcorteingles", replace(archived, packaging=archived.packaging + " más"))
        is None
    )
    assert fixed.price == product.price
    assert (fixed.base_quantity, fixed.base_unit, fixed.pack_count) == rule.verified
    measured = observed_measures("elcorteingles", fixed)
    assert measured["kg"] * 1000 == rule.grams * rule.count
    if rule.count > 1:
        assert measured["ud"] == rule.count


@pytest.mark.parametrize(
    ("sku", "price", "total_g", "count", "rate"),
    [
        ("B001018022300901", "4.29", 255, 3, "16.8235"),
        ("B001018031000427", "3.79", 280, 2, "13.5357"),
        ("B001018031000641", "4.59", 435, 3, "10.5517"),
        ("B001018006601209", "7.59", 268, 4, "28.3209"),
        ("B001018006601365", "4.53", 156, 3, "29.0385"),
        ("B001018015101985", "3.75", 120, 3, "31.25"),
        ("B001018002700948", "2.39", 150, 2, "15.9333"),
        ("B001018002700146", "1.90", 150, 2, "12.6667"),
    ],
)
def test_eci_uses_the_entire_drained_pack(sku, price, total_g, count, rate):
    fixed = _quality_checked(_listing(sku, price), chain_code="elcorteingles")
    assert fixed.pack_count == count
    assert fixed.price_per_unit == Decimal(rate)
    assert observed_measures("elcorteingles", fixed) == {
        "kg": Decimal(total_g) / 1000,
        "ud": Decimal(count),
    }


@pytest.mark.parametrize("sku", [key for key, rule in ECI_PRESERVES.items() if rule.photo])
def test_special_edition_requires_the_same_product_photo_and_tariff_reading(sku):
    product = _listing(sku)
    for image in (None, "https://cdn.grupoelcorteingles.es/SGFM/replacement.jpg"):
        assert verified_size("elcorteingles", replace(product, image_url=image)) is None
    other = replace(product, base_quantity=Decimal("0.067"), pack_count=3)
    assert verified_size("elcorteingles", other) is None


def test_portomar_label_disagrees_with_the_ingredient_panel_and_printed_tariff():
    chain = "elcorteingles"
    listing = _listing("B001018015100557", "8.55")
    fixed = _quality_checked(listing, chain_code=chain)
    assert fixed.packaging == "Lata | 69 G Neto Escurrido"
    assert fixed.price_per_unit == Decimal("123.9130")
    assert observed_measures(chain, fixed) == {"kg": Decimal("0.069")}
    changed = replace(listing, packaging="Lata | 65 G Neto Escurrido")
    assert verified_size(chain, changed) is None


@pytest.mark.parametrize(
    ("sku", "price", "grams", "rate"),
    [
        ("B001018023702691", "2.85", "0.185", "15.4054"),
        ("B001013320500302", "15.80", "0.076", "207.8947"),
    ],
)
def test_small_discrepancies_need_both_the_reviewed_label_and_the_same_revision(
    sku, price, grams, rate
):
    listing = _listing(sku, price)
    fixed = _quality_checked(listing, chain_code="elcorteingles")
    assert fixed.base_quantity == Decimal(grams)
    assert fixed.price_per_unit == Decimal(rate)
    assert fixed.price == listing.price
    assert verified_size("elcorteingles", replace(listing, image_url=None)) is None


def test_three_sachets_declare_one_combined_drained_weight():
    product = _listing("B001018040400683", "3.15")
    fixed = _quality_checked(product, chain_code="elcorteingles")
    assert fixed.price_per_unit == Decimal("15.00")
    assert observed_measures("elcorteingles", fixed) == {
        "kg": Decimal("0.210"),
        "ud": Decimal("3"),
    }


def test_gilda_label_requires_the_reviewed_can():
    product = _listing("B001018040601306", "2.65")
    fixed = _quality_checked(product, chain_code="elcorteingles")
    assert "Gildas" in fixed.name
    assert fixed.base_quantity == Decimal("0.130")
    other = replace(product, image_url=None)
    assert _quality_checked(other, chain_code="elcorteingles").name == product.name


@pytest.mark.parametrize(
    ("sku", "price", "rate"),
    [("171039", "3.50", "20.8333"), ("171255", "3.30", "47.1429")],
)
def test_calvo_drained_sizes_agree_with_the_shelf_rate(sku, price, rate):
    label, grams, count = {
        "171039": ("Atun Calvo Claro Al Natural Ro-80 Pack 3 X 52 Gr. P.e.", "0.052", 3),
        "171255": ("Filetes De Sardina Calvo En Salsa Picantona 100 Grs. 75 P.e", "0.100", 1),
    }[sku]
    product = ProductObservation(
        sku, label, None, "url", "section", Decimal(grams), "kg", count, Decimal(price), None
    )
    fixed = _quality_checked(product, chain_code="lupa")
    assert fixed.price_per_unit == Decimal(rate)
    assert fixed.pack_count == count
    assert fixed.name.endswith("escurridos")


def test_lupa_does_not_double_the_lot_or_include_covering_liquid():
    for sku, label, quantity, count, pieces, total in (
        ("37729", "Pate La Piara Atun En Escabeche Pack 2 Unds, 150 Grs", "0.15", 2, 2, "0.15"),
        (
            "171101",
            "Atun Calvo Claro Aceite Girasol Ligero P-3Un,180 Gr.168Gr.pe",
            "0.18",
            1,
            3,
            "0.168",
        ),
    ):
        p = ProductObservation(
            sku,
            label,
            None,
            "url",
            "section",
            Decimal(quantity),
            "kg",
            count,
            Decimal("3.99"),
            None,
        )
        fixed = _quality_checked(p, chain_code="lupa")
        assert observed_measures("lupa", fixed) == {"kg": Decimal(total), "ud": Decimal(pieces)}
        assert verified_size("lupa", replace(p, packaging="new")) is None
