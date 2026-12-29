"""The shared size parser: legacy results are unchanged and the new rules fill the gaps (I20 E1)."""

import unicodedata
from decimal import Decimal as D

import pytest

from smart_basket.ingestion.sizes import (
    LOOSE_PACKAGING,
    _legacy_parse,
    checked_by_unit_price,
    comparable_size,
    counted_pack_size,
    grade_numbers,
    has_sized_pack,
    labelled_size,
    parse_measures,
    parse_size,
    product_measures,
    promo_pack_size,
    read_size,
    size_text,
    sold_by_the_kilo,
    states_no_size,
)


@pytest.mark.parametrize(
    ("name", "unit", "old", "qty", "count"),
    [
        ("Mantequilla 10 pastillas x 11,5 g", "kg", "0.0115", "0.0115", 10),
        ("Mantequilla pack de 10 porciones de 11,5 g.", "kg", "0.0115", "0.0115", 10),
        ("Ketchup bolsitas 12 u 10 g", "kg", "0.010", "0.010", 12),
        ("Bebida de té al melocotón 6 uds. 330 ml.", "l", "0.33", "0.33", 6),
        ("Cerveza frigopack 10 latas 33 cl", "l", "0.33", "0.33", 10),
        ("Cervezas pack 12 uds, de 33 cl.", "l", "0.33", "0.33", 12),
        ("Cerveza lata 33 Cl X 10 Unds", "l", "0.33", "0.33", 10),
        ("Néctar Pack-6 Un X 200Ml", "l", "0.2", "0.2", 6),
        ("Caja de 6 botella de vino tinto 75 cl.", "l", "0.75", "0.75", 6),
        ("Yogur alto en proteínas (40 g) 500 g.", "kg", "0.04", "0.5", 1),
        ("Tortitas 123, 5g.", "kg", "0.005", "0.1235", 1),
    ],
)
def test_label_repair_is_idempotent(name, unit, old, qty, count):
    fixed = labelled_size(name, (D(old), unit, 1))
    assert fixed == (D(qty), unit, count)
    assert labelled_size(name, fixed) is None


@pytest.mark.parametrize(
    ("name", "unit", "old"),
    [
        ("MAGGI Cubitos de caldo 32 pastillas x 128 g.", "kg", "0.128"),
        ("Barritas 10 uds 50 g.", "kg", "0.050"),
        ("Ketchup bolsitas 12 u 10 g + 2 gratis", "kg", "0.01"),
        ("Ketchup bolsitas 12 u 10 g 120 g", "kg", "0.01"),
        ("Ketchup bolsitas 12 u 10 g", "kg", "0.12"),
        ("Complejo vitamínico pack 12 uds. 120 ml", "l", "0.12"),
        ("Tabletas 40 g proteínas (20 g) 180 g", "kg", "0.02"),
        ("Yogur alto en proteínas (40 g) 500 g.", "kg", "0.25"),
    ],
)
def test_label_repair_requires_consistent_unit_evidence(name, unit, old):
    assert labelled_size(name, (D(old), unit, 1)) is None


def test_ingestion_reprices_pack_without_changing_sale_price():
    from smart_basket.ingestion.base import ProductObservation
    from smart_basket.ingestion.store import _quality_checked

    original = ProductObservation(
        "item",
        "Ketchup bolsitas 12 u 10 g",
        None,
        None,
        "sauces",
        D("0.01"),
        "kg",
        1,
        D("1.89"),
        D("189"),
    )
    fixed = _quality_checked(original)
    assert fixed.price == original.price
    assert fixed.price_per_unit == D("15.75")
    assert _quality_checked(fixed) == fixed


def test_capsule_box_count_only_combines_explicit_counts_for_alimerka():
    name = "Café espresso 16 cápsulas. pack de 3"
    parsed = read_size("alimerka", name, None)
    assert parsed == (D(16), "ud", 3)
    assert product_measures(*parsed, name) == {"ud": 48}
    assert read_size("dia", name, None) == (D(1), "ud", 3)
    assert read_size("alimerka", "Café intensidad 7 cápsulas pack 3", None) == (D(1), "ud", 3)
    assert read_size("alimerka", "Café 16+4 cápsulas pack 3", None) != (D(4), "ud", 3)
    assert read_size("alimerka", "Café 160 g. pack 3", None)[1] == "kg"


@pytest.mark.parametrize(
    ("name", "expected", "pieces"),
    [
        ("Comida gatos 4 x 85 g + 2 gratis", (D("0.085"), "kg", 6), 6),
        ("Sopa sobre 2x71g + 1 sobre gratis", (D("0.071"), "kg", 3), 3),
        ("Bombones 2 x 103 gr + 1 gratis", (D("0.103"), "kg", 3), 3),
        ("Bombones 2 x 198 gr + 1 gratis 187 g.", (D("0.583"), "kg", 1), 3),
    ],
)
def test_gift_in_a_multipack_counts_its_own_weight_and_pieces(name, expected, pieces):
    assert promo_pack_size(name, parse_size(name)) == expected
    measures = product_measures(*expected, name)
    assert measures == {"kg": expected[0] * expected[2], "ud": D(pieces)}


@pytest.mark.parametrize(
    ("name", "quantity", "outer", "inner"),
    [
        ("Gel pack de 2 unidades de 60 lavados", 2, 2, 60),
        ("Chicles 4 paquetes de 10 ud.", 10, 4, 10),
        ("Toallitas con 4 paquetes de 60 unidades", 60, 4, 60),
    ],
)
def test_count_both_levels_when_the_source_reports_just_one(name, quantity, outer, inner):
    assert counted_pack_size(name, (D(quantity), "ud", 1)) == (D(inner), "ud", outer)


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("Pack de 4 paquetes de 54 ud.", (D(216), "ud", 1)),
        ("Pack de 2 unidades de 50 lavados", (D(50), "ud", 2)),
        ("Pack de 2 unidades de 50 lavados", (D(80), "ud", 1)),
        ("Pack de 2 unidades de 50 lavados", (D(2), "l", 1)),
        ("Pack de 2 unidades de 50 lavados 3 l", (D(50), "ud", 1)),
        ("Pack de 2 unidades 50 lavados", (D(50), "ud", 1)),
        ("Gel 2 unidades de 50 lavados + 10 gratis", (D(50), "ud", 1)),
        ("Gel 2 unidades de 50 lavados (100 lavados)", (D(50), "ud", 1)),
    ],
)
def test_ambiguous_units_or_already_counted_packs_keep_the_source(name, size):
    assert counted_pack_size(name, size) is None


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
        ("Vino 1,75cl", D("1.75"), "l", 1),  # no wine comes by the 17.5 ml: litres meant
        ("Leche 1,5L", D("1.5"), "l", 1),
    ],
)
def test_parse_size_reads_the_criteria_and_chain_shapes(name, quantity, unit, pack):
    assert parse_size(name) == (quantity, unit, pack)


