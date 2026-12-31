"""Guard the reviewed formats at the shared ingestion boundary."""

from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal

import pytest

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.sizes import comparable_size
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_sizes import (
    _NAMES,
    _PIECES,
    _VERIFIED,
    measures_for_sku,
    observed_measures,
    verified_name,
    verified_size,
)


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
    ("chain", "sku", "unit", "total", "packs"),
    [
        ("alcampo", "aneto-caldo-pollo-4-uds-1-l-alcampo", "l", "4", 4),
        (
            "alcampo",
            "biogoret-caldo-verduras-ecologico-biogoret-6-uds-x-66-g-alcampo",
            "kg",
            "0.066",
            6,
        ),
        (
            "alcampo",
            "calvo-atun-claro-aceite-girasol-lata-pack-6-uds-52-g-alcampo",
            "kg",
            "0.312",
            6,
        ),
        ("alcampo", "calvo-atun-claro-aceite-girasol-pack-3-uds-52-g-alcampo", "kg", "0.156", 3),
        (
            "alcampo",
            "calvo-atun-claro-aceite-vegetal-lata-pack-6-uds-52-g-alcampo",
            "kg",
            "0.312",
            6,
        ),
        ("alcampo", "gigante-verde-maiz-dulce-3-uds-160-g-alcampo", "kg", "0.48", 3),
        (
            "alcampo",
            "kit-kat-barritas-galleta-cubiertas-chocolate-pack-5-uds-41-5-g-alcampo",
            "kg",
            "0.2075",
            5,
        ),
        (
            "alcampo",
            "mars-barritas-chocolate-rellenas-caramelo-5-uds-45-g-alcampo",
            "kg",
            "0.225",
            5,
        ),
        (
            "alcampo",
            "nocilla-cookies-galletas-gotas-chocolate-rellenas-crema-cacao-"
            "avellanas-6-uds-20-g-alcampo",
            "kg",
            "0.12",
            6,
        ),
        ("alcampo", "producto-alcampo-gelatina-laminas-9-x-17-g-alcampo", "kg", "0.017", 1),
        (
            "alcampo",
            "pur-natur-yogur-natural-ecologico-pack-6-purnatur-125-g-alcampo",
            "kg",
            "0.75",
            6,
        ),
        ("alcampo", "solan-cabras-agua-mineral-pack-6-uds-2-l-alcampo", "l", "12", 6),
        (
            "alcampo",
            "st-dalfour-mermeladas-variadas-fresa-melocoton-ciruela-naranja-4-uds-28-g-alcampo",
            "kg",
            "0.112",
            4,
        ),
        ("alcampo", "twix-barritas-chocolate-caramelo-5-uds-50-g-alcampo", "kg", "0.25", 5),
        (
            "alcampo",
            "twix-barritas-chocolate-caramelo-galleta-10-uds-50-g-alcampo",
            "kg",
            "0.5",
            10,
        ),
        (
            "alcampo",
            "vaca-que-rie-queso-fundido-colines-bastoncitos-pan-untar-vaca-"
            "que-rie-palitos-35-g-pack-8-uds-alcampo",
            "kg",
            "0.28",
            8,
        ),
        ("alcampo", "velarte-snacks-pan-pipas-4-uds-40-g-alcampo", "kg", "0.16", 4),
        ("alimerka", "10004884", "ud", "168", 3),
        ("alimerka", "10009014", "ud", "208", 4),
        ("alimerka", "10016585", "kg", "0.3", 6),
        ("alimerka", "10020100", "ud", "216", 4),
        ("alimerka", "757065", "kg", "0.192", 6),
        (
            "carrefour",
            "aceitunas-verdes-rellenas-de-anchoa-la-espanola-sin-gluten-3-pack-de-50-g-carrefour",
            "kg",
            "0.15",
            3,
        ),
        (
            "carrefour",
            "panuelos-con-crema-hidratante-4-capas-cream-foxy-10-ud-foxy-cream-carrefour",
            "ud",
            "80",
            10,
        ),
        ("elcorteingles", "B001018821304278", "kg", "0.6", 6),
        ("elcorteingles", "B001028010310846", "ud", "50", 2),
        ("elcorteingles", "B001028012205671", "ud", "152", 2),
        ("elcorteingles", "B001028013400347", "ud", "70", 2),
        ("elcorteingles", "B001028013400354", "ud", "70", 2),
        ("elcorteingles", "B001055750600920", "ud", "10", 1),
        ("elcorteingles", "B001055761400526", "ud", "15", 1),
        ("froiz", "44346", "kg", "0.08", 5),
        ("froiz", "49293", "kg", "0.312", 6),
        ("froiz", "5464", "kg", "0.12", 6),
        ("lupa", "120419", "kg", "0.105", 1),
        ("lupa", "134337", "kg", "0.16", 1),
        ("lupa", "134355", "kg", "0.24", 1),
        ("lupa", "135574", "kg", "0.222", 1),
        ("lupa", "153086", "kg", "0.4", 4),
        ("lupa", "171148", "kg", "0.144", 3),
        ("lupa", "17336", "l", "1.98", 6),
        ("lupa", "200814", "kg", "0.555", 3),
        ("lupa", "27188", "kg", "1", 1),
        ("lupa", "36699", "kg", "0.222", 1),
        ("lupa", "446174", "l", "1.5", 6),
        ("lupa", "50889", "kg", "0.36", 8),
        ("alimerka", "10032799", "kg", "0.24", 2),
        ("elcorteingles", "B001018017000839", "kg", "0.180", 1),
        ("elcorteingles", "B001018040601256", "kg", "0.130", 1),
        ("elcorteingles", "B001018034901910", "kg", "0.300", 1),
        ("elcorteingles", "B001018014100244", "kg", "0.0192", 1),
        ("elcorteingles", "B001020630900213", "kg", "0.128", 4),
        ("elcorteingles", "B001020608600167", "kg", "0.156", 1),
        ("elcorteingles", "B001020616300966", "l", "0.25", 1),
        ("elcorteingles", "B001049513700697", "ud", "3", 1),
        ("elcorteingles", "B001049513700705", "ud", "3", 1),
        ("elcorteingles", "B001049513700713", "ud", "3", 1),
        ("elcorteingles", "B001049514403168", "l", "0.1", 1),
        ("elcorteingles", "B001049514403176", "l", "0.1", 1),
        ("elcorteingles", "B001049514403275", "l", "0.3", 1),
        ("elcorteingles", "B001049510206854", "kg", "0.105", 1),
        ("elcorteingles", "B001028023802169", "ud", "6", 1),
        ("elcorteingles", "B001028023802201", "ud", "6", 1),
        ("alimerka", "10029719", "ud", "300", 3),
        ("elcorteingles", "B001018041200249", "kg", "0.17", 1),
        ("elcorteingles", "B001055760723696", "l", "0.15", 5),
        ("elcorteingles", "B001028025400434", "ud", "5", 1),
        ("elcorteingles", "B001028025300147", "ud", "300", 3),
        ("elcorteingles", "B001049510205625", "kg", "0.207", 1),
        ("elcorteingles", "B001049511109040", "kg", "2.5", 1),
        ("elcorteingles", "B001049510407148", "kg", "0.28", 4),
        ("elcorteingles", "B001018010300178", "l", "0.3", 1),
        ("elcorteingles", "B001013326600569", "kg", "0.3", 1),
        ("dia", "65654", "ud", "50.0000", 5),
        ("alimerka", "10002265", "kg", "0.0560", 4),
        ("gadis", "2635180", "ud", "1.0000", 1),
        ("lupa", "731199", "l", "1.75", 1),
        ("elcorteingles", "B001018850400260", "kg", "0.440", 2),
        ("elcorteingles", "B001018850400278", "kg", "0.420", 2),
        ("elcorteingles", "B001018045101435", "l", "0.4", 4),
        ("elcorteingles", "B001018823401270", "ud", "8", 1),
        ("elcorteingles", "B001018823400652", "ud", "8", 1),
        ("elcorteingles", "B001020748705660", "ud", "15", 1),
        ("elcorteingles", "B001028023802185", "ud", "6.0000", 1),
        ("elcorteingles", "B001028023802227", "ud", "3", 1),
        ("elcorteingles", "B001028024500184", "ud", "5.0000", 1),
        ("alcampo", "don-simon-nectar-naranja-20-cl-alcampo", "l", "1.2", 6),
        (
            "alcampo",
            "legado-iberico-pozo-maletin-15-sobres-50-g-paleta-cebo-iberica-50-raza-"
            "iberica-cortada-lonchas-750-g-alcampo",
            "kg",
            "0.7500",
            15,
        ),
        ("alcampo", "ribeto-cuna-queso-puro-oveja-ribeto-75-g-alcampo", "kg", "0.3750", 1),
        ("elcorteingles", "B001020631000138", "kg", "0.0140", 1),
        ("froiz", "2198", "ud", "1", 1),
        ("froiz", "49054", "ud", "1", 1),
        ("elcorteingles", "B001049511603638", "ud", "1", 1),
        ("dia", "273674", "ud", "300", 3),
        ("mercadona", "49116", "ud", "300", 3),
        (
            "carrefour",
            "pilas-alcalinas-carrefour-itech-aaa-lr03-paquete-32-carrefour",
            "ud",
            "32.0000",
            1,
        ),
        ("gadis", "3170166", "ud", "2.0000", 1),
        ("elcorteingles", "B001049511601400", "ud", "120.0000", 8),
        ("elcorteingles", "B001049511603182", "ud", "400.0000", 20),
        ("elcorteingles", "B001021911600043", "ud", "80.0000", 4),
        ("elcorteingles", "B001020631000104", "kg", "0.0140", 1),
        ("elcorteingles", "B001028030201199", "ud", "3.0000", 1),
        ("elcorteingles", "B001028030201181", "ud", "3.0000", 1),
        ("elcorteingles", "B001013333702770", "kg", "0.0250", 1),
        ("elcorteingles", "B001013301501261", "kg", "0.1300", 1),
        ("elcorteingles", "B001055760721005", "l", "0.0800", 1),
        ("elcorteingles", "B001055760721526", "l", "0.1200", 1),
        ("aldi", "703600", "ud", "24", 1),
        ("dia", "302570", "kg", "0.0640", 1),
        ("froiz", "7594", "kg", "0.0640", 1),
        ("alcampo", "helios-tomate-untar-2-uds-140-g-alcampo", "kg", "0.2800", 2),
        ("alimerka", "10016664", "ud", "20.0000", 1),
        ("alimerka", "10016880", "ud", "20.0000", 1),
        ("gadis", "2610288", "ud", "20.0000", 1),
        ("lupa", "703034", "ud", "30.0000", 1),
        ("elcorteingles", "B001020631000849", "kg", "0.0560", 1),
        ("froiz", "10498", "kg", "0.0560", 1),
        ("elcorteingles", "B001020620100246", "ud", "1.0000", 1),
        ("alcampo", "codan-rooly-bollitos-rellenos-cacao-4-uds-x-152-g-alcampo", "kg", "0.152", 4),
        ("alimerka", "10023303", "l", "0.0300", 1),
        ("alcampo", "barrita-candeal-90g-panalia-alcampo", "kg", "0.1100", 1),
        ("alcampo", "carmencita-comino-molido-carmencita-45-g-alcampo", "kg", "0.2050", 1),
        ("alcampo", "gvtarra-macedonia-verduras-400-g-alcampo", "kg", "0.4500", 1),
        ("alcampo", "calidad-extra-chirimoyas-peso-750g-alcampo", "kg", "1.0000", 1),
        (
            "alcampo",
            "tierra-sabor-cochinillo-fresco-por-medios-especial-asados-horno-1875g-alcampo",
            "kg",
            "2.5000",
            1,
        ),
        ("gadis", "5450103", "kg", "0.0560", 4),
        ("gadis", "6295901", "l", "0.0120", 1),
        ("lupa", "767040", "l", "0.7500", 1),
        ("lupa", "772002", "ud", "144.0000", 18),
        ("lupa", "772000", "ud", "96.0000", 12),
        ("lupa", "772058", "ud", "105.0000", 15),
        ("lupa", "772009", "ud", "100.0000", 10),
        ("alimerka", "852008", "ud", "105.0000", 15),
        ("elcorteingles", "B001028022400635", "ud", "105.0000", 15),
        ("gadis", "3150578", "ud", "192.0000", 24),
        ("dia", "100360", "ud", "72.0000", 8),
        ("lupa", "772018", "ud", "72.0000", 8),
        ("alimerka", "10024737", "ud", "72.0000", 8),
        ("dia", "271743", "kg", "0.0980", 1),
        ("alimerka", "10032523", "ud", "90.0000", 10),
        ("elcorteingles", "B001028022401831", "ud", "105.0000", 15),
        (
            "carrefour",
            "panuelos-collection-kleenex-15-ud-kleenex-collection-carrefour",
            "ud",
            "105.0000",
            15,
        ),
        ("dia", "65608", "kg", "0.0700", 5),
        ("dia", "244500", "ud", "200", 1),
        ("carrefour", "panuelo-hot-dog-1-ud-carrefour", "kg", "0.100", 1),
        ("alimerka", "10025879", "ud", "50", 1),
        ("lupa", "177003", "kg", "0.450", 1),
        ("froiz", "4366", "l", "0.012", 1),
        ("froiz", "4367", "l", "0.012", 1),
        ("froiz", "4368", "l", "0.012", 1),
        ("froiz", "10249", "ud", "400", 10),
        ("elcorteingles", "B001028025300154", "ud", "400", 10),
        ("froiz", "23469", "ud", "300", 3),
        ("elcorteingles", "B001018014100400", "kg", "0.032", 1),
        ("elcorteingles", "B001028010310234", "ud", "25", 1),
    ],
)
def test_checked_package_totals_and_exact_reading_guards(chain, sku, unit, total, packs):
    name, packaging, (quantity, reading_unit, count), _ = _VERIFIED[chain, sku]
    product = ProductObservation(
        sku=sku,
        name=name,
        packaging=packaging,
        url=None,
        category_code="",
        base_quantity=quantity,
        base_unit=reading_unit,
        pack_count=count,
        price=Decimal("3.29"),
        price_per_unit=Decimal("9.99"),
    )
    fixed = _quality_checked(product, chain_code=chain)
    assert fixed.base_unit == unit
    assert fixed.pack_count == packs
    assert fixed.base_quantity * packs == Decimal(total)
    assert fixed.price == product.price
    assert fixed.price_per_unit == (product.price / Decimal(total)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP
    )
    assert observed_measures(chain, fixed)[unit] == Decimal(total)
    assert fixed.name == _NAMES.get((chain, sku), product.name)
    different = replace(product, name=name + " mini")
    assert verified_name(chain, different) == different.name
    assert verified_name(chain, replace(product, pack_count=count + 1)) == name
    assert _quality_checked(fixed, chain_code=chain) == fixed
    assert verified_size(chain, fixed) is None
    assert verified_size("other", product) is None
    assert verified_size(chain, replace(product, sku="other")) is None
    assert verified_size(chain, replace(product, name=name + " mini")) is None
    assert verified_size(chain, replace(product, packaging="new")) is None
    assert (
        verified_size(chain, replace(product, base_unit="kg" if reading_unit == "ud" else "ud"))
        is None
    )
    assert verified_size(chain, replace(product, base_quantity=Decimal("999"))) is None
    assert verified_size(chain, replace(product, pack_count=count + 1)) is None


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


