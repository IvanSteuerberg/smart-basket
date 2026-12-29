"""Guard the reviewed formats at the shared ingestion boundary."""

from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

import pytest

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.sizes import comparable_size
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_sizes import observed_measures, verified_size


@pytest.mark.parametrize(
    ("chain", "sku", "name", "packaging", "before", "after"),
    [
        (
            "gadis",
            "3170143",
            "Papel cocina IFA SABE blanco compacto 2 capas 3=6 rollos",
            None,
            ("6", "ud", 1),
            ("3", "ud", 1),
        ),
        (
            "gadis",
            "3170184",
            "Papel cocina FOXY mega 3  2=6 unidades",
            None,
            ("6", "ud", 1),
            ("2", "ud", 1),
        ),
        (
            "lupa",
            "166283",
            "Maiz Alteza Dulce En Grano P-6 Unid X 70 Grs Fa 420Grs P.e.",
            None,
            ("0.07", "kg", 1),
            ("0.07", "kg", 6),
        ),
        (
            "lupa",
            "37370",
            "Yogur Danone Activia Natural Edulcorado 0% Pack 8 Undx120 Gr",
            None,
            ("0.12", "kg", 1),
            ("0.12", "kg", 8),
        ),
        (
            "lupa",
            "140467",
            "Fruta + Leche D.simon Multifrutas Pack-3 Un.x 330 Ml.",
            None,
            ("0.33", "l", 1),
            ("0.33", "l", 3),
        ),
        (
            "lupa",
            "195434",
            "Filete De Panga Froxa Bolsa Kilo (120/170 Grs) 800 Grs P.e.",
            None,
            ("0.17", "kg", 1),
            ("0.8", "kg", 1),
        ),
        (
            "lupa",
            "50016",
            "Pan Tiernecito 100% Integral 50 Grs X 8 Unds.",
            None,
            ("0.05", "kg", 1),
            ("0.05", "kg", 8),
        ),
        (
            "lupa",
            "752137",
            "Limpiador Don Limpio Baño 1,3+0,2 Litros",
            None,
            ("0.2", "l", 1),
            ("1.5", "l", 1),
        ),
        (
            "lupa",
            "752138",
            "Limpiador Don Limpio Superficies Delicadas 1,3+0,2 Litros",
            None,
            ("0.2", "l", 1),
            ("1.5", "l", 1),
        ),
        (
            "froiz",
            "54745",
            "Café Dolce Gusto con leche pack 3 u cápsulas 48 u",
            None,
            ("1", "ud", 3),
            ("48", "ud", 1),
        ),
        (
            "froiz",
            "69119",
            "Queso Cottage Margui 0% materia grasa 25 g de proteína 200 g",
            None,
            ("0.025", "kg", 1),
            ("0.2", "kg", 1),
        ),
        (
            "froiz",
            "8259",
            "Café Dolce Gusto intenso pack 3 48 u",
            None,
            ("1", "ud", 3),
            ("48", "ud", 1),
        ),
        (
            "elcorteingles",
            "B001020743000943",
            "Zentrum Omega 3 Cardio Plus contribuye al funcionamiento normal del corazón "
            "700 EPA/ 500 DHA Toma 1-2 cápsulas YNSADIET",
            "Envase | 60 Cápsulas",
            ("2", "ud", 1),
            ("60", "ud", 1),
        ),
        (
            "elcorteingles",
            "B001021911600183",
            "Recambio bolsas higiénicas para perros multicolor 8 rollos x 20 VITAKRAFT",
            None,
            ("8", "ud", 1),
            ("20", "ud", 8),
        ),
        (
            "carrefour",
            "queso-azul-roquefort-societe-pack-de-4-cunas-de-25-g-societe-carrefour",
            "Queso azul roquefort Societé pack de 4 cuñas de 25 g",
            None,
            ("0.025", "kg", 1),
            ("0.025", "kg", 4),
        ),
        (
            "carrefour",
            "chocolate-negro-70-lindt-excellence-pack-de-2-tabletas-de-100-g-carrefour",
            "Chocolate negro 70% Lindt Excellence pack de 2 tabletas de 100 g.",
            None,
            ("0.1", "kg", 1),
            ("0.1", "kg", 2),
        ),
        (
            "carrefour",
            "base-de-pizza-la-cocinera-pack-de-4-bases-de-130-g-carrefour",
            "Base de pizza La Cocinera pack de 4 bases de 130 g.",
            None,
            ("0.13", "kg", 1),
            ("0.13", "kg", 4),
        ),
        (
            "carrefour",
            "cono-white-kinder-bueno-4-d-carrefour",
            "Cono white Kinder Bueno 4 d.",
            None,
            (None, None, 1),
            ("4", "ud", 1),
        ),
        (
            "elcorteingles",
            "B001028024500143",
            "Rodal blanco 25 cm P&H",
            "Estuche | 10 Unidades",
            ("0.01", "kg", 1),
            ("10", "ud", 1),
        ),
        (
            "elcorteingles",
            "B001028024500168",
            "Rodal blanco 35 cm P&H",
            "Estuche | 10 Unidades",
            ("0.01", "kg", 1),
            ("10", "ud", 1),
        ),
        (
            "mercadona",
            "3322",
            "Uva blanca sin semillas Nochevieja reloj",
            "Bandeja",
            ("1", "ud", 1),
            ("12", "ud", 1),
        ),
    ],
)
def test_verified_size_and_price(chain, sku, name, packaging, before, after):
    product = ProductObservation(
        sku=sku,
        name=name,
        packaging=packaging,
        url=None,
        category_code="",
        base_quantity=Decimal(before[0]) if before[0] else None,
        base_unit=before[1],
        pack_count=before[2],
        price=Decimal("3.29"),
        price_per_unit=Decimal("9.99"),
    )
    fixed = _quality_checked(product, chain_code=chain)
    quantity, unit, count = Decimal(after[0]), after[1], after[2]
    assert (fixed.base_quantity, fixed.base_unit, fixed.pack_count) == (quantity, unit, count)
    assert fixed.price_per_unit == (product.price / (quantity * count)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    measures = observed_measures(chain, fixed)
    assert measures[unit] == quantity * count
    if unit != "ud" and count > 1:
        assert measures["ud"] == count
    if before[1] == "kg" and unit == "ud":
        assert "kg" not in measures
    assert _quality_checked(fixed, chain_code=chain) == fixed
    assert verified_size("other", product) is None
    assert verified_size(chain, replace(product, sku="other")) is None
    assert verified_size(chain, replace(product, name=name + " 2x")) is None
    assert verified_size(chain, replace(product, packaging="new")) is None
    assert verified_size(chain, replace(product, base_quantity=Decimal(99))) is None
    changed = replace(product, base_unit="l" if before[1] == "kg" else "kg")
    assert verified_size(chain, changed) is None
    assert verified_size(chain, replace(product, pack_count=7)) is None


@pytest.mark.parametrize(
    ("sku", "name", "packaging", "weight", "pieces"),
    [
        (
            "B001018850102288",
            "Burger vegana de calabacín asado con tomate seco y albahaca BETTER BALANCE",
            "Envase | 160 G",
            "0.1600",
            2,
        ),
        (
            "B001013323205032",
            "Té rojo pu erh imperial 15 pirámides CLUB DEL GOURMET",
            "Estuche | 33,75 G",
            "0.0338",
            15,
        ),
    ],
)
def test_eci_pieces_preserve_weight(sku, name, packaging, weight, pieces):
    product = ProductObservation(
        sku=sku,
        name=name,
        packaging=packaging,
        url=None,
        category_code="",
        base_quantity=Decimal(weight),
        base_unit="kg",
        pack_count=1,
        price=Decimal("4.40"),
        price_per_unit=None,
    )
    measures = observed_measures("elcorteingles", product)
    assert measures == {"kg": Decimal(weight), "ud": Decimal(pieces)}
    changed = replace(product, packaging="Envase | 200 G", base_quantity=Decimal("0.2"))
    assert observed_measures("elcorteingles", changed).get("ud") != pieces


def test_capsules_are_comparable_without_replacing_the_declared_weight():
    product = ProductObservation(
        sku="10009720",
        name="Café con leche 160 g. pack 3 Nescafé Dolce Gusto",
        packaging=None,
        url=None,
        category_code="",
        base_quantity=Decimal("0.16"),
        base_unit="kg",
        pack_count=3,
        price=Decimal("10.99"),
        price_per_unit=Decimal("22.90"),
    )
    measures = observed_measures("alimerka", product)
    assert measures == {"kg": Decimal("0.48"), "ud": Decimal(48)}
    stated = product.base_quantity, product.base_unit, product.pack_count
    assert comparable_size(stated, measures, "ud") == (Decimal(48), "ud", 1)
    assert comparable_size(stated, measures, "kg") == stated
    for changed in (
        replace(product, sku="other"),
        replace(product, name="Café con leche 160 g. pack 3"),
        replace(product, packaging="new"),
        replace(product, base_quantity=Decimal("0.15")),
        replace(product, pack_count=2),
    ):
        assert observed_measures("alimerka", changed).get("ud") != 48
    assert observed_measures("other", product).get("ud") != 48