@pytest.mark.parametrize(
    ("name", "grams", "count"),
    [
        ("Barras de chocolate blanco 5 x 2x23 g) 230 g.", 23, 10),
        ("Barritas de chocolate 3 x (2 x 25 g.) 150 g.", 25, 6),
        ("Chocolatina pack 3 x (2x25 g)", 25, 6),
        ("Galletas 4 × 3 X 20 g 240 g", 20, 12),
    ],
)
def test_nested_packs_count_each_piece_once(name, grams, count):
    weight = D(grams) / 1000
    assert parse_size(name) == (weight, "kg", count)
    assert parse_measures(name) == {"kg": weight * count, "ud": D(count)}


@pytest.mark.parametrize(
    "name",
    [
        "Oferta 3 x 2 x 25 g",
        "Barritas pack 3 x (2 x 25 g) 50 g",
        "Barritas 2 + 3 x (2 x 25 g) 150 g",
        "Barritas 3 x (2 x 25 g)",
        "Barritas pack 3 x 2 x 25 g",
    ],
)
def test_an_unconfirmed_outer_multiplier_leaves_the_inner_pack_alone(name):
    assert parse_size(name) == (D("0.025"), "kg", 2)
    assert parse_measures(name) == {"kg": D("0.05"), "ud": D(2)}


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


@pytest.mark.parametrize(
    ("name", "quantity", "unit", "pack"),
    [
        # With `x` or `de` the weight is per unit and the count is the pack.
        ("Marca Atún en aceite de girasol pack 3 uds. x 52 g.", D("0.0520"), "kg", 3),
        ("Marca Atún en aceite pack 6 uds.x 52 g.", D("0.0520"), "kg", 6),
        ("Marca Refresco de cola pack lata 28 uds x 330 ml.", D("0.3300"), "l", 28),
        ("Marca Yogur vainilla ecológico 2 uds. de 125 gr,", D("0.1250"), "kg", 2),
        ("Comida húmeda para gatos Marca pack de 4 unidades de 85 g.", D("0.0850"), "kg", 4),
        ("Yogur Marca Sabor Limon Pack 4 Unds X 120 Grs", D("0.1200"), "kg", 4),
        # Without a separator the weight is the package total.
        ("Barritas de barquillo Marca pack 3 unidades 129 g", D("0.1290"), "kg", 1),
        ("Marca Caramelos de eucalipto, 4 uds. 128 g.", D("0.1280"), "kg", 1),
        ("Marca Barritas de cereales sin gluten 5 ud.124 g.", D("0.1240"), "kg", 1),
        ("Pan de leche Marca 12 Unds 480 Grs", D("0.4800"), "kg", 1),
        # A pack declared only by its count takes the weight written elsewhere in the name.
        ("Arroz basmati guarnición 125 grs. pack 2 Marca", D("0.1250"), "kg", 2),
        ("Refresco Marca Naranja Pack 2 X 1,5 Lt.", D("1.5000"), "l", 2),
        # A count with no weight or volume stays a count.
        ("Supremas de salmón sin piel 2 unidades Marca", D("2"), "ud", 1),
        ("Marca Caldo de pollo pack 4", D("1"), "ud", 4),
    ],
)
def test_a_weight_after_a_unit_count_wins_over_the_count(name, quantity, unit, pack):
    assert parse_size(name) == (quantity, unit, pack)


@pytest.mark.parametrize(
    ("name", "quantity", "unit", "pack"),
    [
        # A weight range says who the product is for, not how much the package holds.
        ("Pañales Dodot bebé seco T5 (11-16 kg.) 152 ud.", "152", "ud", 1),
        ("Pañales 8-15 kg talla 4 Dia Planeta Bebé 44 unidades", "44", "ud", 1),
        ("Pañales premium Carrefour Baby T4 (7kg.-18kg.) 40 ud.", "40", "ud", 1),
        ("Pienso para perros de 10 a 25 kg Marca 3 kg", "3", "kg", 1),
        ("Pulpo congelado mediano REY DEL PULPO (1-2 kg) kilo", "1", "kg", 1),
        # Spelled-out units and a count with the size somewhere else in the name.
        ("HOLBRAND Cerveza sin alcohol pack de 12 latas de 33 centilitros.", "0.33", "l", 12),
        ("AGUA mineral con gas pack de 6 uds. de botellas de 25 cl.", "0.25", "l", 6),
        ("NESTEA Bebida te al limón pack 6 uds lata 33 cl", "0.33", "l", 6),
        ("MAHOU Cerveza pack 12 uds. x. 25 cl.", "0.25", "l", 12),
        ("MEXIFOODS Tortillas de trigo 6 uds, 370 g.", "0.37", "kg", 1),
        ("ORBIT Chicles sabor fresa, 46 uds, 64 g.", "0.064", "kg", 1),
    ],
)
def test_ranges_spelled_units_and_a_size_apart_from_the_count(name, quantity, unit, pack):
    assert parse_size(name) == (D(quantity).quantize(D("0.0001")), unit, pack)


@pytest.mark.parametrize(
    ("name", "quantity", "unit", "pack"),
    [
        # An open weight bound says whom the product is for; the count is the size.
        ("Pañal Dodot T-7 (+15 Kg) 60 Unds", "60", "ud", 1),
        ("Pañal DODOT Activity extra T6+ 14kg+ 44 unidades", "44", "ud", 1),
        ("Pañal DODOT sensitive T6 >13KG 37 unidades", "37", "ud", 1),
        ("Pañales Dodot Sensitive T0 (hasta 3 kg) 24 ud.", "24", "ud", 1),
        ("Pañales prematuro menos de 3 kg talla 0 DODOT bolsa | 24 unidades", "24", "ud", 1),
        # Without another size in the name the bound is all there is, and it stays.
        ("Dorada de más de 1 kg", "1", "kg", 1),
        ("Naranjas malla +2 kg", "2", "kg", 1),
        ("Patata malla 3 kg+1 kg gratis", "3", "kg", 1),
    ],
)
def test_an_open_weight_bound_gives_way_to_a_size_of_its_own(name, quantity, unit, pack):
    assert parse_size(name) == (D(quantity).quantize(D("0.0001")), unit, pack)


@pytest.mark.parametrize(
    "name",
    [
        "Pañales unisex de 9 a 15 kg talla 4 elásticos EL CORTE INGLES",
        "Langostino vannamei cocido 40 - 50 kg",
        "Merluza del pincho 2-3 kg",
    ],
)
def test_a_weight_range_alone_is_not_a_size(name):
    assert parse_size(name) == (None, None, 1)


def test_a_whole_piece_keeps_the_weight_of_its_range():
    assert parse_size("Jamón serrano COREN reserva pieza (7-8 kilos)")[1] == "kg"


