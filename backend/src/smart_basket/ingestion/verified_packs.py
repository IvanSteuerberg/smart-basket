"""Formats checked against Alcampo's December 2026 listings and matching packs.

A number next to a count can denote one item, half a twin bar, or the whole box.
Only use the listed size when the SKU, full label, packaging and parsed tuple match.
Keeping totals separate from counts avoids rounding eight 23.75 g rolls to 190.4 g.
"""

from decimal import Decimal
from typing import NamedTuple

type _Size = tuple[Decimal, str, int]


class ReviewedPack(NamedTuple):
    label: str
    parsed: _Size
    verified: _Size
    pieces: int
    title: str | None = None


ALCAMPO_PACKS: dict[str, ReviewedPack] = {
    "nakd-barritas-proteina-sabor-a-cereza-3-uds-45-g-alcampo": ReviewedPack(
        "NAKD Barritas de proteína sabor a cereza 3 uds. 45 g.",
        (Decimal("0.0450"), "kg", 1),
        (Decimal("0.0450"), "kg", 3),
        3,
    ),
    "avecrem-caldo-pescado-8-uds-100-g-alcampo": ReviewedPack(
        "AVECREM Caldo pescado 8 uds 100 g.",
        (Decimal("0.1000"), "kg", 1),
        (Decimal("0.0800"), "kg", 1),
        8,
        "AVECREM Caldo de pescado, 8 pastillas de 10 g",
    ),
    "auchan-queso-fresco-4-uds-62-5-g-producto-alcampo-alcampo": ReviewedPack(
        "AUCHAN Queso fresco 4 uds. 62,5 g. Producto Alcampo",
        (Decimal("0.0625"), "kg", 1),
        (Decimal("0.0625"), "kg", 4),
        4,
    ),
    "auchan-queso-fresco-bajo-contenido-sal-4-uds-62-5-g-producto-alcampo-alcampo": ReviewedPack(
        "AUCHAN Queso fresco bajo contenido de sal 4 uds. 62,5 g. Producto Alcampo",
        (Decimal("0.0625"), "kg", 1),
        (Decimal("0.0625"), "kg", 4),
        4,
    ),
    "piara-pate-atun-escabeche-solo-natural-2-ud-75-g-alcampo": ReviewedPack(
        "LA PIARA Paté de atún en escabeche Sólo Natural 2 ud 75 g.",
        (Decimal("0.0750"), "kg", 1),
        (Decimal("0.0750"), "kg", 2),
        2,
    ),
    "producto-alcampo-mini-panes-hamburguesa-8-uds-23-75-g-alcampo": ReviewedPack(
        "PRODUCTO ALCAMPO Mini panes de hamburguesa 8 uds. 23,75 g.",
        (Decimal("0.0238"), "kg", 1),
        (Decimal("0.1900"), "kg", 1),
        8,
    ),
    "knoppers-nut-bar-barritas-crema-leche-avellanas-5-uds-40-g-alcampo": ReviewedPack(
        "KNOPPERS Nut Bar Barritas con crema de leche y avellanas 5 uds. 40 g.",
        (Decimal("0.0400"), "kg", 1),
        (Decimal("0.0400"), "kg", 5),
        5,
    ),
    "kit-kat-barritas-galleta-cubiertas-chocolate-blanco-3-uds-41-5-g-alcampo": ReviewedPack(
        "KIT KAT Barritas de galleta cubiertas de chocolate blanco 3 uds. 41,5 g.",
        (Decimal("0.0415"), "kg", 1),
        (Decimal("0.0415"), "kg", 3),
        3,
    ),
    (
        "nocilla-cookies-galletas-confiteria-cacao-rellenas-crema-"
        "leche-avellanas-6-uds-20-g-alcampo"
    ): ReviewedPack(
        (
            "NOCILLA Cookies Galletas con confiteria de cacao, "
            "rellenas con crema leche con avellanas 6 uds. 20 g."
        ),
        (Decimal("0.0200"), "kg", 1),
        (Decimal("0.0200"), "kg", 6),
        6,
    ),
    (
        "principe-maxichoc-galletas-rellenas-doble-crema-chocolate-leche-pack-3-uds-250-g-alcampo"
    ): ReviewedPack(
        (
            "PRÍNCIPE Maxichoc Galletas rellenas de doble crema de "
            "chocolate con leche pack 3 uds. 250 g."
        ),
        (Decimal("0.2500"), "kg", 1),
        (Decimal("0.2500"), "kg", 3),
        3,
    ),
    "l-or-capsulas-20-uds-x-104-g-alcampo": ReviewedPack(
        "L`OR cápsulas 20 uds x 104 g.",
        (Decimal("0.1040"), "kg", 20),
        (Decimal("0.1040"), "kg", 1),
        20,
        "L'OR Café en cápsulas, 20 unidades (104 g en total)",
    ),
    "pompadour-infusion-cafe-verde-20-uds-2-2-g-alcampo": ReviewedPack(
        "POMPADOUR Infusión café verde 20 uds. 2,2 g.",
        (Decimal("0.0022"), "kg", 1),
        (Decimal("0.0440"), "kg", 1),
        20,
    ),
    "pompadour-infusion-hinojo-20-uds-40-g-alcampo": ReviewedPack(
        "POMPADOUR Infusión de hinojo 20 uds. de 40 g,",
        (Decimal("0.0400"), "kg", 20),
        (Decimal("0.0400"), "kg", 1),
        20,
        "POMPADOUR Infusión de hinojo, 20 bolsitas (40 g en total)",
    ),
    "pompadour-te-rojo-sabor-a-fresas-20-uds-35-g-alcampo": ReviewedPack(
        "POMPADOUR Té rojo con sabor a fresas 20 uds. de 35 g,",
        (Decimal("0.0350"), "kg", 20),
        (Decimal("0.0350"), "kg", 1),
        20,
        "POMPADOUR Té rojo con fresas, 20 bolsitas (35 g en total)",
    ),
    "pompadour-tila-25-uds-1-2-g-alcampo": ReviewedPack(
        "POMPADOUR Tila 25 uds. 1,2 g.",
        (Decimal("0.0012"), "kg", 1),
        (Decimal("0.0300"), "kg", 1),
        25,
    ),
    "almendro-barritas-almendra-a-sal-4-uds-x-84g-alcampo": ReviewedPack(
        "EL ALMENDRO Barritas de almendra a la sal 4 uds x 84g.",
        (Decimal("0.0840"), "kg", 4),
        (Decimal("0.0210"), "kg", 4),
        4,
        "EL ALMENDRO Barritas de almendra a la sal, 4 × 21 g",
    ),
    "bounty-barrittas-chocolate-leche-rellenas-coco-5-uds-28-5-g-alcampo": ReviewedPack(
        "BOUNTY Barrittas de chocolate con leche, rellenas de coco 5 uds 28,5 g.",
        (Decimal("0.0285"), "kg", 1),
        (Decimal("0.0570"), "kg", 5),
        5,
        "BOUNTY Barritas dobles de chocolate con leche rellenas de coco, 5 × 57 g",
    ),
    (
        "huesitos-barritas-chocolate-blanco-crujientes-relleno-sabor-nata-10-uds-20-g-alcampo"
    ): ReviewedPack(
        "HUESITOS Barritas de chocolate blanco, crujientes y con relleno sabor nata 10 uds. 20 g.",
        (Decimal("0.0200"), "kg", 1),
        (Decimal("0.0200"), "kg", 10),
        10,
    ),
    "kinder-sorpresa-huevos-chocolate-leche-pack-3-uds-20-g-alcampo": ReviewedPack(
        "KINDER Sorpresa Huevos de chocolate con leche pack de 3 uds. 20 g.",
        (Decimal("0.0200"), "kg", 1),
        (Decimal("0.0200"), "kg", 3),
        3,
    ),
    "kinder-sorpresa-huevos-chocolate-leche-pack-3-uds-63-g-alcampo": ReviewedPack(
        "KINDER Sorpresa Huevos de chocolate con leche pack de 3 uds. 63 g.",
        (Decimal("0.0630"), "kg", 1),
        (Decimal("0.0200"), "kg", 3),
        3,
        "KINDER Sorpresa Huevos de chocolate con leche, 3 × 20 g",
    ),
    "kinder-sorpresa-huevos-chocolate-sorpresa-pack-6-uds-20-g-alcampo": ReviewedPack(
        "KINDER Sorpresa Huevos de chocolate con sorpresa pack de 6 uds. 20 g.",
        (Decimal("0.0200"), "kg", 1),
        (Decimal("0.0200"), "kg", 6),
        6,
        "KINDER JOY Huevos con sorpresa, 6 × 20 g",
    ),
    "kit-kat-barritas-chocolate-leche-3-uds-41-5-g-alcampo": ReviewedPack(
        "KIT KAT Barritas de chocolate con leche 3 uds. 41,5 g.",
        (Decimal("0.0415"), "kg", 1),
        (Decimal("0.0415"), "kg", 3),
        3,
    ),
    "kit-kat-barritas-galleta-cubiertas-chocolate-negro-3-uds-41-5-g-alcampo": ReviewedPack(
        "KIT KAT Barritas de galleta cubiertas de chocolate negro 3 uds.41,5 g.",
        (Decimal("0.0415"), "kg", 1),
        (Decimal("0.0415"), "kg", 3),
        3,
    ),
    "mars-barra-chococaramelo-3-uds-45-g-alcampo": ReviewedPack(
        "MARS Barra chococaramelo 3 uds 45 g.",
        (Decimal("0.0450"), "kg", 1),
        (Decimal("0.0450"), "kg", 3),
        3,
    ),
    "nestle-extrafino-chocolate-leche-almendras-3-uds-123-g-alcampo": ReviewedPack(
        "NESTLÉ Extrafino Chocolate con leche y almendras 3 uds 123 g.",
        (Decimal("0.1230"), "kg", 1),
        (Decimal("0.1230"), "kg", 3),
        3,
    ),
    "producto-alcampo-barritas-chocolate-leche-16-uds-12-5-g-alcampo": ReviewedPack(
        "PRODUCTO ALCAMPO Barritas de chocolate con leche 16 uds. 12 ,5 g",
        (Decimal("0.0125"), "kg", 1),
        (Decimal("0.0125"), "kg", 16),
        16,
        "PRODUCTO ALCAMPO Barritas de chocolate con leche, 16 × 12,5 g",
    ),
    "producto-alcampo-tabletas-chocolate-leche-3-uds-150-g-alcampo": ReviewedPack(
        "PRODUCTO ALCAMPO Tabletas de chocolate con leche 3 uds. 150 g.",
        (Decimal("0.1500"), "kg", 1),
        (Decimal("0.1500"), "kg", 3),
        3,
    ),
    (
        "producto-alcampo-tabletas-chocolate-leche-almendras-troceadas-3-uds-150-g-alcampo"
    ): ReviewedPack(
        "PRODUCTO ALCAMPO Tabletas de chocolate con leche y almendras troceadas 3 uds. 150 g.",
        (Decimal("0.1500"), "kg", 1),
        (Decimal("0.1500"), "kg", 3),
        3,
    ),
    "snickers-barritas-chocolate-leche-rellenas-crema-cacahuete-5-uds-50-g-alcampo": ReviewedPack(
        "SNICKERS Barritas de chocolate con leche rellenas de crema de cacahuete 5 uds. 50 g.",
        (Decimal("0.0500"), "kg", 1),
        (Decimal("0.0500"), "kg", 5),
        5,
    ),
    "toblerone-barrita-chocolate-leche-miel-almendras-3-uds-100-g-alcampo": ReviewedPack(
        "TOBLERONE Barrita de chocolate con leche, miel y almendras 3 uds. 100 g.",
        (Decimal("0.1000"), "kg", 1),
        (Decimal("0.1000"), "kg", 3),
        3,
    ),
    (
        "snickers-barritas-chocolate-rellenas-crema-cacahuete-caramelo-3-uds-50-g-alcampo"
    ): ReviewedPack(
        "SNICKERS Barritas de chocolate rellenas de crema de cacahuete y caramelo 3 uds. 50 g.",
        (Decimal("0.0500"), "kg", 1),
        (Decimal("0.0500"), "kg", 3),
        3,
    ),
    "calvo-atun-aceite-oliva-lata-pack-3-uds-52-g-alcampo": ReviewedPack(
        "CALVO Atún en aceite de oliva lata pack de 3 uds. 52 g.",
        (Decimal("0.0520"), "kg", 1),
        (Decimal("0.0520"), "kg", 3),
        3,
    ),
    "calvo-atun-aceite-oliva-virgen-extra-72g-x-3-alcampo": ReviewedPack(
        "CALVO Atún en aceite de oliva virgen extra 72g X 3",
        (Decimal("0.0720"), "kg", 1),
        (Decimal("0.0720"), "kg", 3),
        3,
    ),
    (
        "calvo-atun-claro-aceite-oliva-contenido-reducido-sal-lata-pack-3-uds-52-g-alcampo"
    ): ReviewedPack(
        "CALVO Atún claro aceite de oliva con contenido reducido en sal lata pack de 3 uds.,52 g.",
        (Decimal("0.0520"), "kg", 1),
        (Decimal("0.0520"), "kg", 3),
        3,
    ),
    "calvo-atun-claro-aceite-oliva-virgen-extra-lata-pack-3-uds-52-g-alcampo": ReviewedPack(
        "CALVO Atún claro en aceite de oliva virgen extra lata de pack de 3 uds. 52 g",
        (Decimal("0.0520"), "kg", 1),
        (Decimal("0.0520"), "kg", 3),
        3,
    ),
    "calvo-atun-claro-aceite-oliva-vuelca-facil-lata-pack-3-uds-52-g-alcampo": ReviewedPack(
        "CALVO Atún claro en aceite de oliva, vuelca fácil lata pack de 3 uds 52 g.",
        (Decimal("0.0520"), "kg", 1),
        (Decimal("0.0520"), "kg", 3),
        3,
    ),
    "calvo-atun-claro-escabeche-lata-pack-3-uds-52-g-alcampo": ReviewedPack(
        "CALVO Atún claro en escabeche lata pack de 3 uds. 52 g.",
        (Decimal("0.0520"), "kg", 1),
        (Decimal("0.0520"), "kg", 3),
        3,
    ),
    "calvo-atun-claro-natural-sin-aceite-lata-pack-3-uds-56-g-alcampo": ReviewedPack(
        "CALVO Atún claro al natural sin aceite lata pack de 3 uds.56 g.",
        (Decimal("0.0560"), "kg", 1),
        (Decimal("0.0560"), "kg", 3),
        3,
    ),
    "calvo-mejillones-escabeche-l3-uds-40-g-alcampo": ReviewedPack(
        "CALVO Mejillones en escabeche l3 uds. 40 g.",
        (Decimal("0.0400"), "kg", 1),
        (Decimal("0.0400"), "kg", 3),
        3,
        "CALVO Mejillones en escabeche, 3 × 40 g",
    ),
    "orlando-tomate-frito-3-uds-212-g-alcampo": ReviewedPack(
        "ORLANDO Tomate frito 3 uds. 212 g.",
        (Decimal("0.2120"), "kg", 1),
        (Decimal("0.2120"), "kg", 3),
        3,
    ),
    "bonduelle-guisantes-natural-muy-finos-pack-3-uds-140-g-alcampo": ReviewedPack(
        "BONDUELLE Guisantes al natural muy finos pack 3 uds. 140 g",
        (Decimal("0.1400"), "kg", 1),
        (Decimal("0.1400"), "kg", 3),
        3,
    ),
    "carretilla-tomate-untar-2-uds-185-g-alcampo": ReviewedPack(
        "CARRETILLA Tomate para untar 2 uds. 185 g.",
        (Decimal("0.1850"), "kg", 1),
        (Decimal("0.1850"), "kg", 2),
        2,
    ),
    "producto-alcampo-champinon-laminado-3-uds-115-gr-alcampo": ReviewedPack(
        "PRODUCTO ALCAMPO Champiñón laminado 3 uds. 115 gr.",
        (Decimal("0.1150"), "kg", 1),
        (Decimal("0.1150"), "kg", 3),
        3,
    ),
    "producto-alcampo-guisantes-medianos-natural-3-uds-120-g-alcampo": ReviewedPack(
        "PRODUCTO ALCAMPO Guisantes medianos al natural 3 uds. 120 g.",
        (Decimal("0.1200"), "kg", 1),
        (Decimal("0.1200"), "kg", 3),
        3,
    ),
    "avecrem-pastillas-caldo-pollo-contenido-reducido-sal-18-uds-9-5-g-alcampo": ReviewedPack(
        "AVECREM Pastillas de caldo de pollo con contenido reducido en sal 18 uds. 9,5 g.",
        (Decimal("0.0095"), "kg", 1),
        (Decimal("0.1710"), "kg", 1),
        18,
    ),
    "calnort-pastillas-caldo-pollo-deshidratado-garantia-halal-12-uds-10-g-alcampo": ReviewedPack(
        "CALNORT Pastillas de caldo de pollo deshidratado, con garantia Halal 12 uds. 10 g.",
        (Decimal("0.0100"), "kg", 1),
        (Decimal("0.1200"), "kg", 1),
        12,
    ),
    (
        "calnort-pastillas-caldo-sabor-a-carne-garantia-halal-"
        "elaboradas-sin-gluten-12-uds-10-g-alcampo"
    ): ReviewedPack(
        (
            "CALNORT Pastillas de caldo con sabor a carne, garantia "
            "Halal y elaboradas sin gluten 12 uds. 10 g."
        ),
        (Decimal("0.0100"), "kg", 1),
        (Decimal("0.1200"), "kg", 1),
        12,
    ),
    "calnort-pastillas-caldo-vegetal-deshidratado-12-uds-x-120-g-alcampo": ReviewedPack(
        "CALNORT Pastillas de caldo vegetal deshidratado 12 uds x 120 g.",
        (Decimal("0.1200"), "kg", 12),
        (Decimal("0.1200"), "kg", 1),
        12,
        "CALNORT Pastillas de caldo vegetal deshidratado, 12 × 10 g",
    ),
    "gallina-blanca-sopinstant-consome-jerez-picatostes-3-uds-15-5-g-alcampo": ReviewedPack(
        "GALLINA BLANCA Sopinstant Consomé al Jerez con picatostes 3 uds. 15,5 g.",
        (Decimal("0.0155"), "kg", 1),
        (Decimal("0.0465"), "kg", 1),
        3,
    ),
    "gallina-blanca-sopinstant-crema-champinones-picatostes-3-uds-19-5-g-alcampo": ReviewedPack(
        "GALLINA BLANCA Sopinstant Crema de champiñones con picatostes 3 uds. 19,5 g.",
        (Decimal("0.0195"), "kg", 1),
        (Decimal("0.0585"), "kg", 1),
        3,
    ),
    "gallina-blanca-sopinstant-crema-esparragos-picatostes-3-uds-19-g-alcampo": ReviewedPack(
        "GALLINA BLANCA Sopinstant Crema de espárragos con picatostes 3 uds. 19 g.",
        (Decimal("0.0190"), "kg", 1),
        (Decimal("0.0570"), "kg", 1),
        3,
    ),
    "gallina-blanca-sopinstant-sopa-pollo-pasta-3-uds-17-g-alcampo": ReviewedPack(
        "GALLINA BLANCA Sopinstant Sopa de pollo con pasta 3 uds. 17 g.",
        (Decimal("0.0170"), "kg", 1),
        (Decimal("0.0510"), "kg", 1),
        3,
    ),
    "gallina-blanca-sopinstant-sopa-verduras-picatostes-3-uds-17-g-alcampo": ReviewedPack(
        "GALLINA BLANCA Sopinstant Sopa de verduras con picatostes 3 uds. 17 g.",
        (Decimal("0.0170"), "kg", 1),
        (Decimal("0.0510"), "kg", 1),
        3,
    ),
    (
        "knorr-cacitos-caldo-carne-ingredientes-naturales-sin-glutamato-4-uds-28-g-alcampo"
    ): ReviewedPack(
        "KNORR Cacitos de caldo de carne, con ingredientes naturales, sin glutamato 4 uds. 28 g.",
        (Decimal("0.0280"), "kg", 1),
        (Decimal("0.1120"), "kg", 1),
        4,
    ),
    (
        "knorr-cacitos-caldo-pollo-ingredientes-naturales-sin-glutamato-4-uds-28-g-alcampo"
    ): ReviewedPack(
        "KNORR Cacitos de caldo de pollo, con ingredientes naturales, sin glutamato 4 uds. 28 g.",
        (Decimal("0.0280"), "kg", 1),
        (Decimal("0.1120"), "kg", 1),
        4,
    ),
    "gallina-blanca-sopinstant-crema-pollo-picatostes-3-uds-21-g-alcampo": ReviewedPack(
        "GALLINA BLANCA Sopinstant Crema de pollo con picatostes 3 uds. 21 g.",
        (Decimal("0.0210"), "kg", 1),
        (Decimal("0.0630"), "kg", 1),
        3,
    ),
    "sagra-doble-malta-pack-cerveza-extra-4-uds-33-cl-vaso-alcampo": ReviewedPack(
        "LA SAGRA Doble malta pack de cerveza extra 4 uds 33 cl. + vaso",
        (Decimal("0.3300"), "l", 1),
        (Decimal("0.3300"), "l", 4),
        4,
    ),
    "cellislim-infusion-vientre-plano-cellislim-20-uds-x-30-g-alcampo": ReviewedPack(
        "CELLISLIM Infusión vientre plano CELLISLIM 20 uds x 30 g.",
        (Decimal("0.0300"), "kg", 20),
        (Decimal("0.0300"), "kg", 1),
        20,
        "CELLISLIM Infusión vientre plano, 20 bolsitas (30 g en total)",
    ),
    "cuetara-bizcochito-crema-4-uds-29-g-alcampo": ReviewedPack(
        "CUETARA Bizcochito de crema 4 uds 29 g.",
        (Decimal("0.0290"), "kg", 1),
        (Decimal("0.0290"), "kg", 4),
        4,
    ),
}
