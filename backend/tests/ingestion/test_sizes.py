"""The shared size parser: legacy results are unchanged and the new rules fill the gaps (I20 E1)."""

import unicodedata
from decimal import Decimal as D

import pytest

from smart_basket.ingestion.sizes import _legacy_parse, parse_size


@pytest.mark.parametrize(
    ("name", "quantity", "unit", "pack"),
    [
        ("Galletas 4 Unds 300 Grs", D("0.3000"), "kg", 1),
        ("Galletas Marca 4 Unds 300 Grs", D("0.3000"), "kg", 1),
        ("Yogur 4 x 125 grs", D("0.1250"), "kg", 4),
        ("Yogur 2 unds x 125 grs", D("0.1250"), "kg", 2),
        ("Detergente 2 x 40 lavados", D("40"), "ud", 2),
        ("Detergente 3x30 lavados", D("30"), "ud", 3),
        ("Arroz Marca 1 Kg", D("1.0000"), "kg", 1),
        ("Detergente 40 lavados", D("40"), "ud", 1),
        ("Detergente Marca 40 Lavados", D("40"), "ud", 1),
        ("Infusión 20 sobres", D("20"), "ud", 1),
        ("Café 10 cápsulas", D("10"), "ud", 1),
        ("Café El Corte Inglés 10 Cápsulas", D("10"), "ud", 1),
        ("Ibuprofeno 20 comprimidos", D("20"), "ud", 1),
        ("Pañuelos 6 unds", D("6"), "ud", 1),
        ("Pañuelos Carrefour 6 Unds", D("6"), "ud", 1),
        ("Plátano de Canarias kilo", D("1.0000"), "kg", 1),
        ("Tomate pera al peso", D("1.0000"), "kg", 1),
        ("Almendra granel", D("1.0000"), "kg", 1),
        ("Almendra a granel", D("1.0000"), "kg", 1),
        ("Jamón serrano kilo y medio", None, None, 1),
        ("Leche Gadis 1,5 L", D("1.5"), "l", 1),
        ("Vino 1,75cl", D("0.0175"), "l", 1),
        ("Leche 1,5L", D("1.5"), "l", 1),
    ],
)
def test_parse_size_reads_the_criteria_and_chain_shapes(name, quantity, unit, pack):
    assert parse_size(name) == (quantity, unit, pack)


@pytest.mark.parametrize("name", ["Bolsa reutilizable", "Producto sin tamaño", "Pan de molde"])
def test_parse_size_never_invents_a_size(name):
    assert parse_size(name) == (None, None, 1)


def test_parse_size_normalizes_decomposed_accents():
    name = unicodedata.normalize("NFD", "Café 10 cápsulas")
    assert name != unicodedata.normalize("NFC", name)
    assert parse_size(name) == (D("10"), "ud", 1)


#: Names the old parser already interpreted; `parse_size` must answer exactly the same.
LEGACY_NAMES = [
    "Actimel 12 x 100 g",
    "Vitalinea 4x100g",
    "Danone pack 4 x 125 g",
    "Cerveza pack 6 x 33 cl",
    "Actimel pack 6",
    "Pack de 8 botellas",
    "Leche 1,5 L",
    "Vino 1,75cl",
    "Agua 500 ml",
    "Refresco 2 l",
    "Harina 1 kg",
    "Arroz 1 Kg",
    "Azúcar 1 kilo",
    "Sal 500 gr",
    "Café 250 g",
    "Galletas 200 gramos",
    "Aceite 1 litro",
    "Zumo 1 litros",
    "Yogur 125 gr",
    "Pasta 500 g",
    "Atún 3 x 80 g",
    "Cerveza 6 x 33 cl",
    "Agua 8 x 1,5 l",
    "Huevos 12 uds",
    "Yogures 4 unidades",
    "Pan 1 ud",
    "Mantequilla 1 x 250 g",
    "Tomate 1 kg",
    "Chocolate 125 g",
    "Detergente 30 ud",
]


@pytest.mark.parametrize("name", LEGACY_NAMES)
def test_parse_size_does_not_change_what_the_legacy_parser_interprets(name):
    legacy = _legacy_parse(name)
    assert legacy[0] is not None
    assert parse_size(name) == legacy


@pytest.mark.parametrize(
    ("name", "quantity", "unit", "pack"),
    [
        ("Cepillo de dientes suave Marca 1 unidad", D("1"), "ud", 1),
        ("Huevo ecológico Marca M/L 6u", D("6"), "ud", 1),
        ("Huevos camperos Marca clase M 6 u", D("6"), "ud", 1),
        ("Manzanilla Marca con anís 25 bolsitas", D("25"), "ud", 1),
        ("Papel higiénico Marca doble rollo 12 Rollos", D("12"), "ud", 1),
        ("Insecticida eléctrico Marca 3 recambios", D("3"), "ud", 1),
        ("Infusión Marca té rojo 20 Filtros", D("20"), "ud", 1),
        ("Rodaballo de crianza 1-2 el kilo", D("1.0000"), "kg", 1),
        ("Nuez cáscara calibre 32mm+ kilo", D("1.0000"), "kg", 1),
        ("Queso semicurado Marca, Pieza/Kilo", D("1.0000"), "kg", 1),
        ("Jamón serrano 18 meses al corte kilo y medio", None, None, 1),
        ("Uva blanca 2 kilos", D("2.0000"), "kg", 1),
        ("Tinte rubio oscuro nº 6.1 Marca", None, None, 1),
        ("Film transparente Marca 30 metros", None, None, 1),
    ],
)
def test_more_count_words_and_trailing_kilo(name, quantity, unit, pack):
    assert parse_size(name) == (quantity, unit, pack)