@pytest.mark.parametrize(
    ("name", "measures"),
    [
        ("Café molido 16 unidades de 11,5 g", {"kg": D("0.1840"), "ud": D("16")}),
        ("Café en cápsulas 10 cápsulas 52 g", {"kg": D("0.0520"), "ud": D("10")}),
        ("Helado de vainilla 1000 ml 500 g", {"l": D("1"), "kg": D("0.5")}),
        ("Suavizante 59 lavados 1,298 litros", {"l": D("1.298"), "ud": D("59")}),
        ("Yogur natural 6 x 125 g", {"kg": D("0.75"), "ud": D("6")}),
        ("Atún claro pack 3 uds x 52 g", {"kg": D("0.156"), "ud": D("3")}),
        ("Tortillas de trigo 8 uds 370 g", {"kg": D("0.37"), "ud": D("8")}),
        ("Mayonesa 450 ml", {"l": D("0.45")}),
        ("Mayonesa 430 g (450 ml)", {"kg": D("0.43"), "l": D("0.45")}),
        ("Detergente 40 lavados", {"ud": D("40")}),
        ("Arroz redondo 1 kg", {"kg": D("1")}),
        ("Espárragos 300 Grs. 130 Gr.p.e.", {"kg": D("0.3")}),
        ("Pan de molde", {}),
        ("", {}),
    ],
)
def test_parse_measures_reads_every_measure_of_the_package(name, measures):
    assert parse_measures(name) == measures


@pytest.mark.parametrize(
    ("name", "measures"),
    [
        # A weight range or an open bound says whom the product is for.
        ("Pañales T4 (9-14 kg) 60 ud.", {"ud": D("60")}),
        ("Pienso perros de 10 a 25 kg saco 3 kg", {"kg": D("3")}),
        ("Pañales T7 (+15 kg) 28 unidades", {"ud": D("28")}),
        # A count written as a sum is a promotion whose total nobody wrote.
        ("Detergente cápsulas 16+16 u", {}),
        ("Suavizante 40 + 14 lavados 1,2 l", {"l": D("1.2")}),
    ],
)
def test_parse_measures_leaves_ranges_and_summed_counts_out(name, measures):
    assert parse_measures(name) == measures


@pytest.mark.parametrize(
    ("name", "size", "measures"),
    [
        # Sold by the piece and said so without a count: one unit.
        ("Lechuga iceberg unidad", (D("1"), "ud", 1), {"ud": D("1")}),
        ("Lechuga Viva Verde, Unidad", (D("1"), "ud", 1), {"ud": D("1")}),
        ("Fregona Am Microfibra Und.", (D("1"), "ud", 1), {"ud": D("1")}),
        ("Gelatina ud Vahiné", (D("1"), "ud", 1), {"ud": D("1")}),
        # The weight stays the size; the piece is one more measure.
        (
            "Lechuga lisa categoría 1ª (peso mínimo 200 g) unidad",
            (D("0.2"), "kg", 1),
            {"kg": D("0.2"), "ud": D("1")},
        ),
        ("Hoja de roble la ud", (D("1"), "ud", 1), {"ud": D("1")}),
        # A count already says how many.
        ("Cogollos 3 unidades", (D("3"), "ud", 1), {"ud": D("3")}),
        # An ordinal is a promotion; a weight per piece gives no count.
        ("Cerveza y te descontamos el 50% de la 2ª unidad", (None, None, 1), {}),
        ("Burguer Meat Mixta 300 Grs/Ud", (D("0.3"), "kg", 1), {"kg": D("0.3")}),
    ],
)
def test_a_product_sold_by_the_piece_is_one_unit(name, size, measures):
    assert parse_size(name) == size
    assert parse_measures(name) == measures


def test_a_whole_piece_packaging_adds_one_unit_to_the_measures():
    # Mercadona files a lettuce head as "Pieza" with its approximate weight.
    assert product_measures(D("0.4"), "kg", 1, "Lechuga Batavia", "Pieza") == {
        "kg": D("0.4"),
        "ud": D("1"),
    }
    name = "Lechuga iceberg selección pieza | 500 g"
    assert product_measures(D("0.5"), "kg", 1, name, "pieza | 500 g") == {
        "kg": D("0.5"),
        "ud": D("1"),
    }
    # Half a piece or any other packaging says nothing about a count.
    assert product_measures(D("0.75"), "kg", 1, "Merluza media pieza", "1/2 pieza") == {
        "kg": D("0.75")
    }
    assert product_measures(D("0.4"), "kg", 1, "Lechuga trocadero", "Paquete") == {"kg": D("0.4")}


@pytest.mark.parametrize(
    ("name", "grams", "pieces"),
    [
        ("Café descafeinado 3 x 16 ud 297 g", 297, 48),
        ("Tortitas de maíz 4 X 2 Und. 100 Gr.", 100, 8),
        ("Galletas 5×2 unidades 128 g", 128, 10),
        ("Cápsulas 3 x 16 uds de 10 g", 480, 48),
    ],
)
def test_secondary_piece_count_keeps_the_outer_pack(name, grams, pieces):
    measures = parse_measures(name)
    assert measures == {"kg": D(grams) / 1000, "ud": D(pieces)}
    assert comparable_size((measures["kg"], "kg", 1), measures, "ud") == (D(pieces), "ud", 1)


def test_piece_multiplier_skips_competing_counts_sums_and_decimal_tails():
    assert parse_measures("Café 48 ud (3 x 16 ud)") == {"ud": D(48)}
    assert parse_measures("Superficie 1,5 x 2 unidades") == {"ud": D(2)}
    assert "ud" not in parse_measures("Café 3 x 16 ud + 4 de regalo")
    assert product_measures(D(48), "ud", 1, "Café 3 x 16 ud") == {"ud": D(48)}


def test_product_measures_trust_the_stored_size_and_add_the_other_kinds():
    # The stored size wins for its own kind; a multipack is also that many units.
    assert product_measures(D("0.125"), "kg", 4, "Yogur natural") == {
        "kg": D("0.5"),
        "ud": D("4"),
    }
    assert product_measures(D("10"), "ud", 1, "Café 10 cápsulas 52 g") == {
        "ud": D("10"),
        "kg": D("0.052"),
    }
    assert product_measures(D("0.45"), "l", 1, "Mayonesa 430 g") == {
        "l": D("0.45"),
        "kg": D("0.43"),
    }
    # A product stored without a size has no measures, whatever its name says: the price guard
    # may have rejected that size.
    assert product_measures(None, None, 1, "Escoba") == {}
    assert product_measures(None, None, 1, "Azafrán en hebra 0,4 g") == {}


def test_comparable_size_converts_only_what_the_product_states():
    stated = (D("10"), "ud", 1)
    measures = {"ud": D("10"), "kg": D("0.052")}
    # In its own unit a product keeps its size, pack count included.
    assert comparable_size((D("0.125"), "kg", 4), {"kg": D("0.5"), "ud": D("4")}, "kg") == (
        D("0.125"),
        "kg",
        4,
    )
    # In another unit it states, the package total of that measure.
    assert comparable_size(stated, measures, "kg") == (D("0.052"), "kg", 1)
    # A unit it does not state is never estimated: the stated size stays.
    assert comparable_size(stated, measures, "l") == stated
    # No canonical, or no size: nothing to convert.
    assert comparable_size(stated, measures, None) == stated
    assert comparable_size((None, None, 1), {"kg": D("1")}, "kg") == (None, None, 1)


