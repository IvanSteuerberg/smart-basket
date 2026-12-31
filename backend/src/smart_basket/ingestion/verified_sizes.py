"""Narrow exceptions verified against archived listings and package photos in December 2026."""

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
    # Pack labels separate the portion from the total for gelatin and stock cubes.
    ("alcampo", "aneto-caldo-pollo-4-uds-1-l-alcampo"): (
        "ANETO Caldo de pollo 4 uds. 1 l.",
        None,
        (Decimal("1"), "l", 1),
        (Decimal("1"), "l", 4),
    ),
    ("alcampo", "biogoret-caldo-verduras-ecologico-biogoret-6-uds-x-66-g-alcampo"): (
        "BIOGORET Caldo de Verduras ecológico BIOGORET 6 uds x 66 g.",
        None,
        (Decimal("0.066"), "kg", 6),
        (Decimal("0.011"), "kg", 6),
    ),
    ("alcampo", "calvo-atun-claro-aceite-girasol-lata-pack-6-uds-52-g-alcampo"): (
        "CALVO Atún claro en aceite de girasol lata de pack de 6 uds. 52 g",
        None,
        (Decimal("0.052"), "kg", 1),
        (Decimal("0.052"), "kg", 6),
    ),
    ("alcampo", "calvo-atun-claro-aceite-girasol-pack-3-uds-52-g-alcampo"): (
        "CALVO Atún claro aceite de girasol pack 3 uds., 52 g.",
        None,
        (Decimal("0.052"), "kg", 1),
        (Decimal("0.052"), "kg", 3),
    ),
    ("alcampo", "calvo-atun-claro-aceite-vegetal-lata-pack-6-uds-52-g-alcampo"): (
        "CALVO Atún claro aceite vegetal lata pack de 6 uds y 52 g.",
        None,
        (Decimal("0.052"), "kg", 1),
        (Decimal("0.052"), "kg", 6),
    ),
    ("alcampo", "gigante-verde-maiz-dulce-3-uds-160-g-alcampo"): (
        "GIGANTE VERDE Maíz dulce 3 uds. 160 g.",
        None,
        (Decimal("0.16"), "kg", 1),
        (Decimal("0.16"), "kg", 3),
    ),
    ("alcampo", "kit-kat-barritas-galleta-cubiertas-chocolate-pack-5-uds-41-5-g-alcampo"): (
        "KIT KAT Barritas de galleta cubiertas de chocolate pack de 5 uds. 41,5 g.",
        None,
        (Decimal("0.0415"), "kg", 1),
        (Decimal("0.0415"), "kg", 5),
    ),
    ("alcampo", "mars-barritas-chocolate-rellenas-caramelo-5-uds-45-g-alcampo"): (
        "MARS Barritas de chocolate rellenas de caramelo 5 uds. 45 g.",
        None,
        (Decimal("0.045"), "kg", 1),
        (Decimal("0.045"), "kg", 5),
    ),
    (
        "alcampo",
        (
            "nocilla-cookies-galletas-gotas-chocolate-rellenas-crema-cacao-"
            "avellanas-6-uds-20-g-alcampo"
        ),
    ): (
        (
            "NOCILLA Cookies Galletas con gotas de chocolate, rellenas con crema de cacao con "
            "avellanas 6 uds. 20 g."
        ),
        None,
        (Decimal("0.02"), "kg", 1),
        (Decimal("0.02"), "kg", 6),
    ),
    ("alcampo", "producto-alcampo-gelatina-laminas-9-x-17-g-alcampo"): (
        "PRODUCTO ALCAMPO Gelatina en láminas 9 x 17 g.",
        None,
        (Decimal("0.017"), "kg", 9),
        (Decimal("0.017"), "kg", 1),
    ),
    ("alcampo", "pur-natur-yogur-natural-ecologico-pack-6-purnatur-125-g-alcampo"): (
        "PUR NATUR Yogur natural ecológico pack 6 PURNATUR 125 g.",
        None,
        (Decimal("0.125"), "kg", 1),
        (Decimal("0.125"), "kg", 6),
    ),
    ("alcampo", "solan-cabras-agua-mineral-pack-6-uds-2-l-alcampo"): (
        "SOLAN DE CABRAS Agua mineral pack de 6 uds. 2 l.",
        None,
        (Decimal("2"), "l", 1),
        (Decimal("2"), "l", 6),
    ),
    (
        "alcampo",
        "st-dalfour-mermeladas-variadas-fresa-melocoton-ciruela-naranja-4-uds-28-g-alcampo",
    ): (
        "ST.DALFOUR Mermeladas variadas (fresa, melocotón, ciruela y naranja) 4 uds. 28 g.",
        None,
        (Decimal("0.028"), "kg", 1),
        (Decimal("0.028"), "kg", 4),
    ),
    ("alcampo", "twix-barritas-chocolate-caramelo-5-uds-50-g-alcampo"): (
        "TWIX Barritas de chocolate con caramelo 5 uds. 50 g.",
        None,
        (Decimal("0.05"), "kg", 1),
        (Decimal("0.05"), "kg", 5),
    ),
    ("alcampo", "twix-barritas-chocolate-caramelo-galleta-10-uds-50-g-alcampo"): (
        "TWIX Barritas de chocolate con caramelo y galleta 10 uds. 50 g.",
        None,
        (Decimal("0.05"), "kg", 1),
        (Decimal("0.05"), "kg", 10),
    ),
    (
        "alcampo",
        (
            "vaca-que-rie-queso-fundido-colines-bastoncitos-pan-untar-vaca-"
            "que-rie-palitos-35-g-pack-8-uds-alcampo"
        ),
    ): (
        (
            "LA VACA QUE RÍE Queso fundido con colines (bastoncitos) de pan para untar LA VACA "
            "QUE RÍE PALITOS 35 g. pack de 8 uds."
        ),
        None,
        (Decimal("0.035"), "kg", 1),
        (Decimal("0.035"), "kg", 8),
    ),
    ("alcampo", "velarte-snacks-pan-pipas-4-uds-40-g-alcampo"): (
        "VELARTE Snacks de pan con pipas 4 uds. 40 g.",
        None,
        (Decimal("0.04"), "kg", 1),
        (Decimal("0.04"), "kg", 4),
    ),
    # Wipes and matches count the contents of every inner pack.
    ("alimerka", "10004884"): (
        "Toallitas natural care pack 3 Huggies",
        None,
        (Decimal("1"), "ud", 3),
        (Decimal("56"), "ud", 3),
    ),
    ("alimerka", "10009014"): (
        "Toallitas 52 uds. pack 4 Dodot",
        None,
        (Decimal("52"), "ud", 1),
        (Decimal("52"), "ud", 4),
    ),
    ("alimerka", "10016585"): (
        "Helado drácula 50 g. pack 6 unidades Frigo",
        None,
        (Decimal("0.05"), "kg", 1),
        (Decimal("0.05"), "kg", 6),
    ),
    ("alimerka", "10020100"): (
        "Toallitas 54 uds. pack 4 Dodot Sensitive",
        None,
        (Decimal("54"), "ud", 1),
        (Decimal("54"), "ud", 4),
    ),
    ("alimerka", "10029719"): (
        "Fósforos largos 100 uds. pack 3 Ifa Sabe",
        None,
        (Decimal("100"), "ud", 1),
        (Decimal("100"), "ud", 3),
    ),
    ("alimerka", "757065"): (
        "Flanin 32 g. 6 sobres Maizena",
        None,
        (Decimal("0.032"), "kg", 1),
        (Decimal("0.032"), "kg", 6),
    ),
    # Three small tins of olives, each with a drained weight of 50 g.
    (
        "carrefour",
        "aceitunas-verdes-rellenas-de-anchoa-la-espanola-sin-gluten-3-pack-de-50-g-carrefour",
    ): (
        "Aceitunas verdes rellenas de anchoa La Española sin gluten 3 pack de 50 g.",
        None,
        (Decimal("0.05"), "kg", 1),
        (Decimal("0.05"), "kg", 3),
    ),
    (
        "carrefour",
        "panuelos-con-crema-hidratante-4-capas-cream-foxy-10-ud-foxy-cream-carrefour",
    ): (
        "Pañuelos con crema hidratante 4 capas Cream Foxy 10 ud.",
        None,
        (Decimal("10"), "ud", 1),
        (Decimal("8"), "ud", 10),
    ),
    # Count the washes per bottle, the six cups and the free pieces.
    ("elcorteingles", "B001018821304278"): (
        (
            "Ekilibrio Gelli Light gelificado desnatada 0% m.g. sin azúcares sabores fresa, limón "
            "y mandarina sin gluten pack 6 unidades 100 g REINA"
        ),
        None,
        (Decimal("0.1"), "kg", 1),
        (Decimal("0.1"), "kg", 6),
    ),
    ("elcorteingles", "B001028010310846"): (
        "Detergente líquido Original pack 2 ARIEL",
        "Botellas | 25 Dosis",
        (Decimal("1"), "ud", 2),
        (Decimal("25"), "ud", 2),
    ),
    ("elcorteingles", "B001028012205671"): (
        "Suavizante concentrado Aire Fresco Frescor Alpino pack 2 LENOR",
        "Botellas | 76 Dosis",
        (Decimal("1"), "ud", 2),
        (Decimal("76"), "ud", 2),
    ),
    ("elcorteingles", "B001028013400347"): (
        "Detergente lavavajillas Excellence duo gel extra poder y frescor anti-olor pack 2 SOMAT",
        "Botellas | 35 Dosis",
        (Decimal("1"), "ud", 2),
        (Decimal("35"), "ud", 2),
    ),
    ("elcorteingles", "B001028013400354"): (
        "Detergente lavavajillas Excellence duo gel extra poder y anti-grasa pack 2 SOMAT",
        "Botellas | 35 Dosis",
        (Decimal("1"), "ud", 2),
        (Decimal("35"), "ud", 2),
    ),
    ("elcorteingles", "B001055750600920"): (
        (
            "Blue III maquinilla de afeitar desechable Sensitive Comfortgel + 2 unidades gratis "
            "GILLETTE"
        ),
        "Bolsa | 8 Unidades",
        (Decimal("2"), "ud", 1),
        (Decimal("10"), "ud", 1),
    ),
    ("elcorteingles", "B001055761400526"): (
        "Discreet compresa de incontinencia normal + 3 unidades gratis TENA",
        "Bolsa | 12 Unidades",
        (Decimal("3"), "ud", 1),
        (Decimal("15"), "ud", 1),
    ),
    # Include the free can and all sachets in each box.
    ("froiz", "44346"): (
        "Preparado para hornear Royal 5 sobres 16 g",
        None,
        (Decimal("0.016"), "kg", 1),
        (Decimal("0.016"), "kg", 5),
    ),
    ("froiz", "49293"): (
        "Atún claro Calvo en aceite de girasol vuelca fácil 5+1x52 g",
        None,
        (Decimal("0.052"), "kg", 1),
        (Decimal("0.052"), "kg", 6),
    ),
    ("froiz", "5464"): (
        "Blanqueador Blanco Nuclear 6 Sobres 20 g Iberia",
        None,
        (Decimal("0.02"), "kg", 1),
        (Decimal("0.02"), "kg", 6),
    ),
    # Use the shelf rate for whole pastry packs, drained weights and fish sold by kilo.
    ("lupa", "120419"): (
        "Barrita Alteza Choco Milk Pack 3 Und., 105 Grs.",
        None,
        (Decimal("0.105"), "kg", 3),
        (Decimal("0.105"), "kg", 1),
    ),
    ("lupa", "134337"): (
        "Corbatas Vega Pas 160 Grs Pack 5 Unds",
        None,
        (Decimal("0.16"), "kg", 5),
        (Decimal("0.16"), "kg", 1),
    ),
    ("lupa", "134355"): (
        "Bizcocho Alteza Marble Pack 6 Udns 240 Grs",
        None,
        (Decimal("0.24"), "kg", 6),
        (Decimal("0.24"), "kg", 1),
    ),
    ("lupa", "135574"): (
        "Rollino Balconi Pistacho 222 Grs Pack 6 Unds",
        None,
        (Decimal("0.222"), "kg", 6),
        (Decimal("0.222"), "kg", 1),
    ),
    ("lupa", "153086"): (
        "Alimento Cesar Delicias Del Dia En Salsa 100 Grs. P-4 Und",
        None,
        (Decimal("0.1"), "kg", 1),
        (Decimal("0.1"), "kg", 4),
    ),
    ("lupa", "171148"): (
        "Atun Cuca Claro En Aceite De Oliva Ro-70 P-3 Un X 48 Gr Pe",
        None,
        (Decimal("0.048"), "kg", 1),
        (Decimal("0.048"), "kg", 3),
    ),
    ("lupa", "17336"): (
        "Cerveza 1906 Red Vintage Botellin 33 Cl. P-6 Un",
        None,
        (Decimal("0.33"), "l", 1),
        (Decimal("0.33"), "l", 6),
    ),
    ("lupa", "200814"): (
        "Bombon Trapa Sublimes Pack 2 + 1 555 Grs.",
        None,
        (Decimal("0.555"), "kg", 2),
        (Decimal("0.185"), "kg", 3),
    ),
    ("lupa", "27188"): (
        "Sepia Pelada Limpia +250 Grs/Pza, Kg.",
        None,
        (Decimal("0.25"), "kg", 1),
        (Decimal("1"), "kg", 1),
    ),
    ("lupa", "36699"): (
        "Rollino Balconi Leche 222 Grs Pack 6 Unds",
        None,
        (Decimal("0.222"), "kg", 6),
        (Decimal("0.222"), "kg", 1),
    ),
    ("lupa", "446174"): (
        "Cerveza Estrella Galicia 0,0 Tostada Botellin 25 Cl.p-6 Und.",
        None,
        (Decimal("0.25"), "l", 1),
        (Decimal("0.25"), "l", 6),
    ),
    ("lupa", "50889"): (
        "Pan Tiernecito 45Gr. P-8 Unid.",
        None,
        (Decimal("0.045"), "kg", 1),
        (Decimal("0.045"), "kg", 8),
    ),
    # Verified twin pack, drained weights, labelled contents and applicator counts.
    ("alimerka", "10032799"): (
        "Uvas de la suerte pack 2, 120 g Mocitos",
        None,
        (Decimal("0.1200"), "kg", 1),
        (Decimal("0.12"), "kg", 2),
    ),
    ("elcorteingles", "B001018017000839"): (
        "Filetes de caballa IGP de Andalucía en aceite de oliva elaboración artesanal PESASUR",
        "Frasco | 180 G Neto Escurrido",
        (Decimal("0.2600"), "kg", 1),
        (Decimal("0.180"), "kg", 1),
    ),
    ("elcorteingles", "B001018040601256"): (
        "Aceitunas verdes rellenas de limón y aliñadas con pimienta SERPIS",
        "Lata | 130 G Neto Escurrido",
        (Decimal("0.3000"), "kg", 1),
        (Decimal("0.130"), "kg", 1),
    ),
    ("elcorteingles", "B001018034901910"): (
        "Magro en salsa de tomate CARRETILLA",
        "Envase | 300 G",
        (Decimal("0.2750"), "kg", 1),
        (Decimal("0.300"), "kg", 1),
    ),
    ("elcorteingles", "B001018014100244"): (
        "Colorante alimentario Sin Gluten POTE",
        "Caja | 24 Sobres",
        (Decimal("24.0000"), "ud", 1),
        (Decimal("0.0192"), "kg", 1),
    ),
    ("elcorteingles", "B001020630900213"): (
        "Regaliz original Pepe PANDA",
        "Envase | 4 Unidades",
        (Decimal("4.0000"), "ud", 1),
        (Decimal("0.032"), "kg", 4),
    ),
    ("elcorteingles", "B001020608600167"): (
        "Sensations cookies rellenas de crema Oreo con pepitas de chocolate MILKA",
        "Paquete | 156 G",
        (Decimal("0.1710"), "kg", 1),
        (Decimal("0.156"), "kg", 1),
    ),
    ("elcorteingles", "B001020616300966"): (
        "Crema vegetal alternativa a la nata para montar TULIPAN",
        "Brik | 250 G",
        (Decimal("0.2500"), "kg", 1),
        (Decimal("0.25"), "l", 1),
    ),
    ("elcorteingles", "B001049513700697"): (
        "3D 44 mg dinotefuran, 3.9 mg pyriproxyfen, 317 mg permethrin "
        "- Spot-on solution 0,8 ml VECTRA",
        "Caja | 3 Ampollas",
        (Decimal("0.0008"), "l", 1),
        (Decimal("3"), "ud", 1),
    ),
    ("elcorteingles", "B001049513700705"): (
        "3D 196 mg dinotefuran, 17.4 mg pyriproxyfen, 1429 mg permethrin "
        "- Spot-on solution 3,6 ml VECTRA",
        "Caja | 3 Unidades",
        (Decimal("0.0036"), "l", 1),
        (Decimal("3"), "ud", 1),
    ),
    ("elcorteingles", "B001049513700713"): (
        "3D 256 mg dinotefuran, 22.7 mg pyriproxyfen, 1865 mg permethrin "
        "- Spot-on solution 4,7 ml VECTRA",
        "Caja | 3 Ampollas",
        (Decimal("0.0047"), "l", 1),
        (Decimal("3"), "ud", 1),
    ),
    ("elcorteingles", "B001049514403168"): (
        "Champú para perros Bye Bye árbol de té apto para todas las razas ARTERO",
        "Envase | 100 Ml",
        (Decimal("0.1370"), "l", 1),
        (Decimal("0.1"), "l", 1),
    ),
    ("elcorteingles", "B001049514403176"): (
        "Champú para perros Basic ARTERO",
        "Envase | 100 Ml",
        (Decimal("0.1340"), "l", 1),
        (Decimal("0.1"), "l", 1),
    ),
    ("elcorteingles", "B001049514403275"): (
        "Champú para limpieza sin agua para perros PSH COSMETICS",
        "Spray | 300 Ml",
        (Decimal("0.1880"), "l", 1),
        (Decimal("0.3"), "l", 1),
    ),
    ("elcorteingles", "B001049510206854"): (
        "Snack dental para perros minis y pequeños manzana y aceite de eucalipto EDGARD&COOPER",
        "Envase | 105 G",
        (Decimal("0.1200"), "kg", 1),
        (Decimal("0.105"), "kg", 1),
    ),
    # The reviewed packages distinguish units, net content and absorbency.
    ("elcorteingles", "B001028023802169"): (
        "Plato hondo cuadrado blanco reutilizable 18x18cm EL CORTE INGLES",
        "Paquete | 6 Unidades",
        (Decimal("0.0060"), "kg", 1),
        (Decimal("6"), "ud", 1),
    ),
    ("elcorteingles", "B001028023802201"): (
        "Plato postre cuadrado blanco reutilizable 18x18cm EL CORTE INGLES",
        "Paquete | 6 Unidades",
        (Decimal("0.0060"), "kg", 1),
        (Decimal("6"), "ud", 1),
    ),
    ("elcorteingles", "B001018041200249"): (
        "Cóctel de encurtidos inferno SARASA",
        "Frasco | 170 G Neto Escurrido",
        (Decimal("0.3500"), "kg", 1),
        (Decimal("0.17"), "kg", 1),
    ),
    ("elcorteingles", "B001055760723696"): (
        "Estuche Discovery con 5 eau de toilette femenina "
        "(Golden,My Future,Cool Blush, Star) SAPHIR",
        "Spray | 30 Ml",
        (Decimal("0.0300"), "l", 1),
        (Decimal("0.03"), "l", 5),
    ),
    ("elcorteingles", "B001028025400434"): (
        "Deshollinador para chimeneas y estufas caja 5 MAGIC",
        "Sobres | 5 G",
        (Decimal("0.0050"), "kg", 1),
        (Decimal("5"), "ud", 1),
    ),
    ("elcorteingles", "B001028025300154"): (
        "Fósforos de madera pequeños pack 10 MAGIC",
        "cajas | 40 unidades",
        (Decimal("40"), "ud", 1),
        (Decimal("40"), "ud", 10),
    ),
    ("elcorteingles", "B001028025300147"): (
        "Fósforos de madera largos pack 3 MAGIC",
        "Paquetes | 100 Unidades",
        (Decimal("0.1000"), "kg", 1),
        (Decimal("100"), "ud", 3),
    ),
    ("elcorteingles", "B001049510205625"): (
        "Snack dental para perros tamaño mini 21 DENTALIFE",
        "Unidades | 9 G",
        (Decimal("0.0090"), "kg", 23),
        (Decimal("0.207"), "kg", 1),
    ),
    ("elcorteingles", "B001049511109040"): (
        "Lecho para gatos Yuca Original BLUTIVE",
        "Caja | 6 L",
        (Decimal("6.0000"), "l", 1),
        (Decimal("2.5"), "kg", 1),
    ),
    ("elcorteingles", "B001049510407148"): (
        "Comida humeda con bocaditos de pollo y salmón en salsa NATURE'S VARIETY",
        "Envase | 280 G",
        (Decimal("0.2800"), "kg", 1),
        (Decimal("0.07"), "kg", 4),
    ),
    ("elcorteingles", "B001018010300178"): (
        "Salsa dulce con chili TIGER KHAN",
        "Botella | 300 G",
        (Decimal("0.3000"), "kg", 1),
        (Decimal("0.3"), "l", 1),
    ),
    ("elcorteingles", "B001013326600569"): (
        "Imperiales artesanos PEÑIN",
        "Caja | 12 Unidades",
        (Decimal("12.0000"), "ud", 1),
        (Decimal("0.3"), "kg", 1),
    ),
    # The wash lifespan and the included bags do not count as extra devices.
    ("froiz", "2198"): (
        "Ambientador Finish limón 60 lavados Finish/Calgonit",
        None,
        (Decimal("60"), "ud", 1),
        (Decimal("1"), "ud", 1),
    ),
    ("froiz", "49054"): (
        "Dispensador Biozoo residuos caninos + 15 bolsas",
        None,
        (Decimal("15"), "ud", 1),
        (Decimal("1"), "ud", 1),
    ),
    ("elcorteingles", "B001049511603638"): (
        "Dispensador bolsas higiénicas biodegradables para perros sin perfume "
        "+ 15 bolsas EARTH RATED",
        None,
        (Decimal("15"), "ud", 1),
        (Decimal("1"), "ud", 1),
    ),
    # The observed size is the adapter output before the unit-price guard.
    ("dia", "65654"): (
        "Chicles sabor menta sin azúcar Orbit 5 unidades",
        None,
        (Decimal("5.0000"), "ud", 1),
        (Decimal("10.0000"), "ud", 5),
    ),
    ("alimerka", "10002265"): (
        "Chicles de hierbabuena 4 uds Orbit",
        None,
        (Decimal("4.0000"), "ud", 1),
        (Decimal("0.0140"), "kg", 4),
    ),
    ("gadis", "2635180"): (
        "Mascarilla de tejido GARNIER Pure charcoal 15 unidades",
        None,
        (Decimal("15.0000"), "ud", 1),
        (Decimal("1.0000"), "ud", 1),
    ),
    ("lupa", "731199"): (
        "Lavavajillas Fairy Ultra 1250 + Fairy Spray 500 Ml.",
        None,
        (Decimal("0.5000"), "l", 1),
        (Decimal("1.75"), "l", 1),
    ),
    ("elcorteingles", "B001018850400260"): (
        "Pizza de jamón y queso pack 2 unidades CASA TARRADELLAS",
        "Envase | 220 G",
        (Decimal("0.220"), "kg", 1),
        (Decimal("0.220"), "kg", 2),
    ),
    ("elcorteingles", "B001018850400278"): (
        "Pizza 4 quesos pack 2 unidades CASA TARRADELLAS",
        "Envase | 210 G",
        (Decimal("0.210"), "kg", 1),
        (Decimal("0.210"), "kg", 2),
    ),
    ("elcorteingles", "B001018045101435"): (
        "Aceite de oliva virgen extra estuche 4 (variedades Arbequina, Picual, "
        "Hojiblanca y Frantoio) ORO BAILEN",
        "Botellas | 100 Ml",
        (Decimal("0.1000"), "l", 1),
        (Decimal("0.1"), "l", 4),
    ),
    ("elcorteingles", "B001018823401270"): (
        "Sabor lima y limón 0% azúcares añadidos sin gluten pack 6 DANONE DANACOL",
        "Unidades | 100 G",
        (Decimal("0.800"), "kg", 1),
        (Decimal("8"), "ud", 1),
    ),
    ("elcorteingles", "B001018823400652"): (
        "Sabor tropical 0% azúcares añadidos sin gluten pack 6 DANONE DANACOL",
        "Unidades | 100 G",
        (Decimal("0.800"), "kg", 1),
        (Decimal("8"), "ud", 1),
    ),
    ("elcorteingles", "B001020748705660"): (
        "Naturflora probióticos sin gluten y sin lactosa vegetales NATURTIERRA",
        "Estuche | 15 Cápsulas",
        (Decimal("0.0109"), "kg", 1),
        (Decimal("15"), "ud", 1),
    ),
    ("elcorteingles", "B001028023802185"): (
        "Plato llano cuadrado blanco reutilizable 23x23cm EL CORTE INGLES",
        "Paquete | 6 Unidades",
        (Decimal("0.0060"), "kg", 1),
        (Decimal("6.0000"), "ud", 1),
    ),
    ("elcorteingles", "B001028023802227"): (
        "Ensaladera blanca reutilizable 1250 cc EL CORTE INGLES",
        "Paquete | 3 Unidades",
        (Decimal("0.0030"), "kg", 1),
        (Decimal("3"), "ud", 1),
    ),
    ("elcorteingles", "B001028024500184"): (
        "Rodal 35 cm con plato de cartón 27 cm P&H",
        "Estuche | 5 Unidades",
        (Decimal("0.0050"), "kg", 1),
        (Decimal("5.0000"), "ud", 1),
    ),
    ("alcampo", "don-simon-nectar-naranja-20-cl-alcampo"): (
        "DON SIMON Néctar naranja 20 cl.",
        None,
        (Decimal("0.2000"), "l", 1),
        (Decimal("0.2"), "l", 6),
    ),
    (
        "alcampo",
        "legado-iberico-pozo-maletin-15-sobres-50-g-paleta-cebo-iberica-50-raza-"
        "iberica-cortada-lonchas-750-g-alcampo",
    ): (
        "LEGADO IBÉRICO de El Pozo Maletín con 15 sobres (50 g.) de paleta de "
        "cebo ibérica (50% raza ibérica), cortada en lonchas 750 g.",
        None,
        (Decimal("0.0500"), "kg", 1),
        (Decimal("0.0500"), "kg", 15),
    ),
    ("alcampo", "ribeto-cuna-queso-puro-oveja-ribeto-75-g-alcampo"): (
        "RIBETO Cuña de queso puro de oveja RIBETO 75 g.",
        None,
        (Decimal("0.0750"), "kg", 1),
        (Decimal("0.3750"), "kg", 1),
    ),
    ("elcorteingles", "B001020631000138"): (
        "Chicles con sabor a menta sin azúcar ORBIT",
        None,
        (None, None, 1),
        (Decimal("0.0140"), "kg", 1),
    ),
    ("carrefour", "pilas-alcalinas-carrefour-itech-aaa-lr03-paquete-32-carrefour"): (
        "Pilas Alcalinas Carrefour Itech AAA/LR03, paquete 32",
        None,
        (None, None, 1),
        (Decimal("32.0000"), "ud", 1),
    ),
    ("gadis", "3170166"): (
        "Papel cocina gigante SCOTTEX pack 2=6 unidades",
        None,
        (Decimal("6.0000"), "ud", 1),
        (Decimal("2.0000"), "ud", 1),
    ),
    ("elcorteingles", "B001049511601400"): (
        "Recambio bolsas higiénicas biodegradables para perros aroma lavanda 8 EARTH RATED",
        "Rollo | 15 Unidades",
        (Decimal("15.0000"), "ud", 1),
        (Decimal("15.0000"), "ud", 8),
    ),
    ("elcorteingles", "B001049511603182"): (
        "Bolsas higiénicas biodegradables perfumadas lavanda 33x22 cm 20 unidades FRED&RITA",
        "Caja | 20 Rollos",
        (Decimal("20.0000"), "ud", 1),
        (Decimal("20.0000"), "ud", 20),
    ),
    ("elcorteingles", "B001021911600043"): (
        "Bolsas higiénicas para perros pack 4 VITAKRAFT",
        "Envases | 20 Unidades",
        (Decimal("20.0000"), "ud", 1),
        (Decimal("20.0000"), "ud", 4),
    ),
    ("elcorteingles", "B001020631000104"): (
        "Chicles con sabor a hierbabuena sin azúcar ORBIT",
        None,
        (None, None, 1),
        (Decimal("0.0140"), "kg", 1),
    ),
    ("elcorteingles", "B001018014101002"): (
        "Azafrán molido pack 4 POTE",
        "Envases | 0,2 G",
        (Decimal("0.0002"), "kg", 4),
        (Decimal("0.0002"), "kg", 4),
    ),
    ("elcorteingles", "B001028030201199"): (
        "Estropajo con esponja salvauñas Delicate limpia rápido sin rayar + 1 gratis SCOTCH BRITE",
        "Paquete | 2 Unidades",
        (Decimal("2.0000"), "ud", 1),
        (Decimal("3.0000"), "ud", 1),
    ),
    ("elcorteingles", "B001028030201181"): (
        "Estropajo con esponja salvauñas Delicate no raya + 1 gratis SCOTCH BRITE",
        "Paquete | 2 Unidades",
        (Decimal("2.0000"), "ud", 1),
        (Decimal("3.0000"), "ud", 1),
    ),
    ("elcorteingles", "B001013333702770"): (
        "Tomillo CLUB DEL GOURMET",
        "Tarro | 25 G",
        (Decimal("0.0180"), "kg", 1),
        (Decimal("0.0250"), "kg", 1),
    ),
    ("elcorteingles", "B001013301501261"): (
        "Crema de queso de cabra PAYOYO",
        "Tarro | 130 G",
        (Decimal("0.170"), "kg", 1),
        (Decimal("0.1300"), "kg", 1),
    ),
    ("elcorteingles", "B001055760721005"): (
        "Beso estuche con eau de toilette natural femenina + eau de toilette natural 30 ml "
        "AGATHA RUIZ DE LA PRADA",
        "Spray | 50 Ml",
        (Decimal("0.0300"), "l", 1),
        (Decimal("0.0800"), "l", 1),
    ),
    ("elcorteingles", "B001055760721526"): (
        "Alba Jazmine Blanco estuche con eau de toilette femenina + vaporizador 20ml "
        "VICKY MARTIN BERROCAL",
        None,
        (Decimal("0.0200"), "l", 1),
        (Decimal("0.1200"), "l", 1),
    ),
    ("aldi", "703600"): (
        "Papel higiénico  XXL ESSELT",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("24"), "ud", 1),
    ),
    ("dia", "302570"): (
        "Chicles sabor hierbabuena sin azúcar Orbit 46 unidades",
        None,
        (Decimal("46.0000"), "ud", 1),
        (Decimal("0.0640"), "kg", 1),
    ),
    ("froiz", "7594"): (
        "Chicle Orbit sin azúcar Hierbabuena bote 46 u",
        None,
        (Decimal("46.0000"), "ud", 1),
        (Decimal("0.0640"), "kg", 1),
    ),
    ("alcampo", "helios-tomate-untar-2-uds-140-g-alcampo"): (
        "HELIOS Tomate para untar 2 uds. 140 g.",
        None,
        (Decimal("0.1400"), "kg", 1),
        (Decimal("0.1400"), "kg", 2),
    ),
    ("alimerka", "10016664"): (
        "Papel de horno 20 hojas Alimerka",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("20.0000"), "ud", 1),
    ),
    ("alimerka", "10016880"): (
        "Papel de horno antiadherente 20 hojas Fliss",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("20.0000"), "ud", 1),
    ),
    ("gadis", "2610288"): (
        "Papel horno IFA SABE 20 hojas",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("20.0000"), "ud", 1),
    ),
    ("lupa", "703034"): (
        "Papel Horno Selex 30 Hojas",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("30.0000"), "ud", 1),
    ),
    ("elcorteingles", "B001020631000849"): (
        "Chicles de hierbabuena sin azúcar pack 4 ORBIT",
        "Envases | 56 G",
        (Decimal("0.0560"), "kg", 4),
        (Decimal("0.0560"), "kg", 1),
    ),
    ("froiz", "10498"): (
        "Chicle Orbit hierbabuena 4x10 grageas",
        None,
        (Decimal("40.0000"), "ud", 1),
        (Decimal("0.0560"), "kg", 1),
    ),
    ("elcorteingles", "B001020620100246"): (
        "Teddy Sweet mini cono de dulces (Modelos surtidos. "
        "Se venden por separado y se surten según existencias) MIGUELAÑEZ",
        "Envase | 35 G",
        (Decimal("0.0350"), "kg", 1),
        (Decimal("1.0000"), "ud", 1),
    ),
    ("alcampo", "codan-rooly-bollitos-rellenos-cacao-4-uds-x-152-g-alcampo"): (
        "CODAN Rooly Bollitos rellenos de cacao 4 uds x 152 g.",
        None,
        (Decimal("0.1520"), "kg", 4),
        (Decimal("0.038"), "kg", 4),
    ),
    ("alimerka", "10023303"): (
        "Sérum antimanchas luminous 630° 290 ml Nivea",
        None,
        (Decimal("0.2900"), "l", 1),
        (Decimal("0.0300"), "l", 1),
    ),
    ("alcampo", "barrita-candeal-90g-panalia-alcampo"): (
        "Barrita candeal 90g.",
        None,
        (Decimal("0.0900"), "kg", 1),
        (Decimal("0.1100"), "kg", 1),
    ),
    ("alcampo", "carmencita-comino-molido-carmencita-45-g-alcampo"): (
        "CARMENCITA Comino molido CARMENCITA 45 g.",
        None,
        (Decimal("0.0450"), "kg", 1),
        (Decimal("0.2050"), "kg", 1),
    ),
    ("alcampo", "gvtarra-macedonia-verduras-400-g-alcampo"): (
        "GVTARRA Macedonia verduras 400 g.",
        None,
        (Decimal("0.4000"), "kg", 1),
        (Decimal("0.4500"), "kg", 1),
    ),
    ("alcampo", "calidad-extra-chirimoyas-peso-750g-alcampo"): (
        "CALIDAD EXTRA Chirimoyas al peso.",
        None,
        (Decimal("0.7500"), "kg", 1),
        (Decimal("1.0000"), "kg", 1),
    ),
    ("alcampo", "tierra-sabor-cochinillo-fresco-por-medios-especial-asados-horno-1875g-alcampo"): (
        "TIERRA DE SABOR Cochinillo fresco por medios, especial asados y horno.",
        None,
        (Decimal("1.8750"), "kg", 1),
        (Decimal("2.5000"), "kg", 1),
    ),
    ("gadis", "5450103"): (
        "Chicle ORBIT hierbabuena sin azúcar grageas blister 4 unidades",
        None,
        (Decimal("4.0000"), "ud", 1),
        (Decimal("0.0140"), "kg", 4),
    ),
    ("gadis", "6295901"): (
        "Aroma gusto vainilla POZO blister frasco 12 cc",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("0.0120"), "l", 1),
    ),
    ("lupa", "767040"): (
        "Colonia S-3 Fresh 600 Ml.+ 150 Ml.",
        None,
        (Decimal("0.6000"), "l", 1),
        (Decimal("0.7500"), "l", 1),
    ),
    ("lupa", "772002"): (
        "Pañuelo Colhogar Compact Suavisimo 4Capas 8 Unds Pack 18 Und",
        None,
        (Decimal("1.0000"), "ud", 18),
        (Decimal("8.0000"), "ud", 18),
    ),
    ("lupa", "772000"): (
        "Pañuelo Colhogar P.canina 4 Capas/8 Unds Pack-12 Und.",
        None,
        (Decimal("1.0000"), "ud", 12),
        (Decimal("8.0000"), "ud", 12),
    ),
    ("lupa", "772058"): (
        "Pañuelo Kleenex Mini 4 Capas 7 Und. Pack-15",
        None,
        (Decimal("1.0000"), "ud", 15),
        (Decimal("7.0000"), "ud", 15),
    ),
    ("lupa", "772009"): (
        "Pañuelo Selex Bolsillo Mini 10 Unds Pack 10 Unds",
        None,
        (Decimal("1.0000"), "ud", 10),
        (Decimal("10.0000"), "ud", 10),
    ),
    ("alimerka", "852008"): (
        "Pañuelos collection 15 uds Kleenex",
        None,
        (Decimal("15.0000"), "ud", 1),
        (Decimal("7.0000"), "ud", 15),
    ),
    ("elcorteingles", "B001028022400635"): (
        "Pañuelos faciales Collection mini KLEENEX",
        "Paquete | 15 Unidades",
        (Decimal("15.0000"), "ud", 1),
        (Decimal("7.0000"), "ud", 15),
    ),
    ("gadis", "3150578"): (
        "Pañuelos papel COLHOGAR pack 24 unidades",
        None,
        (Decimal("24.0000"), "ud", 1),
        (Decimal("8.0000"), "ud", 24),
    ),
    ("dia", "100360"): (
        "Pañuelos Scottex 8 unidades",
        None,
        (Decimal("8.0000"), "ud", 1),
        (Decimal("9.0000"), "ud", 8),
    ),
    ("lupa", "772018"): (
        "Pañuelo Scottex Pack 8 Unds.",
        None,
        (Decimal("1.0000"), "ud", 8),
        (Decimal("9.0000"), "ud", 8),
    ),
    ("alimerka", "10024737"): (
        "Pañuelos de bolsillo 8 uds Scottex",
        None,
        (Decimal("8.0000"), "ud", 1),
        (Decimal("9.0000"), "ud", 8),
    ),
    ("dia", "271743"): (
        "Chicles de hierbabuena sin azúcar Iceberg de Dia 70 unidades",
        None,
        (Decimal("70.0000"), "ud", 1),
        (Decimal("0.0980"), "kg", 1),
    ),
    ("alimerka", "10032523"): (
        "Pañuelos p.suave, 4 capas 10 uds Alimerka",
        None,
        (Decimal("10.0000"), "ud", 1),
        (Decimal("9.0000"), "ud", 10),
    ),
    ("elcorteingles", "B001028022401831"): (
        "Pañuelos faciales Original mini KLEENEX",
        "Paquete | 15 Unidades",
        (Decimal("15.0000"), "ud", 1),
        (Decimal("7.0000"), "ud", 15),
    ),
    ("carrefour", "panuelos-collection-kleenex-15-ud-kleenex-collection-carrefour"): (
        "Pañuelos collection Kleenex 15 ud.",
        None,
        (Decimal("15.0000"), "ud", 1),
        (Decimal("7.0000"), "ud", 15),
    ),
    ("dia", "65608"): (
        "Chicles sabor hierbabuena sin azúcar Orbit 5 unidades",
        None,
        (Decimal("5.0000"), "ud", 1),
        (Decimal("0.0140"), "kg", 5),
    ),
    # One Unic dispenser contains 200 toothpicks. Carrefour sells the pastry
    # by the piece and its published EUR/kg rate confirms a weight of 100 g.
    ("dia", "244500"): (
        "Palillos redondos Unic 1 unidad",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("200"), "ud", 1),
    ),
    ("carrefour", "panuelo-hot-dog-1-ud-carrefour"): (
        "Pañuelo Hot Dog 1 ud.",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("0.100"), "kg", 1),
    ),
    ("alimerka", "10025879"): (
        "Lavavajillas quantum essential 50 cápuslas Finish",
        None,
        (Decimal("1.0000"), "ud", 1),
        (Decimal("50"), "ud", 1),
    ),
    # Lupa quotes the unit price per drained kilogram (2.99 / 0.45).
    ("lupa", "177003"): (
        "Salchicha Alteza Cocktail Tarro 650 Gr., 450 Gr., P.e.",
        None,
        (Decimal("0.650"), "kg", 1),
        (Decimal("0.450"), "kg", 1),
    ),
    # Froiz lists 0.120 times 100 ml per bottle, despite the titles saying cl.
    ("froiz", "4366"): (
        "Aroma al gusto de limón Pozo 12 cl",
        None,
        (Decimal("0.120"), "l", 1),
        (Decimal("0.012"), "l", 1),
    ),
    ("froiz", "4367"): (
        "Aroma al gusto de anís Pozo 12 cl",
        None,
        (Decimal("0.120"), "l", 1),
        (Decimal("0.012"), "l", 1),
    ),
    ("froiz", "4368"): (
        "Aroma al gusto de vainilla Pozo 12 cl",
        None,
        (Decimal("0.120"), "l", 1),
        (Decimal("0.012"), "l", 1),
    ),
    # Count the contents of matchboxes and use the exact supplier package for ECI.
    ("dia", "273674"): (
        "Cerillas Flam'up 3 unidades",
        None,
        (Decimal("3"), "ud", 1),
        (Decimal("100"), "ud", 3),
    ),
    ("mercadona", "49116"): (
        "Fósforos de madera largos Tres Estrellas",
        None,
        (Decimal("3.0000"), "ud", 1),
        (Decimal("100"), "ud", 3),
    ),
    ("froiz", "10249"): (
        "Cerillas Tres Estrellas Palo 5H 10u",
        None,
        (Decimal("10"), "ud", 1),
        (Decimal("40"), "ud", 10),
    ),
    ("froiz", "23469"): (
        "Cerillas palo HH100 pack-3 Tres Estrellas",
        None,
        (Decimal("1.0000"), "ud", 3),
        (Decimal("100"), "ud", 3),
    ),
    ("elcorteingles", "B001018014100400"): (
        "Nuez moscada molida DUCROS",
        "Frasco | 10 G",
        (Decimal("0.0100"), "kg", 1),
        (Decimal("0.032"), "kg", 1),
    ),
    ("elcorteingles", "B001028010310234"): (
        "Detergente líquido + toque de Lenor Frescor de Abril ARIEL",
        "Botella | 25 Dosis",
        (Decimal("1.197"), "l", 1),
        (Decimal("25"), "ud", 1),
    ),
}


