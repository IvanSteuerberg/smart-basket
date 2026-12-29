"""Narrow exceptions verified against archived listings and package photos on 2026-12-29."""

from decimal import Decimal

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.sizes import product_measures, size_text

type Size = tuple[Decimal, str, int]
type Reading = tuple[Decimal | None, str | None, int]

# (Chain, SKU) -> exact label, packaging, misread size and verified sale format.
# A different observation must go through the ordinary parser without an override.
_VERIFIED: dict[tuple[str, str], tuple[str, str | None, Reading, Size]] = {
    # Gadis gives the price per physical roll. The larger count is a comparison.
    ("gadis", "3170143"): (
        "Papel cocina IFA SABE blanco compacto 2 capas 3=6 rollos",
        None,
        (Decimal("6"), "ud", 1),
        (Decimal("3"), "ud", 1),
    ),
    ("gadis", "3170184"): (
        "Papel cocina FOXY mega 3  2=6 unidades",
        None,
        (Decimal("6"), "ud", 1),
        (Decimal("2"), "ud", 1),
    ),
    # Lupa's archived unit rates confirm the full packs, drained weights and bonus volume.
    ("lupa", "166283"): (
        "Maiz Alteza Dulce En Grano P-6 Unid X 70 Grs Fa 420Grs P.e.",
        None,
        (Decimal("0.07"), "kg", 1),
        (Decimal("0.07"), "kg", 6),
    ),
    ("lupa", "37370"): (
        "Yogur Danone Activia Natural Edulcorado 0% Pack 8 Undx120 Gr",
        None,
        (Decimal("0.12"), "kg", 1),
        (Decimal("0.12"), "kg", 8),
    ),
    ("lupa", "140467"): (
        "Fruta + Leche D.simon Multifrutas Pack-3 Un.x 330 Ml.",
        None,
        (Decimal("0.33"), "l", 1),
        (Decimal("0.33"), "l", 3),
    ),
    ("lupa", "195434"): (
        "Filete De Panga Froxa Bolsa Kilo (120/170 Grs) 800 Grs P.e.",
        None,
        (Decimal("0.17"), "kg", 1),
        (Decimal("0.8"), "kg", 1),
    ),
    ("lupa", "50016"): (
        "Pan Tiernecito 100% Integral 50 Grs X 8 Unds.",
        None,
        (Decimal("0.05"), "kg", 1),
        (Decimal("0.05"), "kg", 8),
    ),
    ("lupa", "752137"): (
        "Limpiador Don Limpio Baño 1,3+0,2 Litros",
        None,
        (Decimal("0.2"), "l", 1),
        (Decimal("1.5"), "l", 1),
    ),
    ("lupa", "752138"): (
        "Limpiador Don Limpio Superficies Delicadas 1,3+0,2 Litros",
        None,
        (Decimal("0.2"), "l", 1),
        (Decimal("1.5"), "l", 1),
    ),
    # Froiz ratios and pack photos confirm capsule counts and net weight, not protein.
    ("froiz", "54745"): (
        "Café Dolce Gusto con leche pack 3 u cápsulas 48 u",
        None,
        (Decimal("1"), "ud", 3),
        (Decimal("48"), "ud", 1),
    ),
    ("froiz", "69119"): (
        "Queso Cottage Margui 0% materia grasa 25 g de proteína 200 g",
        None,
        (Decimal("0.025"), "kg", 1),
        (Decimal("0.2"), "kg", 1),
    ),
    ("froiz", "8259"): (
        "Café Dolce Gusto intenso pack 3 48 u",
        None,
        (Decimal("1"), "ud", 3),
        (Decimal("48"), "ud", 1),
    ),
    # ECI photos distinguish dosage from contents and rolls from individual bags.
    ("elcorteingles", "B001020743000943"): (
        (
            "Zentrum Omega 3 Cardio Plus contribuye al funcionamiento normal del corazón "
            "700 EPA/ 500 DHA Toma 1-2 cápsulas YNSADIET"
        ),
        "Envase | 60 Cápsulas",
        (Decimal("2"), "ud", 1),
        (Decimal("60"), "ud", 1),
    ),
    ("elcorteingles", "B001021911600183"): (
        "Recambio bolsas higiénicas para perros multicolor 8 rollos x 20 VITAKRAFT",
        None,
        (Decimal("8"), "ud", 1),
        (Decimal("20"), "ud", 8),
    ),
    # Carrefour photos confirm the portions per pack and the four-cone box.
    ("carrefour", "queso-azul-roquefort-societe-pack-de-4-cunas-de-25-g-societe-carrefour"): (
        "Queso azul roquefort Societé pack de 4 cuñas de 25 g",
        None,
        (Decimal("0.025"), "kg", 1),
        (Decimal("0.025"), "kg", 4),
    ),
    ("carrefour", "chocolate-negro-70-lindt-excellence-pack-de-2-tabletas-de-100-g-carrefour"): (
        "Chocolate negro 70% Lindt Excellence pack de 2 tabletas de 100 g.",
        None,
        (Decimal("0.1"), "kg", 1),
        (Decimal("0.1"), "kg", 2),
    ),
    ("carrefour", "base-de-pizza-la-cocinera-pack-de-4-bases-de-130-g-carrefour"): (
        "Base de pizza La Cocinera pack de 4 bases de 130 g.",
        None,
        (Decimal("0.13"), "kg", 1),
        (Decimal("0.13"), "kg", 4),
    ),
    ("carrefour", "cono-white-kinder-bueno-4-d-carrefour"): (
        "Cono white Kinder Bueno 4 d.",
        None,
        (None, None, 1),
        (Decimal("4"), "ud", 1),
    ),
    # The ten paper doilies are counted, despite a shelf rate implying ten grams.
    ("elcorteingles", "B001028024500143"): (
        "Rodal blanco 25 cm P&H",
        "Estuche | 10 Unidades",
        (Decimal("0.01"), "kg", 1),
        (Decimal("10"), "ud", 1),
    ),
    ("elcorteingles", "B001028024500168"): (
        "Rodal blanco 35 cm P&H",
        "Estuche | 10 Unidades",
        (Decimal("0.01"), "kg", 1),
        (Decimal("10"), "ud", 1),
    ),
    # The clock tray has one grape for each hour.
    ("mercadona", "3322"): (
        "Uva blanca sin semillas Nochevieja reloj",
        "Bandeja",
        (Decimal("1"), "ud", 1),
        (Decimal("12"), "ud", 1),
    ),
}