def test_size_text_adds_the_packaging_only_where_the_adapter_reads_it():
    assert size_text("elcorteingles", "Café", "10 cápsulas") == "Café 10 cápsulas"
    assert size_text("elcorteingles", "Café", None) == "Café"
    assert size_text("dia", "Café", "10 cápsulas") == "Café"


@pytest.mark.parametrize(
    ("name", "quantity", "unit", "pack"),
    [
        ("Pepsi pack de 12 latas de 33 cl.", "0.33", "l", 12),
        ("Pepsi zero pack 9 latas 33 cl.", "0.33", "l", 9),
        ("Kas de limón pack de 2 botellas PET de 2 l.", "2", "l", 2),
        ("Cerveza pack 24 unds de 330ml", "0.33", "l", 24),
        ("Atún claro lata de 78 g. pack de 2 uds.", "0.078", "kg", 2),
        ("Cerveza Estrella Galicia Lata 33 Cl. Pack 12 Unds", "0.33", "l", 12),
        ("Batido Cacaolat Original Pack 6 Unds X 200 Ml.", "0.2", "l", 6),
        ("Zumo Alteza Manzana Brik P-6 Unid X 200 Ml", "0.2", "l", 6),
        ("Jamón de cebo ibérico 12 sobres de 100 g", "0.1", "kg", 12),
        ("Barrita de cereales barrita de 21 gr, pack de 6 uds.", "0.021", "kg", 6),
        ("Azúcar blanco 50 sticks x 8 g", "0.008", "kg", 50),
        ("Batido sabor fresa y plátano pack 6 200 ml", "0.2", "l", 6),
        ("Cerveza japonesa estuche 4 botellas de 33 cl + vaso", "0.33", "l", 4),
    ],
)
def test_a_pack_of_units_with_their_own_size_keeps_the_size_and_the_count(
    name, quantity, unit, pack
):
    assert parse_size(name) == (D(quantity), unit, pack)


@pytest.mark.parametrize(
    ("name", "quantity", "unit"),
    [
        # The weight is of the whole pack, or nothing says whose it is.
        ("Croissant Pasquier 240 Gr. Pack 6.", "0.24", "kg"),
        ("Yogur natural 125 g. pack 4", "0.125", "kg"),
        ("Aceituna Rellena Pack 3 Bolsa 360 Grs.150Gr.p.e", "0.15", "kg"),
        ("Patata 9/9 Bolsa De 2,5 Kilos", "2.5", "kg"),
        ("Cubitos de caldo 32 pastillas x 128 g.", "0.128", "kg"),
        ("Chicles de menta paquete 4 barritas x 56 gr.", "0.056", "kg"),
        ("Chocolatina pack 108 g", "0.108", "kg"),
        # A misprint of the chain: six bottles of 3.3 l are no pack.
        ("Agua mineral botella de 3300 ml pack de 6 uds.", "3.3", "l"),
        # A lot that adds more units: the total is the sum nobody wrote.
        ("Vino tinto 3 botellas de 75 cl + vino blanco 3 botellas", "0.75", "l"),
        ("Cerveza 33 cl. pack 4 + 2 y copa", "0.33", "l"),
    ],
)
def test_a_weight_that_may_be_of_the_whole_pack_stays_a_single_size(name, quantity, unit):
    assert parse_size(name) == (D(quantity), unit, 1)


def test_unit_then_pack_reads_the_size_before_the_pack_per_unit():
    assert parse_size("Yogur natural 125 g. pack 4", unit_then_pack=True) == (D("0.125"), "kg", 4)
    assert parse_size("Tomate triturado 140 g. x 2", unit_then_pack=True) == (D("0.14"), "kg", 2)
    assert parse_size("Refresco 33 cl. pack 12", unit_then_pack=True) == (D("0.33"), "l", 12)
    # A pack counted in units after the weight stays ambiguous even then.
    single = (D("0.34"), "kg", 1)
    assert parse_size("Atún 340 gr pack 2 uds", unit_then_pack=True) == single


@pytest.mark.parametrize(
    ("name", "quantity", "unit"),
    [
        ("Cordero lechal 6/7 kilo", "1", "kg"),
        ("Langostino cocido 30/40 kilo", "1", "kg"),
        ("Almendra con cáscara calibre 14/16 kilo", "1", "kg"),
        ("Merluza volanta 1-2 kilo", "1", "kg"),
        ("Café intensidad 7 cápsulas compatibles estuche 18 cápsulas", "18", "ud"),
        ("Café en grano intensidad 6 bolsa 1 kg", "1", "kg"),
        ("Pimentón dulce lata 1/8 kg 75 g pn.", "0.075", "kg"),
    ],
)
def test_a_grade_is_not_a_size(name, quantity, unit):
    assert parse_size(name) == (D(quantity), unit, 1)


def test_a_grade_alone_leaves_no_size():
    assert parse_size("Langostino cocido 20/30") == (None, None, 1)
    # Followed by its selling unit, it is priced per kilogram like `"30/40 kilo"`.
    assert parse_size("Langostino cocido 20/30 kg") == (D("1.0000"), "kg", 1)


@pytest.mark.parametrize(
    "name",
    [
        "Pimiento rojo kg",
        "Ternera Para Asar Kg",
        "Miel Granja San Francisco Kg.",
        "Langostino cocido 40-60 piezas/kg",
        "Carabinero 6-7 pzas/kg",
    ],
)
def test_a_name_that_ends_in_kg_without_a_number_is_priced_per_kilo(name):
    assert parse_size(name) == (D("1.0000"), "kg", 1)
    assert sold_by_the_kilo(name)


@pytest.mark.parametrize(
    "name",
    [
        "FILETE 1ª DE TERNERA ASTURIANA EL KILO Xata Roxa",
        "Jamón cocido extra 96% carne naturarte el kilo Campofrío",
        "Hueso ternera de 1/2 canal asturiana el kilo",
        "Jamón extra natural premium gourmet 1954 el kilo Elpozo",
        "Queso reserva 12 el kilo García Baquero",
        "rodaballo 1-2 el kilo",
    ],
)
def test_el_kilo_is_the_selling_unit_whatever_other_number_there_is(name):
    assert parse_size(name) == (D("1.0000"), "kg", 1)
    assert sold_by_the_kilo(name)


def test_a_kg_after_a_number_or_a_slash_is_no_selling_unit():
    assert parse_size("Naranja malla 3 kg") == (D("3.0000"), "kg", 1)
    assert not sold_by_the_kilo("Naranja malla 3 kg")
    assert not sold_by_the_kilo("Sobaos 12 Unds Kilo")
    assert not sold_by_the_kilo("Queso tierno 1/2 kg")
    assert grade_numbers("Langostino cocido 40-60 piezas/kg") == {40, 60}