@pytest.mark.parametrize(
    ("sku", "unit", "amount"),
    [
        ("B001018014100244", "ud", "24.0000"),
        ("B001049513700697", "l", "0.0024"),
        ("B001049513700705", "l", "0.0108"),
        ("B001049513700713", "l", "0.0141"),
    ],
)
def test_secondary_measure_requires_the_verified_format(sku, unit, amount):
    chain = "elcorteingles"
    name, packaging, _, size = _VERIFIED[chain, sku]
    assert measures_for_sku(chain, sku, name, packaging, *size)[unit] == Decimal(amount)
    assert measures_for_sku(chain, sku, name, "new", *size).get(unit) != Decimal(amount)


@pytest.mark.parametrize(
    ("chain", "sku", "secondary", "total"),
    [
        ("elcorteingles", "B001020620100246", "kg", "0.0350"),
        ("elcorteingles", "B001028010310234", "l", "1.1970"),
        ("elcorteingles", "B001018823401270", "kg", "0.8"),
        ("elcorteingles", "B001018823400652", "kg", "0.8"),
        ("elcorteingles", "B001020631000138", "ud", "10"),
        ("alimerka", "10002265", "ud", "40"),
    ],
)
def test_reviewed_count_or_weight_is_kept_only_for_the_same_pack(chain, sku, secondary, total):
    name, packaging, _, size = _VERIFIED[chain, sku]
    assert measures_for_sku(chain, sku, name, packaging, *size)[secondary] == Decimal(total)
    assert measures_for_sku(chain, sku, name + " reformulated", "New", *size).get(
        secondary
    ) != Decimal(total)


