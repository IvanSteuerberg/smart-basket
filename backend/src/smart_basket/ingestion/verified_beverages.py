"""El Corte Inglés drinks whose archived tariffs use a different quantity.

Volumes are in millilitres per container. Check the original parse as well
as the name, package and photo revision before applying a correction.
Count bottles and cans only, never giveaway glasses. The two corrected
labels preserve the actual capacity of the pomelo bottle and the red vermouth.
"""

from decimal import Decimal
from typing import NamedTuple


class Beverage(NamedTuple):
    name: str
    label: str
    parsed_ml: int
    ml: int
    photo: str
    count: int = 1
    corrected_label: str | None = None
    corrected_name: str | None = None

    @property
    def parsed(self) -> tuple[Decimal, str, int]:
        return Decimal(self.parsed_ml).scaleb(-3), "l", 1

    @property
    def verified(self) -> tuple[Decimal, str, int]:
        return Decimal(self.ml).scaleb(-3), "l", self.count


ECI_BEVERAGES: dict[str, Beverage] = {
    "B001013355102461": Beverage(
        "Vino fino en rama DO Jerez-Xérès-Sherry TIO PEPE",
        "Botella | 75 Cl",
        700,
        750,
        "00113355102461____31__325x325.jpg",
    ),
    "B001018600301073": Beverage(
        "Cerveza rubia 100% Malta pack 12 AMSTEL",
        "Latas | 33 Cl",
        3747,
        330,
        "00118600301073____17__325x325.jpg",
        count=12,
    ),
    "B001018614002154": Beverage(
        "Refresco de té al limón NESTEA",
        "Botella | 1,5 L",
        1567,
        1500,
        "00118614002154____1__325x325.jpg",
    ),
    "B001018614002170": Beverage(
        "Refresco de té al limón sin azúcar NESTEA",
        "Botella | 1,5 L",
        1571,
        1500,
        "00118614002170____1__325x325.jpg",
    ),
    "B001018614002204": Beverage(
        "Refresco de té al limón NESTEA",
        "Botella | 50 Cl",
        524,
        500,
        "00118614002204____1__325x325.jpg",
    ),
    "B001018616402212": Beverage(
        "Refresco de pomelo con gas SCHWEPPES",
        "Botella | 1,5 Ml",
        1496,
        1500,
        "00118616402212____1__325x325.jpg",
        corrected_label="Botella | 1,5 L",
    ),
    "B001018622500983": Beverage(
        "Refresco de cola sin azúcar sabor a lima pack 9 PEPSI ZERO",
        "Latas | 33 Cl",
        3971,
        330,
        "00118622500983____8__325x325.jpg",
        count=9,
    ),
    "B001018716800430": Beverage(
        "Vermut rojo LACUESTA",
        "Botella | 70 Cl",
        750,
        750,
        "00118716800430____4__325x325.jpg",
        corrected_label="Botella | 75 Cl",
    ),
    "B001018720402066": Beverage(
        "Luscious Nectar whisky escocés 12 años THE SINGLETON",
        "Botella | 70 Cl",
        750,
        700,
        "00118720402066____1__325x325.jpg",
    ),
    "B001018720801713": Beverage(
        "Ginebra botánica F DE FORMENTERA",
        "Botella | 70 Cl",
        750,
        700,
        "00118720801713____2__325x325.jpg",
    ),
    "B001018722900729": Beverage(
        "Apple whiskey de Tennessee JACK DANIEL'S",
        "Botella | 70 Cl",
        750,
        700,
        "00118722900729____8__325x325.jpg",
    ),
    "B001018722900745": Beverage(
        "Whisky escocés blended 10 años BALLANTINE'S",
        "Botella | 70 Cl",
        750,
        700,
        "00118722900745____12__325x325.jpg",
    ),
    "B001018730902139": Beverage(
        "Champagne Prestige Brut DO Champagne estuche 6 MARTEL",
        "Botellas | 75 Cl",
        750,
        750,
        "00118730902139____3__325x325.jpg",
        count=6,
    ),
    "B001018734700828": Beverage(
        "Mezcal joven artesano elaborado con 100% agave Oaxaca CASAMIGOS",
        "Botella | 70 Cl",
        750,
        700,
        "00118734700828____2__325x325.jpg",
    ),
    "B001018761501685": Beverage(
        "Vino rosado pinot noir Pago las Alminietas DO Somontano VIÑAS DEL VERO",
        "Botella | 75 Cl",
        1000,
        750,
        "00118761501685____10__325x325.jpg",
    ),
    "B001018766301511": Beverage(
        "Vino blanco verdejo DO Rueda MARQUES DE CACERES",
        "Botella | 75 Cl",
        1000,
        750,
        "00118766301511____9__325x325.jpg",
    ),
    "B001018766302253": Beverage(
        "Vino blanco selección DO Rueda caja 4 + 4 copas CUATRO RAYAS",
        "Botellas | 75 Cl",
        750,
        750,
        "00118766302253____1__325x325.jpg",
        count=4,
    ),
    "B001018782303012": Beverage(
        "Vino tinto tempranillo reserva DOCa Rioja MURUA",
        "Botella | 75 Cl",
        1000,
        750,
        "00118782303012____11__325x325.jpg",
        corrected_name="VS Murua vino tinto crianza DOCa Rioja",
    ),
    "B001018784212500": Beverage(
        (
            "Vino tinto reserva DOCa Rioja 2 botellas + vino tinto crianza "
            "DOCa Rioja Estuche 3 VIÑA POMAL"
        ),
        "Botellas | 75 Cl",
        750,
        750,
        "00118784212500____6__325x325.jpg",
        count=3,
    ),
    "B001018822701225": Beverage(
        "Protein bebida de caramelo hazelnut con café STARBUCKS",
        "Botella | 330 Ml",
        343,
        330,
        "00118822701225____2__325x325.jpg",
    ),
    "B001018822701233": Beverage(
        "Protein bebida de chocolate mocha con café STARBUCKS",
        "Botella | 330 Ml",
        343,
        330,
        "00118822701233____2__325x325.jpg",
    ),
    "B001018822701431": Beverage(
        "Caffé Latte proteínas 0% azúcares añadidos 0% edulcorantes KAIKU",
        "Botella | 330 Ml",
        345,
        330,
        "00118822701431____1__325x325.jpg",
    ),
    "B001018822701449": Beverage(
        "Caffé Latte proteínas Capuccino 100% café Arábica KAIKU",
        "Botella | 330 Ml",
        346,
        330,
        "00118822701449____1__325x325.jpg",
    ),
    "B001018823901246": Beverage(
        "Macchiatto café con leche 100% arábica EL CORTE INGLES",
        "Vaso | 250 Ml",
        240,
        250,
        "00118823901246____1__325x325.jpg",
    ),
    "B001018823901253": Beverage(
        "Cappuccino café 100% arábica EL CORTE INGLES",
        "Vaso | 250 Ml",
        240,
        250,
        "00118823901253____1__325x325.jpg",
    ),
    "B001018823901261": Beverage(
        "Expresso café 100% arábica EL CORTE INGLES",
        "Vaso | 250 Ml",
        240,
        250,
        "00118823901261____1__325x325.jpg",
        corrected_name="Espresso con leche, café 100% arábica EL CORTE INGLES",
    ),
    "B001018823901287": Beverage(
        "Oat Caramel Macchiato bebida láctea de café con bebida de avena y caramelo STARBUCKS",
        "Vaso | 220 Ml",
        227,
        220,
        "00118823901287____1__325x325.jpg",
    ),
    "B001018827001860": Beverage(
        "Zumo el príncipe azul manzana, agua de coco, lima, espirulina y vitaminas INNOCENT",
        "Botella | 330 Ml",
        348,
        330,
        "00118827001860____1__325x325.jpg",
    ),
    "B001018827201148": Beverage(
        "Súper Smoothie defensa exótica mandarina, zanahoria, manzana y jengibre INNOCENT",
        "Botella | 300 Ml",
        318,
        300,
        "00118827201148____1__325x325.jpg",
    ),
    "B001020605500022": Beverage(
        "Leche de cabra semidesnatada ecológica SANTA GADEA",
        "Brik | 1 L",
        1033,
        1000,
        "00120605500022____4__325x325.jpg",
    ),
    "B001020616000368": Beverage(
        (
            "Vita Calcio bebida láctea con calcio, colágeno, proteína, "
            "magnesio y vitaminas D y B12 y leche desnatada PULEVA"
        ),
        "Brik | 1 L",
        1101,
        1000,
        "00120616000368____4__325x325.jpg",
    ),
    "B001020616200513": Beverage(
        "Bebida láctea de café Capuccino con leche sin gluten PULEVA SELECCION",
        "Botella | 220 Ml",
        240,
        220,
        "00120616200513____3__325x325.jpg",
    ),
    "B001020616200984": Beverage(
        "Opti Pro batido de vainilla con leche desnatada ultrafiltrada sin lactosa RIO",
        "Botella | 330 Ml",
        341,
        330,
        "00120911802484____2__325x325.jpg",
    ),
    "B001020616200992": Beverage(
        "Opti Pro bebida de café con leche desnatada ultrafiltrada sin lactosa RIO",
        "Botella | 330 Ml",
        341,
        330,
        "00120911802492____2__325x325.jpg",
    ),
    "B001020616201008": Beverage(
        "Opti Pro batido de chocolate con leche desnatada ultrafiltrada sin lactosa RIO",
        "Botella | 330 Ml",
        341,
        330,
        "00120911802500____2__325x325.jpg",
    ),
    "B001020616201024": Beverage(
        "Go Chill Caffé Latte bebida láctea con café DELTA",
        "Vaso | 230 Ml",
        243,
        230,
        "00120911802526____2__325x325.jpg",
    ),
    "B001020616201032": Beverage(
        "Go Chill Capuccino bebida láctea con café DELTA",
        "Vaso | 230 Ml",
        243,
        230,
        "00120911802534____2__325x325.jpg",
    ),
    "B001020616201040": Beverage(
        "Go Chill Caramel Machiatto bebida láctea con café DELTA",
        "Vaso | 230 Ml",
        243,
        230,
        "00120911802542____2__325x325.jpg",
    ),
    "B001020616201438": Beverage(
        "Go Chill cookies and cream bebida láctea con café DELTA",
        "Vaso | 230 Ml",
        243,
        230,
        "00120616201438____1__325x325.jpg",
    ),
    "B001020616201487": Beverage(
        "Bebida láctea cremosa cacao africano PASCUAL LATEADO",
        "Botella | 230 Ml",
        242,
        230,
        "00120616201487____1__325x325.jpg",
    ),
    "B001020616201503": Beverage(
        "Bebida láctea cremosa café arábica PASCUAL LATEADO",
        "Botella | 230 Ml",
        239,
        230,
        "00120616201503____1__325x325.jpg",
    ),
    "B001020616400709": Beverage(
        "Dinamic Protein leche sin lactosa enriquecida con proteínas baja en grasa PASCUAL",
        "Brik | 1 L",
        1044,
        1000,
        "00120616400709____1__325x325.jpg",
    ),
    "B001020616901029": Beverage(
        "Bebida de avena sin gluten YOSOY BARISTA",
        "Brik | 1 L",
        1034,
        1000,
        "00120616901029____4__325x325.jpg",
    ),
    "B001020616901250": Beverage(
        "Barista Edition bebida de avena sabor vainilla vegana OATLY",
        "Brik | 1 L",
        1066,
        1000,
        "00120616901250____1__325x325.jpg",
    ),
    "B001020616901268": Beverage(
        "Barista Edition bebida de avena sabor caramelo vegana OATLY",
        "Brik | 1 L",
        1066,
        1000,
        "00120616901268____1__325x325.jpg",
    ),
}