@pytest.mark.parametrize(
    ("name", "quantity", "unit"),
    [
        ("Mantequilla Asturiana Rulo 1/2 Kilo", "0.5", "kg"),
        ("Pimentón picante esencia bolsa 1/4 kg", "0.25", "kg"),
        ("Vinagre botella pvc 1/2 l", "0.5", "l"),
        ("Aceite de oliva botella 3/4 litro", "0.75", "l"),
        # The nominal format gives way to the weight written next to it.
        ("Champiñón laminado lata 1/2 kg 355 g", "0.355", "kg"),
    ],
)
def test_a_fraction_of_a_kilo_or_a_litre_is_that_fraction(name, quantity, unit):
    assert parse_size(name) == (D(quantity), unit, 1)


def test_grade_numbers_are_the_numbers_a_stored_size_may_have_come_from():
    assert grade_numbers("Cordero lechal 6/7 kilo") == {6, 7}
    assert grade_numbers("Café intensidad 11 cápsulas 18 cápsulas") == {11}
    assert grade_numbers("Almendra calibre 14/16 kilo") == {14, 16}
    assert grade_numbers("Queso tierno 1/2 kilo") == {2}
    assert grade_numbers("Arroz 1 kg") == set()


def test_parse_measures_ignores_the_grade_and_counts_capsules():
    assert parse_measures("Café intensidad 7 cápsulas compatibles 18 cápsulas") == {"ud": D("18")}
    assert parse_measures("Cafe Alteza Cortado 16Caps.120 Grs") == {"kg": D("0.12"), "ud": D("16")}


def test_parse_measures_reads_a_fraction_of_a_kilo_as_that_fraction():
    assert parse_measures("Mantequilla Asturiana Rulo 1/2 Kilo") == {"kg": D("0.5")}
    assert parse_measures("Vinagre botella pvc 1/2 l") == {"l": D("0.5")}
    assert parse_measures("Champiñón laminado lata 1/2 kg 355 g") == {"kg": D("0.355")}


def test_read_size_and_has_sized_pack_read_the_text_of_the_chain():
    assert read_size("elcorteingles", "Mayonesa 12 bolsitas de 10 ml", "120 ml") == (
        D("0.01"),
        "l",
        12,
    )
    assert read_size("dia", "Arroz redondo", "1 kg") == (None, None, 1)
    assert has_sized_pack("alcampo", "Pepsi pack de 12 latas de 33 cl.", None)
    assert not has_sized_pack("alimerka", "Yogur natural 125 g. pack 4", None)
    assert not has_sized_pack("lupa", "Arroz redondo 1 kg", None)


def test_read_size_takes_the_packaging_size_per_unit_of_a_named_pack():
    eci = "elcorteingles"
    sprite = "Refresco de lima limón con gas pack 9 SPRITE"
    assert read_size(eci, sprite, "latas | 33 cl") == (D("0.33"), "l", 9)
    assert has_sized_pack(eci, sprite, "latas | 33 cl")
    actimel = "L. Casei con multifrutas sin gluten pack 6 DANONE ACTIMEL"
    assert read_size(eci, actimel, "unidades | 100 g") == (D("0.1"), "kg", 6)
    beer = "Cerveza rubia pack 6 latas MAHOU"
    assert read_size(eci, beer, "latas | 33 cl") == (D("0.33"), "l", 6)
    tuna = "Atún claro en aceite pack 3 EL CORTE INGLES"
    assert read_size(eci, tuna, "lata | 60 g neto escurrido") == (D("0.06"), "kg", 3)
    # Other chains, and a product without a pack in its name, keep the reading they had.
    assert read_size("dia", sprite, "latas | 33 cl") == (D("1"), "ud", 9)
    assert read_size(eci, "Tomate frito EL CORTE INGLES", "envase | 400 g") == (D("0.4"), "kg", 1)


def test_read_size_keeps_the_packaging_size_whole_when_it_is_the_box_or_the_name_says_more():
    eci = "elcorteingles"
    # The outer box: its size is the one of the whole pack.
    assert read_size(eci, "Barritas de chocolate pack 3 KINDER BUENO", "estuche | 117 g")[2] == 1
    assert read_size(eci, "Palitos de pan pack 4 tarrinas LA", "caja | 140 g")[2] == 1
    # More than a count of units after the pack.
    assert read_size(eci, "Barritas pack 2 de 2 barritas KINDER", "envase | 129 g")[2] == 1
    assert read_size(eci, "Foie de Canard pack 2 medallones ZUBIA", "envase | 40 g")[2] == 1
    assert read_size(eci, "Huevos pack 3 unidades x2 KINDER", "envase | 120 g")[2] == 1
    assert read_size(eci, "Tortitas de arroz pack 4x2 unidades", "envase | 130,4 g")[2] == 1
    # The name gives a size of its own, or adds a lot to the pack.
    assert read_size(eci, "Guinas pack 2 raciones de 100 g", "bandeja | 200 g")[2] != 2
    assert read_size(eci, "Paté de pato pack 2 +33% gratis MARTIKO", "envases | 100 g")[2] == 1
    assert not has_sized_pack(eci, "Foie de Canard pack 2 medallones ZUBIA", "envase | 40 g")


@pytest.mark.parametrize(
    ("name", "size", "expected"),
    [
        # Free units of a counted item add up.
        ("Pastillas LAVAPLUS 30 uds + 30 uds gratis", (D(30), "ud", 1), (D(60), "ud", 1)),
        ("Pastillas lavavajillas Marca 15+3 pastillas", (D(3), "ud", 1), (D(18), "ud", 1)),
        ("Papel higiénico Marca 4+2 rollos", (D(2), "ud", 1), (D(6), "ud", 1)),
        ("Estropajo Marca pack 2 + 1 und gratis", (D(1), "ud", 2), (D(3), "ud", 1)),
        ("Pila alcalina Marca LR6 4+2 gratis", (None, None, 1), (D(6), "ud", 1)),
        # Extra content adds up, also as a percentage and over a pack.
        ("Loción corporal Marca 330+70 ml gratis", (D("0.07"), "l", 1), (D("0.4"), "l", 1)),
        ("Salsa mayonesa Marca frasco de 200 + 10 ml.", (D("0.01"), "l", 1), (D("0.21"), "l", 1)),
        ("Mayonesa Marca frasco 440 +10 ml.", (D("0.01"), "l", 1), (D("0.45"), "l", 1)),
        ("Galletas Marca 150 g + 20 g gratis", (D("0.15"), "kg", 1), (D("0.17"), "kg", 1)),
        ("Patata lavada 5 kg + 1 kg", (D(1), "kg", 1), (D(6), "kg", 1)),
        ("Galletas Marca 600 g + 33% gratis", (D("0.6"), "kg", 1), (D("0.798"), "kg", 1)),
        ("Colonia Marca 650+20% ml", (None, None, 1), (D("0.78"), "l", 1)),
        ("Bombones Marca 2 x 192 gr + 145 g.", (D("0.192"), "kg", 2), (D("0.529"), "kg", 1)),
        ("Comida gatos Marca 4 x 85 g + 2 gratis", (D("0.085"), "kg", 4), (D("0.085"), "kg", 6)),
        # More cans or whole items of the size printed.
        ("Cerveza Marca pack 18 + 6 latas gratis", (D("0.33"), "l", 1), (D("0.33"), "l", 24)),
        ("Bombones Marca 100 grs. lote 2 + 1 und.", (D("0.1"), "kg", 1), (D("0.1"), "kg", 3)),
        ("Helado Marca 90 ml 3+1 gratis, 322 gr", (D("0.09"), "l", 1), (D("0.09"), "l", 4)),
    ],
)
def test_a_pack_with_free_units_or_extra_content_is_sized_whole(
    name: str, size: tuple[D | None, str | None, int], expected: tuple[D, str, int]
) -> None:
    quantity, unit, pack = promo_pack_size(name, size) or (None, None, 0)
    assert (quantity, unit, pack) == expected or (
        quantity is not None
        and quantity.normalize() == expected[0].normalize()
        and (unit, pack) == expected[1:]
    )


