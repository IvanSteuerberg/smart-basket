"""Retail counts, net amount and the canonical unit must describe the same pack."""

from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

import pytest

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.sizes import comparable_size
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_packs import ALCAMPO_PACKS
from smart_basket.ingestion.verified_sizes import observed_measures, verified_size


def _listing(sku: str, price: str = "2.43") -> ProductObservation:
    pack = ALCAMPO_PACKS[sku]
    q, _, n = pack.parsed
    return ProductObservation(
        sku,
        pack.label,
        None,
        "url",
        "section",
        *pack.parsed,
        Decimal(price),
        (Decimal(price) / (q * n)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
    )


@pytest.mark.parametrize("sku", sorted(ALCAMPO_PACKS))
def test_checked_label_and_original_reading_are_both_required(sku):
    product = _listing(sku)
    rule = ALCAMPO_PACKS[sku]
    assert verified_size("alcampo", product) == rule.verified
    assert verified_size("carrefour", product) is None
    for changed in (
        replace(product, sku=sku + "-2"),
        replace(product, name=product.name + " + regalo"),
        replace(product, packaging="new"),
        replace(product, base_unit="ud"),
        replace(product, base_quantity=Decimal("3.7")),
        replace(product, pack_count=product.pack_count + 1),
    ):
        assert verified_size("alcampo", changed) is None
    fixed = _quality_checked(product, chain_code="alcampo")
    assert verified_size("alcampo", fixed) is None
    assert (fixed.base_quantity, fixed.base_unit, fixed.pack_count) == rule.verified
    assert fixed.name == (rule.title or product.name)
    assert fixed.price == product.price
    assert _quality_checked(fixed, chain_code="alcampo") == fixed
    measures = observed_measures("alcampo", fixed)
    assert comparable_size(rule.verified, measures, "ud") == (Decimal(rule.pieces), "ud", 1)


@pytest.mark.parametrize(
    ("sku", "price", "unit", "total", "pieces"),
    [
        ("producto-alcampo-mini-panes-hamburguesa-8-uds-23-75-g-alcampo", "1.49", "kg", "0.19", 8),
        ("almendro-barritas-almendra-a-sal-4-uds-x-84g-alcampo", "3.39", "kg", "0.084", 4),
        (
            "bounty-barrittas-chocolate-leche-rellenas-coco-5-uds-28-5-g-alcampo",
            "4.69",
            "kg",
            "0.285",
            5,
        ),
        ("l-or-capsulas-20-uds-x-104-g-alcampo", "7.35", "kg", "0.104", 20),
        (
            "producto-alcampo-barritas-chocolate-leche-16-uds-12-5-g-alcampo",
            "2.19",
            "kg",
            "0.2",
            16,
        ),
        (
            "avecrem-pastillas-caldo-pollo-contenido-reducido-sal-18-uds-9-5-g-alcampo",
            "3.15",
            "kg",
            "0.171",
            18,
        ),
        ("calvo-atun-aceite-oliva-virgen-extra-72g-x-3-alcampo", "6.88", "kg", "0.216", 3),
        ("sagra-doble-malta-pack-cerveza-extra-4-uds-33-cl-vaso-alcampo", "7.86", "l", "1.32", 4),
        (
            "cellislim-infusion-vientre-plano-cellislim-20-uds-x-30-g-alcampo",
            "4.94",
            "kg",
            "0.03",
            20,
        ),
    ],
)
def test_verified_totals_are_not_multiplied_twice(sku, price, unit, total, pieces):
    fixed = _quality_checked(_listing(sku, price), chain_code="alcampo")
    assert observed_measures("alcampo", fixed) == {unit: Decimal(total), "ud": Decimal(pieces)}
    rate = (Decimal(price) / Decimal(total)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    assert fixed.price_per_unit == rate


@pytest.mark.parametrize(
    ("chain", "sku", "name", "pack", "size", "grams", "pieces"),
    [
        (
            "dia",
            "129694",
            "Caramelos de fresa sin azúcar Smint 35 g",
            None,
            ("0.035", "kg", 1),
            35,
            50,
        ),
        ("alimerka", "10005981", "Caramelos de fresa 50 uds Smint", None, ("50", "ud", 1), 35, 50),
        ("lupa", "18746", "Caramelo Smint Fresa Lata", None, (None, None, 1), 35, 50),
        ("lupa", "36513", "Caramelos Smint Fresa Lata Pack 2 Unds", None, ("1", "ud", 2), 70, 100),
        (
            "elcorteingles",
            "B001020630701934",
            "Caramelo duros sin gluten y sin azúcar sabor fresa pack 2 SMINT",
            "Unidades | 35 G",
            ("0.035", "kg", 2),
            70,
            100,
        ),
        (
            "carrefour",
            "caramelos-sabor-fresa-smint-pack-de-2-paquetes-de-50-ud-carrefour",
            "Caramelos sabor fresa Smint pack de 2 paquetes de 50 ud.",
            None,
            ("50", "ud", 1),
            70,
            100,
        ),
        ("alimerka", "760747", "Huevo de chocolate pack 3 Kinder", None, ("1", "ud", 3), 60, 3),
        ("lupa", "120371", "Huevo Kinder Joy T3 62 Grs.", None, ("0.062", "kg", 1), 60, 3),
    ],
)
def test_sweets_count_pieces_instead_of_tins(chain, sku, name, pack, size, grams, pieces):
    q, u, n = size
    price = Decimal("2.49")
    # These listings already quote a rate when they declare a measurable size.
    quoted = (
        (price / (Decimal(q) * n)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        if q
        else None
    )
    product = ProductObservation(
        sku, name, pack, "url", "section", Decimal(q) if q else None, u, n, price, quoted
    )
    fixed = _quality_checked(product, chain_code=chain)
    assert observed_measures(chain, fixed) == {"kg": Decimal(grams) / 1000, "ud": Decimal(pieces)}
    assert fixed.base_unit == "kg"
    assert fixed.price == product.price
    assert fixed.price_per_unit == (product.price * 1000 / grams).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    changed = replace(product, name=name + " Sours")
    assert verified_size(chain, changed) is None
    if pieces > 3 and "50" not in name:
        assert observed_measures(chain, replace(fixed, name=changed.name)).get("ud") != Decimal(
            pieces
        )


def test_liquid_food_colours_have_one_measured_volume_per_tube():
    p = ProductObservation(
        "10003121",
        "Colorante alimentario 18 g Vahiné",
        None,
        "url",
        "section",
        Decimal("0.018"),
        "kg",
        1,
        Decimal("2.79"),
        None,
    )
    fixed = _quality_checked(p, chain_code="alimerka")
    assert (fixed.base_quantity, fixed.base_unit, fixed.pack_count) == (Decimal("0.006"), "l", 3)
    assert observed_measures("alimerka", fixed) == {"l": Decimal("0.018"), "ud": Decimal("3")}
    assert verified_size("alimerka", replace(p, sku="other")) is None