@pytest.mark.parametrize(
    ("chain", "sku", "weight", "pieces"),
    [
        ("elcorteingles", "B001020631000104", "0.0140", 10),
        ("dia", "302570", "0.0640", 46),
        ("froiz", "7594", "0.0640", 46),
        ("elcorteingles", "B001020631000849", "0.0560", 40),
        ("froiz", "10498", "0.0560", 40),
        ("lupa", "37489", "0.0140", 10),
        ("lupa", "12815", "0.0560", 40),
        ("carrefour", "panuelo-hot-dog-1-ud-carrefour", "0.100", 1),
        ("mercadona", "42385", "0.3900", 30),
        ("mercadona", "17815", "0.3880", 25),
    ],
)
def test_pieces_require_matching_mass_and_label(chain, sku, weight, pieces):
    label, packaging, _, _ = _PIECES[chain, sku]
    result = measures_for_sku(chain, sku, label, packaging, Decimal(weight), "kg", 1)
    assert result == {"kg": Decimal(weight), "ud": Decimal(pieces)}
    other = measures_for_sku(chain, sku, "Other", None, Decimal(weight), "kg", 1)
    assert other.get("ud") != pieces


def test_saffron_uses_the_full_declared_pack_for_the_small_package_check():
    product = ProductObservation(
        sku="B001018014101002",
        name="Azafrán molido pack 4 POTE",
        packaging="Envases | 0,2 G",
        url=None,
        category_code="",
        base_quantity=Decimal("0.0002"),
        base_unit="kg",
        pack_count=4,
        price=Decimal("5.65"),
        price_per_unit=Decimal("7062.50"),
    )
    fixed = _quality_checked(product, chain_code="elcorteingles")
    assert fixed.packaging == "4 x 0,2 g"
    assert fixed.price_per_unit == Decimal("7062.50")
    assert observed_measures("elcorteingles", fixed)["kg"] == Decimal("0.0008")
    assert _quality_checked(fixed, chain_code="elcorteingles") == fixed
    assert verified_size("elcorteingles", replace(product, pack_count=1)) is None