@pytest.mark.parametrize(
    ("name", "size"),
    [
        # An ice cream box prints its whole weight; cubes are inside the box.
        ("Helado Marca nata 3 unidades + 1 gratis 384 g", (D("0.384"), "kg", 1)),
        ("Caldo Marca 12+4 pastillas 160 g", (D("0.16"), "kg", 1)),
        # Two different things, a grade, an age, a dose, a «gratis» abbreviated.
        ("Bandas depilatorias Marca 16 u + 2 toallitas", (D(16), "ud", 1)),
        ("Pañales Marca talla 5+ 40 pañales", (D(40), "ud", 1)),
        ("Crema antiarrugas Marca 45+ 50 ml", (D("0.05"), "l", 1)),
        ("1,25 g + 0,56 g collar antiparasitario Marca", (None, None, 1)),
        ("Estropajo Marca pack 1+1 gr.", (None, None, 1)),
        ("Bombones Marca 3+1 268g", (D("0.268"), "kg", 1)),
    ],
)
def test_a_name_without_a_gift_pack_keeps_its_size(
    name: str, size: tuple[D | None, str | None, int]
) -> None:
    assert promo_pack_size(name, size) is None


def test_pack_of_boxes_keeps_per_unit_size_and_pack_count() -> None:
    assert parse_size("Cereales surtidos Marca pack 8 cajas de 25 g.") == (D("0.0250"), "kg", 8)


@pytest.mark.parametrize(
    ("name", "size"),
    [
        ("Leche Marca Desnatada Litro", (D(1), "l", 1)),
        ("Leche Marca Entera Bot.litro", (D(1), "l", 1)),
        ("Aceite Marca Oliva Virgen Lt.", (D(1), "l", 1)),
        ("Agua Marca Mineral 1,5 Lt.", (D("1.5"), "l", 1)),
        ("Bebida Marca Almendras 1.Lt", (D(1), "l", 1)),
        ("Cerveza Marca Lata 33.Cl.", (D("0.33"), "l", 1)),
        ("Bebida Marca botella de 70 centilitros", (D("0.7"), "l", 1)),
        ("Patata Marca Bolsa 1,5 Kgs", (D("1.5"), "kg", 1)),
        ("Azafrán en hebra 400 mg.", (D("0.0004"), "kg", 1)),
        ("Huevos Marca talla M docena", (D(12), "ud", 1)),
        # The weight range of the egg is not how many dozens.
        ("Huevo Marca Clase L 63/73 Docena", (D(12), "ud", 1)),
        ("Huevo Marca Clase Xl +73 Docena", (D(12), "ud", 1)),
        ("Huevo Marca Gallinas Criadas En Suelo Cl.l/Xl Docen", (D(12), "ud", 1)),
        ("Huevos M/L 1/2 DOCEN.", (D(6), "ud", 1)),
        ("Huevo Marca talla M 10 uds Docen", (D(10), "ud", 1)),
        ("Marca Docen", (None, None, 1)),
        # Spellings of the shops put right before the rules read them.
        ("Refresco de naranja botella 1 ,25 l.", (D("1.25"), "l", 1)),
        ("Tortitas de maíz sabor miel 123, 5g.", (D("0.1235"), "kg", 1)),
        ("Bizcocho Marca 1.700 Grs", (D("1.7"), "kg", 1)),
        ("Limpiador baño 1,300 ml", (D("1.3"), "l", 1)),
        ("Cola zero lima botella 1,75 cl.", (D("1.75"), "l", 1)),
        ("Cola zero pack 2 botellas 1,75 cl.", (D("1.75"), "l", 2)),
        ("Miniatura de licor 5 cl", (D("0.05"), "l", 1)),
        ("Gel de baño en crema + 50 ml gratis", (None, None, 1)),
        ("Espárragos blancos 8/12 uds. lata de 150 g.", (D("0.15"), "kg", 1)),
        ("Detergente Marca Liquido Azul 40 + 14 Ds", (D(54), "ud", 1)),
        ("Lavavajillas Maquina Gel Limon 50 Lv.", (D(50), "ud", 1)),
        ("Cafe Marca Espresso 20 Caps X 5 Grs C.nespres", (D("0.005"), "kg", 20)),
        ("Cola Zero Lata 20 Cl Pack-6 Unds. Carton", (D("0.2"), "l", 6)),
        ("Batido Tropical Sin Azucar 20 Cl.pack 6 Unds", (D("0.2"), "l", 6)),
        ("Cerveza Marca Clasica 25 Cl. Pack 12 Unds", (D("0.25"), "l", 12)),
        ("Cervezas sabor limón pack 12 usds. x 33 cl.", (D("0.33"), "l", 12)),
        ("Caja de 6 botellas de vino tinto de autor 75 cl.", (D("0.75"), "l", 6)),
        ("Chicles sin azúcar con sabor tropical, 30 uds x 67 g.", (D("0.067"), "kg", 1)),
        ("Pasta lasaña placas precocidas 18 uds x 200 g.", (D("0.2"), "kg", 1)),
        ("Barritas de cereales 6 uds. x 21 g.", (D("0.021"), "kg", 6)),
        ("Napolitanas de cacao 6 uds x 240 g.", (D("0.24"), "kg", 1)),
        # And what must not be taken for them.
        ("Mejillon Natural 13/18 Rr-125, 69 Gr. P.e.", (D("0.069"), "kg", 1)),
        ("Ginebra Marca 12, 70 Cl.", (D("0.7"), "l", 1)),
        ("Choco Coco P-5,285 Grs.", (D("0.285"), "kg", 1)),
        ("Barrita Cereales Chocolate Pack-6 138 Grs.", (D("0.138"), "kg", 1)),
        ("Repollo liso entero (peso min 1.100 g) kilo", (D(1), "kg", 1)),
        ("Piña entera calibre 5/6/7 (peso mínimo 1,4 kg) kilo", (D(1), "kg", 1)),
        ("Huevos Marca xl la decena", (D(10), "ud", 1)),
        ("Huevo Marca Ecologico M/L 1/2 Docena", (D(6), "ud", 1)),
        ("Detergente Marca polvo 40 cacitos", (D(40), "ud", 1)),
        ("Chicle Marca menta 4x10 grageas", (D(40), "ud", 1)),
        ("Cafe Marca Espresso 10 Caps.x 5,2 Gr.", (D("0.0052"), "kg", 10)),
        # The litres of a bin bag are the size of the bin.
        ("Bolsas basura 30 l Marca Eco 12 unidades", (D(12), "ud", 1)),
        ("Bolsa de basura grande 50 l MARCA", (None, None, 1)),
        # A shade or a protection factor before L'OREAL is not a number of litres.
        ("Tinte castaño nº 515 L'OREAL", (None, None, 1)),
        ("Crema de día SPF-20 L'OREAL 50 ml", (D("0.05"), "l", 1)),
    ],
)
def test_parse_size_reads_the_rarer_spellings(name, size) -> None:
    assert parse_size(name) == size


