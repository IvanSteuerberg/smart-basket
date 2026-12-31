"""Retailer-specific readings checked against preserved labels and package evidence.

The kg tariff on an ECI card can be for the jar with brine, for a drained
portion or for a different revision. Never pick the larger (or smaller)
number by default. Keep the parsed reading in the key alongside the SKU,
name and printed format. For editions distinguished by packaging and for weights supported by the
retailer's own repeated declarations only, also require the same photo revision.
All quantities below are grams.
"""

from decimal import Decimal
from typing import NamedTuple


class PreservedFood(NamedTuple):
    name: str
    label: str
    parsed_g: int
    grams: int
    count: int = 1
    parsed_count: int = 1
    corrected_label: str | None = None
    corrected_name: str | None = None
    photo: str | None = None

    @property
    def parsed(self) -> tuple[Decimal, str, int]:
        return Decimal(self.parsed_g).scaleb(-3), "kg", self.parsed_count

    @property
    def verified(self) -> tuple[Decimal, str, int]:
        return Decimal(self.grams).scaleb(-3), "kg", self.count


ECI_PRESERVES: dict[str, PreservedFood] = {
    # La Brújula No. 26, 6/8 pieces, 110 g net, 76 g drained.
    "B001013320500302": PreservedFood(
        "Mejillones en escabeche fritos grandes de las Rías Gallegas 6-8 piezas LA BRUJULA",
        "Lata | 75 G Neto Escurrido",
        75,
        76,
        corrected_label="Lata | 76 G Neto Escurrido",
        photo="00113320500302____5__325x325.jpg",
    ),
    "B001013314303085": PreservedFood(
        "Menestra de verduras extra CLUB DEL GOURMET",
        "Frasco | 400 G Neto Escurrido",
        425,
        400,
    ),
    "B001018002500728": PreservedFood(
        "Salchichas cocktail 18 unidades WIKINGER",
        "Frasco | 125 G Neto Escurrido",
        208,
        125,
    ),
    "B001018002700146": PreservedFood(
        "Paté de atún sin gluten pack 2 LA PIARA",
        "Lata | 75 G Neto Escurrido",
        225,
        75,
        count=2,
    ),
    "B001018002700948": PreservedFood(
        "Crema de lomos de atún suave sin gluten pack 2 LA PIARA",
        "Latas | 150 G",
        150,
        75,
        count=2,
        parsed_count=2,
        corrected_label="Lata | 75 G",
    ),
    "B001018002800318": PreservedFood(
        "Paté de pollo sin gluten pack 2 LA PIARA",
        "Latas | 75 G",
        164,
        75,
        count=2,
        corrected_label="Lata | 75 G",
    ),
    "B001018003300482": PreservedFood(
        "Mejillones de Chile al natural 13-18 piezas EL CORTE INGLES",
        "Lata | 69 G Neto Escurrido",
        112,
        69,
    ),
    "B001018003300490": PreservedFood(
        "Mejillones de Chile en escabeche picantes 13-18 piezas sin gluten EL CORTE INGLES",
        "Lata | 69 G Neto Escurrido",
        112,
        69,
    ),
    "B001018003300599": PreservedFood(
        "Mejillones en escabeche picante DOP de las rías gallegas 12-14 piezas ESCURIS",
        "Lata | 69 G Neto Escurrido",
        111,
        69,
    ),
    "B001018003300607": PreservedFood(
        "Mejillones en salsa vieira DOP de las rías gallegas 12-14 piezas ESCURIS",
        "Lata | 69 G Neto Escurrido",
        111,
        69,
    ),
    "B001018004701118": PreservedFood(
        "Sardinillas picantes en aceite de oliva 16-18 piezas PACO LAFUENTE",
        "Lata | 88 G Neto Escurrido",
        125,
        88,
    ),
    "B001018006600722": PreservedFood(
        "Atún claro en aceite de oliva ligero pack 3 CALVO",
        "Lata | 58 G Neto Escurrido",
        168,
        56,
        count=3,
        corrected_label="Lata | 56 G Neto Escurrido",
    ),
    # Albo 150th anniversary. The photo and the 268 g reading identify 3 + 1 tins.
    "B001018006601209": PreservedFood(
        "Atún claro en aceite de oliva pack 3 ALBO",
        "Lata | 67 G Neto Escurrido",
        268,
        67,
        count=4,
        corrected_name="Atún claro en aceite de oliva, 4 latas (3 + 1) ALBO",
        photo="00118006601209____1__325x325.jpg",
    ),
    "B001018006601233": PreservedFood(
        "Atún en aceite de oliva vuelca fácil pack 3 CALVO",
        "Lata | 52 G Neto Escurrido",
        240,
        52,
        count=3,
    ),
    "B001018006601365": PreservedFood(
        "Atún claro en aceite de oliva vuelca fácil pack 3 CALVO",
        "Lata | 52 G Neto Escurrido",
        195,
        52,
        count=3,
    ),
    "B001018010800896": PreservedFood(
        "Filetes de anchoa en aceite de oliva virgen extra ALBO",
        "Lata | 29 G Neto Escurrido",
        30,
        29,
    ),
    "B001018010802488": PreservedFood(
        "Gilda de anchoa 6 unidades LOREA",
        "Bandeja | 100 G Neto Escurrido",
        180,
        100,
    ),
    "B001018010802496": PreservedFood(
        "Gilda de boquerón 6 unidades LOREA",
        "Bandeja | 100 G Neto Escurrido",
        180,
        100,
    ),
    "B001018010802512": PreservedFood(
        "Filetes de anchoa extra grandes en aceite de oliva pesca del Cantábrico CONSORCIO",
        "Bandeja | 50 G Neto Escurrido",
        65,
        50,
    ),
    "B001018011301118": PreservedFood(
        "Berberechos al natural 35-45 piezas EL CORTE INGLES",
        "Lata | 63 G Neto Escurrido",
        111,
        63,
        photo="00118011301118____1__325x325.jpg",
    ),
    "B001018012702207": PreservedFood(
        "Lomos de bonito del norte al natural OLASAGASTI",
        "Frasco | 135 G Neto Escurrido",
        190,
        135,
    ),
    "B001018012702215": PreservedFood(
        "Lomos de bonito del norte en aceite de oliva OLASAGASTI",
        "Frasco | 135 G Neto Escurrido",
        190,
        135,
    ),
    "B001018012702249": PreservedFood(
        "Bonito del norte en aceite de oliva OLASAGASTI",
        "Lata | 205 G Neto Escurrido",
        175,
        175,
        corrected_label="Lata | 175 G Neto Escurrido",
    ),
    "B001018013200789": PreservedFood(
        "Atún en aceite de girasol CALVO",
        "Lata | 325 G Neto Escurrido",
        500,
        325,
    ),
    "B001018013200847": PreservedFood(
        "Atún claro en aceite de girasol pack 6 EL CORTE INGLES",
        "Lata | 80 G Neto Escurrido",
        336,
        56,
        count=6,
        corrected_label="Lata | 56 G Neto Escurrido",
    ),
    "B001018013200938": PreservedFood(
        "Atún en aceite de girasol vuelca fácil pack 8 CALVO",
        "Lata | 52 G Neto Escurrido",
        520,
        52,
        count=8,
    ),
    "B001018014600227": PreservedFood(
        "Chipirones rellenos en aceite de oliva EL CORTE INGLES SELECTION",
        "Lata | 72 G Neto Escurrido",
        111,
        72,
    ),
    "B001018014600235": PreservedFood(
        "Chipirones rellenos en su tinta EL CORTE INGLES SELECTION",
        "Lata | 72 G Neto Escurrido",
        111,
        72,
    ),
    # Product details and the Portomar table both give 69 g. The shelf tariff agrees.
    "B001018015100557": PreservedFood(
        "Mejillones en escabeche de las rías gallegas 6-8 piezas PORTOMAR",
        "Lata | 68 G Neto Escurrido",
        68,
        69,
        corrected_label="Lata | 69 G Neto Escurrido",
        photo="00118015100557____2__325x325.jpg",
    ),
    "B001018015101530": PreservedFood(
        "Mejillones en escabeche DOP mejillón de Galicia 6-8 piezas ESCURIS",
        "Lata | 70 G Neto Escurrido",
        111,
        70,
    ),
    "B001018015101589": PreservedFood(
        "Mejillones en escabeche DOP mejillón de Galicia medianos 8-10 piezas ESCURIS",
        "Lata | 70 G Neto Escurrido",
        111,
        70,
    ),
    "B001018015101985": PreservedFood(
        "Mejillones en escabeche de Chile pack 3 CALVO",
        "Latas | 120 G Neto Escurrido",
        120,
        40,
        count=3,
        parsed_count=3,
        corrected_label="Lata | 40 G Neto Escurrido",
    ),
    # Calvo 2026 product catalogue, p. 33.
    "B001018016500201": PreservedFood(
        "Sardinas en aceite de oliva bajas en sal CALVO",
        "Lata | 81 G Neto Escurrido",
        84,
        84,
        corrected_label="Lata | 84 G Neto Escurrido",
    ),
    # Calvo 2026 product catalogue, p. 33.
    "B001018016500631": PreservedFood(
        "Filetes de sardina en salsa picantona limpios y sin espinas CALVO",
        "Lata | 70 G Neto Escurrido",
        80,
        70,
    ),
    # Calvo 2026 product catalogue, p. 33.
    "B001018016500649": PreservedFood(
        "Filetes de sardina en aceite de oliva limpios y sin espinas CALVO",
        "Lata | 75 G Neto Escurrido",
        80,
        75,
    ),
    "B001018017000797": PreservedFood(
        "Filetes de caballa del sur en aceite de girasol UBAGO",
        "Lata | 65 G Neto Escurrido",
        85,
        65,
    ),
    "B001018019400383": PreservedFood(
        "Pulpo en aceite de oliva EL CORTE INGLES SELECTION",
        "Lata | 72 G Neto Escurrido",
        111,
        72,
    ),
    "B001018019400391": PreservedFood(
        "Pulpo en salsa marinera EL CORTE INGLES SELECTION",
        "Lata | 72 G Neto Escurrido",
        111,
        72,
    ),
    "B001018019400409": PreservedFood(
        "Pulpo al ajillo EL CORTE INGLES SELECTION",
        "Lata | 72 G Neto Escurrido",
        111,
        72,
    ),
    "B001018022300901": PreservedFood(
        "Champiñón laminado extra pack 3 CIDACOS",
        "Lata | 255 G Neto Escurrido",
        450,
        85,
        count=3,
        corrected_label="Lata | 85 G Neto Escurrido",
    ),
    "B001018022600458": PreservedFood(
        "Carne blanca de cangrejo al natural ROMANOV",
        "Lata | 60 G Neto Escurrido",
        110,
        60,
        photo="00118022600458____1__325x325.jpg",
    ),
    "B001018022600524": PreservedFood(
        "Almejas al natural medianas NAVEGANTE",
        "Lata | 63 G Neto Escurrido",
        111,
        63,
    ),
    "B001018022600532": PreservedFood(
        "Cangrejo real rojo al natural 50% patas CHATKA",
        "Tarro | 150 G Neto Escurrido",
        200,
        150,
    ),
    "B001018023700174": PreservedFood(
        "Espárragos blancos cortos extra medio CIDACOS",
        "Frasco | 115 G Neto Escurrido",
        110,
        110,
        corrected_label="Frasco | 110 G Neto Escurrido",
    ),
    "B001018023703608": PreservedFood(
        "Yemas de espárragos IGP de Navarra muy gruesas VIUDA DE CAYO",
        "Frasco | 140 G Neto Escurrido",
        205,
        140,
    ),
    "B001018024200471": PreservedFood(
        "Guisantes al natural medianos extra pack 3 EL CORTE INGLES",
        "Latas | 130 G Neto Escurrido",
        360,
        120,
        count=3,
        corrected_label="Lata | 120 G Neto Escurrido",
    ),
    "B001018024400055": PreservedFood(
        "Guisantes ecológicos muy finos PEDRO LUIS",
        "Frasco | 230 G Neto Escurrido",
        210,
        230,
    ),
    "B001018025601420": PreservedFood(
        "Tus Ensaladas ensalada rusa GVTARRA",
        "Frasco | 345 G Neto Escurrido",
        540,
        345,
    ),
    "B001018025601446": PreservedFood(
        "Tus Ensaladas ensalada de alubias GVTARRA",
        "Frasco | 335 G Neto Escurrido",
        540,
        335,
    ),
    "B001018026101446": PreservedFood(
        "Pimientos del piquillo extra enteros VENCEROL",
        "Frasco | 350 G Neto Escurrido",
        380,
        350,
    ),
    "B001018026102063": PreservedFood(
        "Pimientos del piquillo extra VENCEROL",
        "Tarro | 620 G Neto Escurrido",
        350,
        620,
    ),
    "B001018027700105": PreservedFood(
        "Pulpa de tomate de agricultura ecológica PEDRO LUIS",
        "Frasco | 400 G Neto Escurrido",
        660,
        660,
        corrected_label="Frasco | 660 G",
    ),
    "B001018028000059": PreservedFood(
        "Menestra Navarra selección GVTARRA",
        "Frasco | 425 G Neto Escurrido",
        400,
        425,
    ),
    "B001018028000539": PreservedFood(
        "Menestra de verduras extra elaborado en Navarra BUJANDA",
        "Frasco | 260 G Neto Escurrido",
        410,
        260,
    ),
    "B001018029900059": PreservedFood(
        "Col lombarda KUHNE",
        "Frasco | 350 G Neto Escurrido",
        335,
        335,
        corrected_label="Frasco | 335 G Neto Escurrido",
    ),
    "B001018029901834": PreservedFood(
        "Espinacas extra EL CORTE INGLES SELECTION",
        "Frasco | 350 G Neto Escurrido",
        425,
        425,
        corrected_label="Frasco | 425 G Neto Escurrido",
    ),
    "B001018029903095": PreservedFood(
        "De Primero judías verdes con patata y zanahoria GVTARRA",
        "Frasco | 380 G Neto Escurrido",
        400,
        380,
    ),
    "B001018029903814": PreservedFood(
        "Acelgas troceadas EL CORTE INGLES",
        "Frasco | 425 G Neto Escurrido",
        661,
        425,
    ),
    "B001018029903889": PreservedFood(
        "Habas extrafinas en aceite de oliva virgen EL CORTE INGLES",
        "Lata | 290 G Neto Escurrido",
        410,
        290,
    ),
    "B001018029904044": PreservedFood(
        "Cardo LODOSA",
        "Frasco | 400 G Neto Escurrido",
        600,
        400,
    ),
    "B001018029904051": PreservedFood(
        "Habas fritas mini baby ALSUR",
        "Frasco | 150 G Neto Escurrido",
        225,
        150,
    ),
    "B001018029904127": PreservedFood(
        "Pencas de acelga troceada PEDRO LUIS",
        "Frasco | 425 G Neto Escurrido",
        660,
        425,
    ),
    "B001018030302691": PreservedFood(
        "Real cóctel de frutas ZALEA",
        "Lata | 480 G Neto Escurrido",
        839,
        480,
    ),
    "B001018030800512": PreservedFood(
        "Real melocotón en almíbar lígero en mitades ZALEA",
        "Galon | 900 G Neto Escurrido",
        1000,
        900,
    ),
    "B001018030800587": PreservedFood(
        "Melocotón en almíbar en mitades calidad extra MENSAJERO",
        "Lata | 480 G Neto Escurrido",
        840,
        480,
    ),
    "B001018030800678": PreservedFood(
        "Real melocotón en almíbar lígero extra en mitades ZALEA",
        "Lata | 480 G Neto Escurrido",
        840,
        480,
        photo="00118030800678____2__325x325.jpg",
    ),
    "B001018030800728": PreservedFood(
        "Real melocotón en almíbar lígero extra entero 3 piezas ZALEA",
        "Frasco | 330 G Neto Escurrido",
        700,
        330,
    ),
    "B001018030800736": PreservedFood(
        "Real melocotón en almíbar lígero extra entero ZALEA",
        "Galon | 1260 G Neto Escurrido",
        2649,
        1260,
    ),
    # Del Monte Gold 2 x 227 g, drained 2 x 140 g (Bolton FT-MK-146).
    # The drained amount in the ingredient panel matches the tariff.
    "B001018023702691": PreservedFood(
        "Espárragos verdes delgados EL CORTE INGLES",
        "Frasco | 190 G Neto Escurrido",
        190,
        185,
        corrected_label="Frasco | 185 G Neto Escurrido",
        photo="00118023702691____5__325x325.jpg",
    ),
    "B001018031000427": PreservedFood(
        "Piña gold en rodajas en su jugo pack 2 DEL MONTE",
        "Lata | 227 G Neto Escurrido",
        280,
        140,
        count=2,
        corrected_label="Lata | 140 G Neto Escurrido",
    ),
    # Del Monte 3 x 230 g, drained 3 x 145 g (Bolton FT-MK-178).
    "B001018031000641": PreservedFood(
        "Piña en rodajas en su jugo pack 3 DEL MONTE",
        "Latas | 140 G Neto Escurrido",
        690,
        145,
        count=3,
        corrected_label="Lata | 145 G Neto Escurrido",
        photo="00118031000641____3__325x325.jpg",
    ),
    "B001018034901746": PreservedFood(
        "Pechuga de pollo braseada con patatas y salsa de queso sin gluten CARRETILLA",
        "Envase | 300 G Neto Escurrido",
        285,
        285,
        corrected_label="Envase | 285 G",
    ),
    "B001018040400683": PreservedFood(
        "Aceitunas verdes manzanilla deshuesadas EL CORTE INGLES",
        "Envase | 210 G Neto Escurrido",
        480,
        210,
        corrected_name="Aceitunas verdes manzanilla deshuesadas, 3 envases EL CORTE INGLES",
        photo="00120940402819____2__325x325.jpg",
    ),
    "B001018040600993": PreservedFood(
        "Aceitunas rellenas de pimiento Sin Gluten SERPIS",
        "Lata | 130 G Neto Escurrido",
        300,
        130,
    ),
    "B001018040601058": PreservedFood(
        (
            "Aceitunas verdes rellenas de boquerón aliñadas con vinagre, "
            "ajo y perejil Marinas LA ESPAÑOLA"
        ),
        "Lata | 130 G Neto Escurrido",
        300,
        130,
    ),
    "B001018040601264": PreservedFood(
        "Aceitunas verdes rellenas de anchoa sin gluten y sin lactosa SERPIS",
        "Lata | 130 G Neto Escurrido",
        300,
        130,
    ),
    "B001018040601272": PreservedFood(
        (
            "Aceitunas verdes rellenas de anchoa + lígeras 35% menos sal "
            "sin gluten y sin lactosa SERPIS"
        ),
        "Lata | 130 G Neto Escurrido",
        300,
        130,
    ),
    # The gold Gildas can differs from the red Clásicas can of the same size.
    "B001018040601306": PreservedFood(
        "Aceitunas rellenas de anchoa Clásicas LA ESPAÑOLA",
        "Lata | 130 G Neto Escurrido",
        300,
        130,
        corrected_name=(
            "Aceitunas verdes rellenas de Gildas con anchoa, jalapeño y guindilla LA ESPAÑOLA"
        ),
        photo="00118040601306____3__325x325.jpg",
    ),
    "B001018040700116": PreservedFood(
        "Tapas pepinillos sabor dulce KUHNE",
        "Frasco | 190 G Neto Escurrido",
        330,
        190,
    ),
    "B001018040700561": PreservedFood(
        "Pepinillos pequeños sabor anchoa SERPIS",
        "Frasco | 180 G Neto Escurrido",
        330,
        180,
    ),
    "B001018040900237": PreservedFood(
        "Aceitunas cacereñas negras con hueso SERPIS",
        "Lata | 160 G Neto Escurrido",
        300,
        160,
    ),
    "B001018040900294": PreservedFood(
        "Aceituna negras cacereñas sin hueso SERPIS",
        "Lata | 130 G Neto Escurrido",
        300,
        130,
    ),
    "B001018041200157": PreservedFood(
        "Toreras cóctel ajo y aceite de oliva KIMBO",
        "Frasco | 180 G Neto Escurrido",
        345,
        180,
        photo="00120965000423____1__325x325.jpg",
    ),
    "B001018041300106": PreservedFood(
        "Banderillas picantes frasco EL CORTE INGLES",
        "Frasco | 160 G Neto Escurrido",
        330,
        160,
    ),
    "B001018041300130": PreservedFood(
        "Toreras gildas con anchoas KIMBO",
        "Envase | 110 G Neto Escurrido",
        250,
        110,
        photo="00120965100264____1__325x325.jpg",
    ),
    "B001018041300205": PreservedFood(
        "Monteras de toreras no picantes aliñadas con aceite de oliva y anchoa natural KIMBO",
        "Lata | 120 G Neto Escurrido",
        330,
        120,
    ),
    "B001018041300213": PreservedFood(
        "Monteras de toreras picantes aliñadas con aceite de oliva y anchoa natural KIMBO",
        "Lata | 120 G Neto Escurrido",
        330,
        120,
    ),
    "B001018041400260": PreservedFood(
        "Ajos aliñados EL CORTE INGLES",
        "Frasco | 150 G Neto Escurrido",
        250,
        150,
    ),
    "B001018042100059": PreservedFood(
        "Judías verdes finas enteras BONDUELLE",
        "Frasco | 280 G Neto Escurrido",
        360,
        280,
    ),
    "B001018047500022": PreservedFood(
        "Aceitunas negras cacereñas aliñadas sin hueso Morenas del Sur SARASA",
        "Lata | 150 G Neto Escurrido",
        350,
        150,
    ),
    "B001018835600133": PreservedFood(
        "Gildas de guindillas ácidas, anchoa y aceitunas ALBIZABAL",
        "Envase | 250 G Neto Escurrido",
        500,
        250,
    ),
}