def verified_size(chain: str, product: ProductObservation) -> Size | None:
    rule = _VERIFIED.get((chain, product.sku))
    if rule is None:
        return None
    name, packaging, expected, verified = rule
    if product.name != name or product.packaging != packaging:
        return None
    size = product.base_quantity, product.base_unit, product.pack_count
    return verified if size == expected else None


# The photos give the total pieces in each weighed package, across all inner boxes.
_PIECES: dict[tuple[str, str], tuple[str, str | None, Size, Decimal]] = {
    ("alimerka", "10009720"): (
        "Café con leche 160 g. pack 3 Nescafé Dolce Gusto",
        None,
        (Decimal("0.16"), "kg", 3),
        Decimal("48.0000"),
    ),
    ("elcorteingles", "B001018850102288"): (
        "Burger vegana de calabacín asado con tomate seco y albahaca BETTER BALANCE",
        "Envase | 160 G",
        (Decimal("0.16"), "kg", 1),
        Decimal("2.0000"),
    ),
    ("elcorteingles", "B001013323205032"): (
        "Té rojo pu erh imperial 15 pirámides CLUB DEL GOURMET",
        "Estuche | 33,75 G",
        (Decimal("0.0338"), "kg", 1),
        Decimal("15.0000"),
    ),
}


def observed_measures(chain: str, product: ProductObservation) -> dict[str, Decimal]:
    """Retain the stated weight when the pack also has a verified piece count."""
    return measures_for_sku(
        chain,
        product.sku,
        product.name,
        product.packaging,
        product.base_quantity,
        product.base_unit,
        product.pack_count,
    )


def measures_for_sku(
    chain: str,
    sku: str,
    name: str,
    packaging: str | None,
    quantity: Decimal | None,
    unit: str | None,
    packs: int,
) -> dict[str, Decimal]:
    """Use the same verified counts at ingestion and when rebuilding comparable sizes."""
    size = quantity, unit, packs
    measures = product_measures(*size, size_text(chain, name, packaging), packaging)
    rule = _PIECES.get((chain, sku))
    if rule and (name, packaging, size) == rule[:3]:
        measures["ud"] = rule[3]
    return measures