def test_a_product_weighed_at_the_counter_is_one_kilogram() -> None:
    name = "Calabacín (peso aproximado de la unidad 250 g)"

    assert read_size("elcorteingles", name, LOOSE_PACKAGING) == (D(1), "kg", 1)
    assert product_measures(D(1), "kg", 1, name, LOOSE_PACKAGING) == {"kg": D(1)}
    assert sold_by_the_kilo(name, LOOSE_PACKAGING)
    assert not sold_by_the_kilo(name)


@pytest.mark.parametrize(
    ("size", "price", "unit_price", "unit", "checked"),
    [
        ((D("0.4"), "kg", 1), "23.95", "59.88", "kg", (D("0.4"), "kg", 1)),
        ((D(740), "kg", 1), "10.75", "14.53", "kg", (D("0.74"), "kg", 1)),
        ((None, None, 1), "3.00", "12.00", "kg", (D("0.25"), "kg", 1)),
        ((D(4), "ud", 1), "2.00", "4.00", "kg", (D("0.5"), "kg", 1)),
        ((D("0.5"), "l", 1), "2.00", "4.00", "kg", (D("0.5"), "l", 1)),
        ((D(4), "ud", 1), "2.00", None, "kg", (D(4), "ud", 1)),
    ],
)
def test_the_printed_unit_price_checks_the_size(size, price, unit_price, unit, checked) -> None:
    stated = None if unit_price is None else D(unit_price)
    assert checked_by_unit_price(size, D(price), stated, unit) == checked


@pytest.mark.parametrize(
    "label",
    [
        "Mejillones 13 a 18 piezas 69 g",
        "Espárragos blancos 8-12 uds. 69 g",
        "Manzanas (3–4 piezas) bandeja 69 g",
        "Alcachofas 12/14 piezas 69 g",
    ],
)
def test_a_range_is_not_a_piece_count(label):
    assert parse_measures(label) == {"kg": D("0.069")}
    assert parse_size(label) == (D("0.069"), "kg", 1)


def test_a_range_does_not_hide_an_independent_pack_or_model_number():
    assert parse_size("Pilas alto voltaje 23A 2 unidades") == (D(2), "ud", 1)
    name = "Mejillones 13-18 piezas pack 3 MARCA"
    size = read_size("elcorteingles", name, "lata | 43 g neto escurrido")
    assert size == (D("0.043"), "kg", 3)
    assert product_measures(*size, name) == {"kg": D("0.129"), "ud": D(3)}


def test_weight_before_a_pack_of_pairs_is_the_weight_of_the_box():
    name = "Tortita Maiz 60 Grs Pack 4 X 2 Unds"
    size = parse_size(name)
    assert size == (D("0.060"), "kg", 1)
    assert product_measures(*size, name) == {"kg": D("0.060"), "ud": D(8)}


def test_sachet_counts_per_flavour_must_agree_with_the_total_and_size():
    name = "Comida con pollo 2 sobres 85 g con pavo 2 con ternera 2 sobres 85 g"
    assert product_measures(D("0.085"), "kg", 6, name, "sobres | 85 g") == {
        "kg": D("0.510"),
        "ud": D(6),
    }
    for packs, label in ((4, "sobres | 85 g"), (6, "sobres | 100 g"), (6, "envase | 85 g")):
        assert product_measures(D("0.085"), "kg", packs, name, label)["ud"] == 2


def test_an_assumed_package_is_told_apart_from_a_stated_unit() -> None:
    one = (D(1), "ud", 1)
    assert states_no_size(one, "lupa", "Fregona Marca", None)
    assert not states_no_size(one, "lupa", "Lechuga Marca unidad", None)


@pytest.mark.parametrize(
    "name",
    [
        "Sardina Mediana Fresca, Kg.",
        "Filete De Merluza,Kg.",
        "Pescadilla De Costa 700-900,Kg.",
        "Merluza De Costa Del Cantabrico De 1 A 2 Kg/Pza.,Kg.",
        "Langostino cocido, 40 a 50 piezas el kilo",
        "Queso Semicurado Mahon Dop, Kg",
    ],
)
def test_a_name_that_ends_in_its_selling_unit_is_one_kilo(name: str) -> None:
    assert parse_size(name) == (D("1.0000"), "kg", 1)


@pytest.mark.parametrize(
    ("label", "price", "unit_price", "unit", "checked"),
    [
        ("Cerveza rubia pack 6 1906 | botellas | 33 cl", "7.92", "4.00", "l", ("0.33", "l", 6)),
        ("Surtido de tés | sobres | 20 g", "2.00", "20.00", "kg", ("0.02", "kg", 5)),
        (
            "Snacks para gatos 20 x 14 g | envase | 280 g",
            "14.99",
            "46.55",
            "kg",
            ("0.014", "kg", 20),
        ),
        (
            "Magdalenas 8 unidades envasadas en pack de 2 | envase | 336 g",
            "1.99",
            "2.96",
            "kg",
            ("0.336", "kg", 1),
        ),
        (
            "Dental Care stick 25 g | caja | 28 unidades",
            "10.99",
            "15.16",
            "kg",
            ("0.025", "kg", 28),
        ),
        ("Whisky de malta | botella | 70 cl", "27.45", "3.92", "l", ("0.7", "l", 1)),
        ("Vino tinto crianza | botella | 75 cl", "19.95", "4.43", "l", ("0.75", "l", 1)),
        ("Cerveza rubia pack 12 | latas | 33 cl", "10.75", "32.58", "l", ("0.33", "l", 12)),
        ("Barrita pack 4 unidades | envase | 146 g", "3.79", "25.96", "kg", ("0.146", "kg", 1)),
        (
            "Salsa fresca alioli pack 3 x 55 ml CHOVI | envase | 165 ml",
            "2.10",
            "38.18",
            "l",
            ("0.055", "l", 3),
        ),
        ("Atún claro | lata | 52 g neto escurrido", "2.00", "25.00", "kg", ("0.08", "kg", 1)),
        ("Azúcar (168 terrones de 5,9 g) | caja | 1 kg", "3.00", "3.00", "kg", ("1", "kg", 1)),
        ("Tónica sabor limón | botella | 1 l", "1.95", "19.50", "l", ("1", "l", 1)),
        ("Griego natural | envase | 950 kg", "7.35", "0.01", "kg", ("0.95", "kg", 1)),
        ("Lavavajillas a mano | pistola | 300 ml", "2.99", "0.10", "l", ("0.3", "l", 1)),
    ],
)
def test_the_printed_unit_price_does_not_outweigh_a_sane_label(
    label, price, unit_price, unit, checked
) -> None:
    size = read_size("elcorteingles", *label.split(" | ", 1))
    quantity, read_unit, packs = checked_by_unit_price(size, D(price), D(unit_price), unit, label)
    assert (quantity, read_unit, packs) == (D(checked[0]), checked[1], checked[2])