# Show a corrected label only together with the verified size. Otherwise the
# next crawl could reintroduce a false secondary mass or capacity.
_LABELS = {
    "B001028022401831": "15 paquetes de 7 pañuelos",
    "B001018014101002": "4 x 0,2 g",
    "B001018010300178": "Botella | 300 Ml",
    "B001020616300966": "Brik | 250 Ml",
    "B001028025400434": "Caja | 5 Sobres",
    "B001049511109040": "Caja | 2,5 Kg",
    "B001049510205625": "Envase | 207 G",
}


# Some shelf titles carry a stale weight even though the same shelf gives
# the current package size and price per kilo. Apply both corrections together.
_NAMES: dict[tuple[str, str], str] = {
    ("alimerka", "10025879"): "Lavavajillas Quantum Essential Finish 50 cápsulas",
    ("dia", "244500"): "Palillero Unic con 200 palillos redondos",
    ("alimerka", "10032523"): "Pañuelos P. Suave 4 capas Alimerka 10 paquetes de 9 unidades",
    (
        "carrefour",
        "panuelos-collection-kleenex-15-ud-kleenex-collection-carrefour",
    ): "Pañuelos Collection Kleenex 15 paquetes de 7 unidades",
    ("alimerka", "10023303"): "Sérum antimanchas Luminous 630° 30 ml Nivea",
    ("alcampo", "barrita-candeal-90g-panalia-alcampo"): "Barrita candeal 110 g.",
    (
        "alcampo",
        "carmencita-comino-molido-carmencita-45-g-alcampo",
    ): "CARMENCITA Comino molido 205 g.",
    (
        "alcampo",
        "gvtarra-macedonia-verduras-400-g-alcampo",
    ): "GVTARRA Macedonia de verduras 450 g escurridos.",
}


