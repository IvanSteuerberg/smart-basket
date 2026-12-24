"""The words of a line choose among the products of its shelf (pure rules)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from smart_basket.optimizer import BaseUnit, Product, Unit
from smart_basket.recommender.catalog import (
    Item,
    _called_as_the_line,
    _default_quantity,
    _in_the_container,
    _numbers_said,
    _with_guessed_counts,
    _with_line_words,
    _with_numbers,
    _without_meat,
    _without_offcuts,
    _without_the_tiny,
)


class _Brands:
    """La Vaca que ríe is the only brand there is."""

    def terms(self, brand: str) -> set[str]:
        return {brand}

    def brand_for(self, name: str) -> str | None:
        return "La Vaca que ríe" if "Vaca que ríe" in name else None


BRANDS = _Brands()


def item(text: str, quantity: int = 1) -> Item:
    return Item(text=text, category_key="x", quantity=Decimal(quantity), unit=Unit.UD)


def rows(*names: str, zone: int = 1, **fields) -> list[dict]:
    return [
        {"product_id": i, "zone_id": zone, "name": name, **fields}
        for i, name in enumerate(names, start=1)
    ]


def named(found) -> list[str]:
    return [row["name"] for row in found]


def test_products_called_what_the_line_says_come_before_their_neighbours() -> None:
    shelf = rows("Plátano de Canarias kg", "Banana kg", "Plátano macho")
    assert named(_called_as_the_line(shelf, item("plátanos"), BRANDS)) == [
        "Plátano de Canarias kg",
        "Plátano macho",
    ]


def test_a_shop_where_nothing_is_called_so_keeps_its_shelf() -> None:
    shelf = [*rows("Plátano kg"), *rows("Banana kg", zone=2)]
    assert named(_called_as_the_line(shelf, item("plátanos"), BRANDS)) == [
        "Plátano kg",
        "Banana kg",
    ]


def test_offcuts_are_only_bought_by_their_name() -> None:
    shelf = rows("Hígado de ternera", "Filetes de ternera")
    assert named(_without_offcuts(shelf, item("ternera"))) == ["Filetes de ternera"]
    assert len(_without_offcuts(shelf, item("hígado de ternera"))) == 2


def test_a_vegan_line_buys_nothing_that_is_not() -> None:
    shelf = rows("Hamburguesa de vacuno", "Hamburguesa vegana de soja")
    assert named(_without_meat(shelf, item("hamburguesa vegana"))) == ["Hamburguesa vegana de soja"]
    assert _without_meat(rows("Hamburguesa de vacuno"), item("hamburguesa vegana")) == []


@pytest.mark.parametrize(
    ("line", "wanted"),
    [
        ("pañales talla 5", "Pañales T5 44 ud"),
        ("sartén 24 cm", "Sartén 24 cm"),
        ("chocolate negro 85 %", "Chocolate negro 85% cacao"),
        ("bolsas de basura 30 litros", "Bolsas de basura 30 l"),
    ],
)
def test_a_number_that_names_the_product_is_looked_for(line: str, wanted: str) -> None:
    shelf = rows(
        "Pañales T5 44 ud",
        "Pañales T4 50 ud",
        "Sartén 24 cm",
        "Sartén 20 cm",
        "Chocolate negro 85% cacao",
        "Chocolate negro 70% cacao",
        "Bolsas de basura 30 l",
        "Bolsas de basura 50 l",
    )
    assert named(_with_numbers(shelf, _numbers_said(item(line)))) == [wanted]


def test_the_products_that_say_the_whole_line_win_brand_included() -> None:
    shelf = rows("Queso fresco de vaca", "Queso La Vaca que ríe 16 porciones")
    content = (("vaca",), ("rie",))
    assert named(_with_line_words(shelf, content, BRANDS)) == ["Queso La Vaca que ríe 16 porciones"]


def test_a_container_says_the_size_it_means() -> None:
    drink = {"base_unit": "l", "packaging": None}
    beers = [
        *rows("Cerveza lata", **drink, pack_count=1, base_quantity=Decimal("0.33")),
        *rows("Cerveza pack 12", **drink, pack_count=12, base_quantity=Decimal("0.33")),
    ]
    assert named(_in_the_container(beers, item("2 cajas de cerveza", 2))) == ["Cerveza pack 12"]
    assert len(_in_the_container(beers, item("cerveza"))) == 2
    waters = [
        *rows("Agua 1,5 l", **drink, pack_count=1, base_quantity=Decimal("1.5")),
        *rows("Agua 5 l", **drink, pack_count=1, base_quantity=Decimal("5")),
    ]
    assert named(_in_the_container(waters, item("garrafa de agua"))) == ["Agua 5 l"]
    pulses = rows("Garbanzo pedrosillano 1 kg", "Garbanzo cocido 400 g", base_unit="kg")
    assert named(_in_the_container(pulses, item("2 botes de garbanzos", 2))) == [
        "Garbanzo cocido 400 g"
    ]


def packs(unit: BaseUnit, *sizes: tuple[str, str]) -> list[tuple[dict, Product]]:
    """Products as (price, size)."""
    return [
        (
            {"product_id": pid, "name": f"p{pid}", "packaging": None},
            Product(
                product_id=pid,
                canonical_id=1,
                price=Decimal(price),
                base_quantity=Decimal(size),
                base_unit=unit,
                pack_count=1,
            ),
        )
        for pid, (price, size) in enumerate(sizes, start=1)
    ]


def test_a_dozen_whose_name_was_cut_is_not_one_egg() -> None:
    shelf = packs(BaseUnit.UD, ("1.80", "6"), ("3.00", "12"), ("3.20", "12"), ("4.30", "1"))
    assert [product.net_quantity for _, product in _with_guessed_counts(shelf)] == [6, 12, 12, 6]
    alone = packs(BaseUnit.UD, ("0.30", "1"))
    assert _with_guessed_counts(alone) == alone


def test_a_bare_line_of_ham_is_a_sliced_pack_and_not_a_leg() -> None:
    legs = packs(
        BaseUnit.KG, ("3", "0.1"), ("4", "0.15"), ("49", "6.5"), ("59", "7"), ("65", "7.5")
    )
    assert _default_quantity(item("jamón serrano"), None, "kg", legs) == Decimal("0.15")


def test_a_line_without_an_amount_is_not_ten_jars() -> None:
    salt = packs(BaseUnit.KG, ("0.45", "1"), ("1.14", "0.1"))
    kept = _without_the_tiny(salt, Decimal(1), 5)
    assert [product.product_id for _, product in kept] == [1]
    assert len(_without_the_tiny(salt, Decimal(1))) == 2
    # The only size there is stays: better dear than nothing.
    assert _without_the_tiny(salt[1:], Decimal(1), 5) == salt[1:]