def test_a_can_in_centilitres_and_a_wine_in_millilitres_are_slips() -> None:
    assert parse_size("Celsius Energy Drink mango lata 355 cl") == (D("0.355"), "l", 1)
    assert parse_size("Vino blanco joven botella | 75 ml") == (D("0.75"), "l", 1)
    assert parse_size("Cerveza de trigo botella | 500 cl") == (D("0.5"), "l", 1)
    assert parse_size("Refresco de cola botella | 200 cl") == (D(2), "l", 1)
    assert parse_size("Azafrán molido estuche 4x40 g") == (D("0.0004"), "kg", 4)


@pytest.mark.parametrize(
    ("name", "packaging"),
    [
        ("Correa extensible para perros talla S hasta 15 kg", None),
        ("1,304 g collar medicamentoso para perros grandes", "Envase | 1 Unidad"),
        ("4,50 g + 2,03 g collar medicamentoso para perros > 8 kg", "Caja | 1 Unidad"),
        ("1 g collar para perros de razas grandes", None),
        ("Stick para perros Super Flexi Play & Run 27,50 cl GLORIA", None),
        ("Tolva para pienso para perros y gatos con capacidad de 1,6 l", None),
        ("Comedero para gatos doble multicolor 350 ml", None),
        ("Comedero y bebedero para pájaros con capacidad 130 ml", None),
        ("Plato de cerámica para roedores medidas 8x8x3,5 cm 180 ml", None),
        ("Plato comedero para gatos 310 ml", "Caja | 1 Unidad"),
        ("Plato para gatos Safari Fish 200 ml", "1 Unidad"),
        ("Bebedero para roedores antigoteo capacidad 100 ml", None),
    ],
)
def test_a_single_pet_accessory_is_purchased_by_the_piece(name: str, packaging: str | None) -> None:
    size = read_size("elcorteingles", name, packaging)
    assert size == (D(1), "ud", 1)
    assert product_measures(*size, size_text("elcorteingles", name, packaging)) == {"ud": 1}


def test_pet_accessories_do_not_hide_multipacks_or_the_contents_of_other_products() -> None:
    for name, pack in (
        ("Comedero para gatos pack 2 de 350 ml", None),
        ("Plato para gatos 2 x 200 ml", None),
        ("Bebedero para roedores 100 ml", "Caja | 2 Unidades"),
        ("Stick para perros de pollo", "Bolsa | 50 G"),
        ("Limpiador de comedero para gatos 100 ml", None),
        ("Plato para gatos con atún", "Envase | 85 G"),
        ("Barreño gris granito 12 litros", None),
    ):
        assert size_text("elcorteingles", name, pack) == f"{name} {pack or ''}".strip()


def test_sorbet_cups_share_a_count_without_converting_weight_to_volume() -> None:
    assert parse_measures("Sorbete de mojito 4 copitas NORDWIK Estuche | 380 Ml") == {
        "ud": D(4),
        "l": D("0.38"),
    }
    assert parse_measures("Copitas de sorbete de mojito 4 x 70 g") == {
        "ud": D(4),
        "kg": D("0.28"),
    }


def test_nutrient_claims_do_not_make_a_second_measure_for_a_bottle() -> None:
    name = "Bebida de vainilla 17 g de proteínas 26 vitaminas"
    packaging = "Botella | 250 ml"
    text = size_text("elcorteingles", name, packaging)
    assert parse_measures(text) == {"l": D("0.25")}
    assert read_size("elcorteingles", "Crema 35 g de proteínas", "Tarrina | 500 g")[1] == "kg"


def test_an_implausible_unit_price_never_scales_a_plausible_quantity() -> None:
    size = D("1.5"), "kg", 1
    assert checked_by_unit_price(size, D("18.19"), D("0.01"), "kg") == size


def test_stock_bottles_mislabelled_in_centilitres() -> None:
    for size in ("950 Cl", "950 ml", "95 cl"):
        assert read_size("elcorteingles", "Caldo de ave", f"Botella | {size}") == (
            D("0.95"),
            "l",
            1,
        )
    assert parse_size("Agua mineral botella | 950 cl") == (D("9.5"), "l", 1)
    assert parse_size("Caldo de ave botella | 1 l") == (D("1"), "l", 1)


@pytest.mark.parametrize(
    "name",
    [
        "Queso d.o.p. manchego gran reserva el kilo Casa Del Campo",
        "Lomo Adobado Extra, Kilo (Elaboracion Propia)",
    ],
)
def test_the_kilo_is_the_unit_of_the_price_before_the_brand(name: str) -> None:
    assert sold_by_the_kilo(name)
    assert not sold_by_the_kilo("Queso azul en hojas 1 kilo La Fueya")


def test_the_class_of_an_egg_is_not_the_weight_of_the_carton() -> None:
    name = "Huevos DOÑA YEMA L (63-73 g) 12 unidades retráctil"
    assert parse_size(name) == (D("12.0000"), "ud", 1)
    assert parse_measures(name) == {"ud": D("12.0000")}


@pytest.mark.parametrize(
    ("name", "quantity"),
    [
        ("Kiwi Hayward (52-95 g)  cesta 1 kg", "1"),
        ("Kiwi ecológico ZESPRI (80-147g) bandeja 500 g", "0.5"),
        ("Aguacate Hass color 2/3 calibre 10/18 (200-460 g) kilo", "1"),
        ("Lubina kg (300-600 g)", "1"),
        ("Lubina acuicultura pieza (300-400 g)", "0.4"),
    ],
)
def test_what_a_piece_weighs_is_not_the_pack_when_the_name_says_it(name: str, quantity) -> None:
    assert parse_size(name) == (D(quantity), "kg", 1)