def verified_name(chain: str, product: ProductObservation) -> str:
    title = _NAMES.get((chain, product.sku))
    return title if title and verified_size(chain, product) else product.name


def verified_label(chain: str, product: ProductObservation) -> str | None:
    if chain == "elcorteingles" and product.sku in _LABELS and verified_size(chain, product):
        return _LABELS[product.sku]
    return product.packaging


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
    # Mercadona states net weight. The front labels give the dishwasher dose count.
    ("mercadona", "42385"): (
        "Lavavajillas Todo en 1 Bosque Verde en cápsulas",
        "Paquete",
        (Decimal("0.3900"), "kg", 1),
        Decimal("30"),
    ),
    ("mercadona", "17815"): (
        "Lavavajillas Ultra Plus naranja Fairy en cápsulas",
        "Paquete",
        (Decimal("0.3880"), "kg", 1),
        Decimal("25"),
    ),
    ("gadis", "5450103"): (
        "Chicle ORBIT hierbabuena sin azúcar grageas blister 4 unidades",
        None,
        (Decimal("0.0140"), "kg", 4),
        Decimal("40"),
    ),
    ("dia", "271743"): (
        "Chicles de hierbabuena sin azúcar Iceberg de Dia 70 unidades",
        None,
        (Decimal("0.0980"), "kg", 1),
        Decimal("70"),
    ),
    ("dia", "65608"): (
        "Chicles sabor hierbabuena sin azúcar Orbit 5 unidades",
        None,
        (Decimal("0.0140"), "kg", 5),
        Decimal("50"),
    ),
    ("carrefour", "panuelo-hot-dog-1-ud-carrefour"): (
        "Pañuelo Hot Dog 1 ud.",
        None,
        (Decimal("0.100"), "kg", 1),
        Decimal("1"),
    ),
    ("elcorteingles", "B001020631000104"): (
        "Chicles con sabor a hierbabuena sin azúcar ORBIT",
        None,
        (Decimal("0.0140"), "kg", 1),
        Decimal("10.0000"),
    ),
    ("dia", "302570"): (
        "Chicles sabor hierbabuena sin azúcar Orbit 46 unidades",
        None,
        (Decimal("0.0640"), "kg", 1),
        Decimal("46.0000"),
    ),
    ("froiz", "7594"): (
        "Chicle Orbit sin azúcar Hierbabuena bote 46 u",
        None,
        (Decimal("0.0640"), "kg", 1),
        Decimal("46.0000"),
    ),
    ("elcorteingles", "B001020631000849"): (
        "Chicles de hierbabuena sin azúcar pack 4 ORBIT",
        "Envases | 56 G",
        (Decimal("0.0560"), "kg", 1),
        Decimal("40.0000"),
    ),
    ("froiz", "10498"): (
        "Chicle Orbit hierbabuena 4x10 grageas",
        None,
        (Decimal("0.0560"), "kg", 1),
        Decimal("40.0000"),
    ),
    ("lupa", "37489"): (
        "Chicle Orbit Hierbabuena 10 Grageas 14 Grs Und",
        None,
        (Decimal("0.0140"), "kg", 1),
        Decimal("10.0000"),
    ),
    ("lupa", "12815"): (
        "Chicle Orbit Hierbabuena 10 Grageas Pack-4 56 Grs",
        None,
        (Decimal("0.0560"), "kg", 1),
        Decimal("40.0000"),
    ),
    ("alimerka", "10002265"): (
        "Chicles de hierbabuena 4 uds Orbit",
        None,
        (Decimal("0.0140"), "kg", 4),
        Decimal("40.0000"),
    ),
    ("elcorteingles", "B001020631000138"): (
        "Chicles con sabor a menta sin azúcar ORBIT",
        None,
        (Decimal("0.0140"), "kg", 1),
        Decimal("10.0000"),
    ),
    ("lupa", "134355"): (
        "Bizcocho Alteza Marble Pack 6 Udns 240 Grs",
        None,
        (Decimal("0.24"), "kg", 1),
        Decimal("6.0000"),
    ),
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


# Keep the secondary measure for these packages when the primary unit changes.
_ECI_SECONDARY: dict[str, tuple[str, Decimal]] = {
    "B001020620100246": ("kg", Decimal("0.0350")),
    "B001028010310234": ("l", Decimal("1.1970")),
    "B001018823401270": ("kg", Decimal("0.8000")),
    "B001018823400652": ("kg", Decimal("0.8000")),
    "B001049510205625": ("ud", Decimal("21.0000")),
    "B001018014100244": ("ud", Decimal("24.0000")),
    "B001049513700697": ("l", Decimal("0.0024")),
    "B001049513700705": ("l", Decimal("0.0108")),
    "B001049513700713": ("l", Decimal("0.0141")),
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
    secondary = _ECI_SECONDARY.get(sku) if chain == "elcorteingles" else None
    if secondary:
        label, pack, _, verified = _VERIFIED[chain, sku]
        if name == label and size == verified and packaging in (pack, _LABELS.get(sku, pack)):
            measures[secondary[0]] = secondary[1]
    return measures
