"""A number written in the line counts pieces on a shelf sold in packs (pure rules)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from smart_basket.optimizer import BaseUnit, Product, Unit
from smart_basket.preprocessor.retail import retail_format
from smart_basket.preprocessor.text import words
from smart_basket.recommender.catalog import (
    Item,
    _by_the_piece,
    _matching_packs,
    _piece_weight,
    _usual_weights,
    _written_count,
)


def shelf(*packs: tuple[int, str]) -> list[tuple[dict, Product]]:
    """Products as (pieces of the pack, kilos of one piece)."""
    return [
        (
            {"product_id": pid, "name": f"p{pid}"},
            Product(
                product_id=pid,
                canonical_id=1,
                price=Decimal("1.00"),
                base_quantity=Decimal(kilos),
                base_unit=BaseUnit.KG,
                pack_count=pieces,
            ),
        )
        for pid, (pieces, kilos) in enumerate(packs, start=1)
    ]


def counted(text: str, quantity: int, rows, unit: Unit = Unit.UD) -> list[tuple[int, Decimal]]:
    item = Item(text=text, category_key="x", quantity=Decimal(quantity), unit=unit)
    return [(p.product_id, p.net_quantity) for _, p in _by_the_piece(item, rows)]


YOGHURTS = shelf((4, "0.125"), (8, "0.125"), (8, "0.125"), (1, "0.500"))
TINS = shelf((1, "0.950"), (1, "0.195"), (1, "0.080"), (3, "0.080"), (6, "0.052"))


@pytest.mark.parametrize("line", ["8 yogures naturales", "4 yogures"])
def test_a_written_number_counts_the_pieces_of_a_pack(line: str) -> None:
    assert counted(line, 8, YOGHURTS) == [(1, 4), (2, 8), (3, 8)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2 cajas de 12 huevos", 12),
        ("dos cajas de una docena de huevos", 12),
        ("2 cajas de media docena de huevos", 6),
        ("2 cajas de huevos de 12 unidades", 12),
        ("2 packs de 6 latas de cerveza", 6),
        ("pack de 4 pilas", 4),
        ("2 paquetes de 100 servilletas", 100),
        ("2 paquetes de pañales talla 4", None),
        ("2 paquetes de 4 capas", None),
        ("2 paquetes de 500 g de café", None),
        ("2 cajas de 1,5 litros de leche", None),
        ("2 packs de 6 x 250 ml", None),
    ],
)
def test_stated_count_of_each_retail_pack(text, expected):
    pack = retail_format(words(text))
    assert (pack.pieces if pack else None) == expected


def test_the_stepper_does_not_change_what_the_line_counts() -> None:
    assert counted("8 yogures", 9, YOGHURTS) == counted("8 yogures", 8, YOGHURTS)


@pytest.mark.parametrize("line", ["Yogur natural", "yogur", "2 yogures", "1 yogur"])
def test_a_line_without_a_number_of_pieces_counts_packs(line: str) -> None:
    assert counted(line, 8, YOGHURTS) == []


def test_a_shelf_of_single_packs_keeps_counting_packs() -> None:
    assert counted("6 leches", 6, shelf((1, "1"), (1, "1"), (1, "1.5"), (6, "1"))) == []


def test_a_word_for_the_piece_counts_it_on_any_shelf() -> None:
    assert counted("4 atunes", 4, TINS) == []
    # The one-kilo tin is not a pack of tins, and one sold alone is one.
    assert counted("4 latas de atún", 4, TINS) == [(3, 1), (4, 3), (5, 6)]


def test_a_much_smaller_piece_is_another_thing() -> None:
    rows = shelf((4, "0.125"), (4, "0.125"), (6, "0.050"))
    assert counted("4 yogures", 4, rows) == [(1, 4), (2, 4)]


def test_checked_tins_match_the_number_of_sweets_and_the_total_weight():
    _, mints = shelf((2, "0.035"))[0]
    row = {
        "chain_code": "elcorteingles",
        "chain_sku": "B001020630701934",
        "name": "Caramelo duros sin gluten y sin azúcar sabor fresa pack 2 SMINT",
        "packaging": "Unidades | 35 G",
        "stated_pieces": Decimal(100),
    }
    one_hundred = Decimal(100)
    total = Decimal("0.070")
    assert _matching_packs([(row, mints)], one_hundred, BaseUnit.KG, total) == [(row, mints)]
    assert not _matching_packs([(row, mints)], Decimal(2), BaseUnit.KG, total)
    assert not _matching_packs([(row, mints)], one_hundred, BaseUnit.KG, Decimal("0.035"))
    [(_, counted_mints)] = _matching_packs([(row, mints)], one_hundred, BaseUnit.UD, one_hundred)
    assert counted_mints.net_quantity == one_hundred
    for changed in (
        {"chain_sku": "other"},
        {"chain_code": "alcampo"},
        {"name": "Otro sabor"},
        {"packaging": None},
        {"stated_pieces": Decimal(98)},
    ):
        updated = row | changed
        assert not _matching_packs([(updated, mints)], updated["stated_pieces"], BaseUnit.KG, total)


def test_a_line_by_weight_is_never_counted() -> None:
    assert counted("8 kg yogures", 8, YOGHURTS, Unit.KG) == []


def weighed(*packs: tuple[str, int | None]) -> list[tuple[dict, Product]]:
    """Products as (kilos of the pack, the pieces it says it brings)."""
    return [
        (row | {"stated_pieces": Decimal(pieces) if pieces else None}, product)
        for (row, product), (_, pieces) in zip(
            shelf(*((1, kilos) for kilos, _ in packs)), packs, strict=True
        )
    ]


def fresh(*packs: tuple[str, int | None]) -> list[tuple[dict, Product]]:
    """The same in the fresh departments."""
    return [(row | {"fresh": True}, product) for row, product in weighed(*packs)]


def piece(text: str, rows, unit: Unit = Unit.UD, measure: str = "kg") -> Decimal | None:
    item = Item(text=text, category_key="x", quantity=Decimal(10), unit=unit)
    return _piece_weight(item, measure, rows)


SAUSAGES = weighed(("0.200", 5), ("0.200", 5), ("0.140", 6), ("0.160", None), ("0.275", None))


@pytest.mark.parametrize(
    "line", ["10 salchichas", "diez salchichas frankfurt", "10 unidades de salchichas"]
)
def test_a_shelf_that_only_prints_grams_says_what_a_piece_weighs(line: str) -> None:
    assert piece(line, SAUSAGES) == Decimal("0.0400")


@pytest.mark.parametrize(
    "line", ["salchichas", "2 salchichas", "10 paquetes de salchichas", "10 latas de salchichas"]
)
def test_a_line_that_counts_packs_weighs_no_piece(line: str) -> None:
    assert piece(line, SAUSAGES) is None


def test_a_line_by_weight_weighs_no_piece() -> None:
    assert piece("500 g salchichas", SAUSAGES, Unit.G) is None


def test_a_few_odd_products_do_not_speak_for_the_shelf() -> None:
    pizzas = weighed(("0.090", 3), ("0.090", 3), ("0.060", 2), *[("0.400", None)] * 70)
    assert piece("10 pizzas", pizzas) is None
    assert piece("10 bratwurst", SAUSAGES[1:]) is None


def test_several_packs_together_are_not_pieces() -> None:
    fours = [(row, replace(product, pack_count=4)) for row, product in weighed(*[("0.160", 4)] * 5)]
    assert piece("10 bratwurst", fours) is None


@pytest.mark.parametrize(
    ("line", "count"),
    [
        ("una docena de croissants", (12, "croissants")),
        ("2 docenas magdalenas", (24, "magdalenas")),
        ("media docena de manzanas", (6, "manzanas")),
        ("docena de huevos", (12, "huevos")),
        ("seis donuts", (6, "donuts")),
        ("cerveza en lata, 12", (12, "cerveza")),
        ("docena", None),
        ("pan de molde", None),
    ],
)
def test_the_number_may_be_a_word_or_a_dozen(line: str, count) -> None:
    assert _written_count(line) == count


@pytest.mark.parametrize(
    ("line", "leaf", "kilos"),
    [
        ("4 manzanas", "manzana", "0.18"),
        ("1 cebolla", "cebolla", "0.16"),
        ("una cebolla", "cebolla", "0.16"),
        ("4 filetes de ternera", "vacuno", "0.12"),
        ("2 pechugas de pollo", "pollo", "0.25"),
        ("media docena de manzanas", "manzana", "0.18"),
        ("manzanas 4", "manzana", "0.18"),
        ("manzanas x4", "manzana", "0.18"),
        ("manzanas golden 4 unidades", "manzana", "0.18"),
        ("filetes de ternera 4", "vacuno", "0.12"),
        ("manzanas", "manzana", None),
        ("manzanas 2 bolsas", "manzana", None),
        ("2 mallas de naranjas", "naranja", None),
        ("2 pollos", "pollo", None),
        ("12 langostinos", "gamba_langostino", "0.025"),
        ("3 yogures de fresa", "yogur", None),
    ],
)
def test_fresh_food_is_counted_at_its_usual_weight(line: str, leaf: str, kilos) -> None:
    item = Item(text=line, category_key=leaf, quantity=Decimal(1), unit=Unit.UD)
    found = _piece_weight(item, "kg", fresh(*[("1", None)] * 5))
    assert found == (Decimal(kilos) if kilos else None)


@pytest.mark.parametrize(
    ("line", "leaf"),
    [
        ("8 filetes de anchoa", "anchoas_2"),
        ("2 melocotones en almíbar", "melocoton_almibar"),
        ("3 fresas de gominola", "golosinas"),
    ],
)
def test_the_usual_weights_are_of_fresh_food_only(line: str, leaf: str) -> None:
    # A tin of anchovies weighs 50 g: at 120 g a fillet the line would ask for almost a kilo.
    item = Item(text=line, category_key=leaf, quantity=Decimal(8), unit=Unit.UD)
    assert _piece_weight(item, "kg", weighed(*[("0.050", None)] * 5)) is None


SNAPSHOT = Path(__file__).parents[3] / "catalog" / "catalog-snapshot.json"


@pytest.mark.skipif(not SNAPSHOT.exists(), reason="only the package was copied")
def test_the_usual_weights_name_leaves_of_the_catalog() -> None:
    snapshot = SNAPSHOT.read_text(encoding="utf-8")
    assert [leaf for leaf in _usual_weights()[1] if f'"{leaf}"' not in snapshot] == []
