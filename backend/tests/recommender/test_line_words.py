"""The words of a line choose among the products of its shelf (pure rules)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from smart_basket.optimizer import BaseUnit, Product, Unit
from smart_basket.recommender.catalog import (
    CategoryInfo,
    Item,
    PhotoCandidate,
    _apart_from_nuances,
    _called_as_the_line,
    _content_words,
    _default_quantity,
    _generic_rows,
    _in_the_container,
    _line_measure,
    _named_values,
    _numbers_said,
    _RowIndex,
    _saying_the_named,
    _usual_rows,
    _with_guessed_counts,
    _with_line_words,
    _with_numbers,
    _with_variant_names,
    _without_lookalikes,
    _without_meat,
    _without_offcuts,
    _without_the_tiny,
    draft_photo,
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


@pytest.mark.parametrize(
    ("line", "content"), [("carne hamburguesa", ()), ("hamburguesa de carne", (("carne",),))]
)
def test_the_aisle_said_first_is_not_the_product(line: str, content) -> None:
    burger = CategoryInfo(1, None, "Hamburguesa", None, None, False)
    assert _content_words(item(line), burger, BRANDS) == content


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


@pytest.mark.parametrize(
    ("line", "shelf", "plain", "nuance"),
    [
        ("fideos finos", "Fideos", "fideos", "finos"),
        ("detergente ropa negra", "Detergente líquido", "detergente", "ropa negra"),
        ("aceitunas sin hueso", "Aceitunas", "aceitunas", "sin hueso"),
        # What cannot be replaced is never a nuance, nor what the shelf itself is.
        ("harina sin gluten", "Harina", "harina sin gluten", ""),
        ("yogur de soja", "Yogures", "yogur de soja", ""),
        ("queso en lonchas", "Queso en lonchas", "queso en lonchas", ""),
    ],
)
def test_a_nuance_can_be_left_out_and_a_need_cannot(
    line: str, shelf: str, plain: str, nuance: str
) -> None:
    category = CategoryInfo(1, None, shelf, None, None, False)
    left, said = _apart_from_nuances(item(line), category)
    assert (left.text, said) == (plain, nuance)


def _shelf(
    *sold: tuple[int, str], unusual: tuple[str, ...] = (), particular: tuple[str, ...] = ()
) -> _RowIndex:
    return _RowIndex(
        {
            "product_id": i,
            "zone_id": zone,
            "chain_id": zone,
            "name": name,
            "canonical_id": i,
            "canonical_name": name,
            "variant_key": "",
            "ordinary": name not in unusual,
            "unusual": [i] if name in unusual else [],
            "particular": name in particular,
            "base_quantity": Decimal("0.5"),
            "base_unit": "kg",
            "pack_count": 1,
            "ancestor_ids": [1],
        }
        for i, (zone, name) in enumerate(sold, start=1)
    )


def test_a_shop_that_does_not_say_the_nuance_offers_its_closest() -> None:
    noodles = CategoryInfo(1, None, "Fideos", None, "kg", False)
    sold = _shelf((1, "Fideo fino"), (1, "Fideo gordo"), (2, "Fideo cabellín"))
    found = _generic_rows(item("fideos finos"), noodles, sold, BRANDS, {})
    assert [(row["name"], row.get("near")) for row in found] == [
        ("Fideo fino", None),
        ("Fideo cabellín", "finos"),
    ]


@pytest.mark.parametrize(
    ("short", "full"),
    [("semi", "semidesnatada"), ("semidesn", "semidesnatada"), ("DESN", "desnatada")],
)
def test_short_milk_requests_use_the_same_type_for_the_photo_and_purchase(short, full):
    shelf = CategoryInfo(1, None, "Leche de vaca", None, "l", False)
    names = [
        f"Leche {kind} {brand}"
        for brand in ("Pascual", "Central Lechera Asturiana")
        for kind in ("entera", "desnatada", "semidesnatada")
    ]
    sold = _shelf(*[(1, label) for label in names])
    photos = [PhotoCandidate(name, name, 1, "l", Decimal(1)) for name in names]
    wanted = f"Leche {full} Central Lechera Asturiana"
    for label in (
        f"Leche {short} Asturiana",
        f"Leche Asturiana {short}",
        f"Leche {full} Asturiana",
    ):
        line = Item(text=label, category_key="leche")
        assert named(_generic_rows(line, shelf, sold, BRANDS, {})) == [wanted]
        assert draft_photo(line, shelf.name, BRANDS, photos, "default") == wanted
        assert line.text == label
        assert line.brand is None


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("2 kg de plátanos", [3, 4]),
        ("Plátano de Canarias", [3, 4]),
        ("Plátano canario", [3, 4]),
        ("Bananas", [0, 5]),
        ("Plátano macho", [1, 2, 6]),
        ("Plátanos para cocinar", [1, 2, 6]),
        ("Plátano de freír", [1, 2, 6]),
    ],
)
def test_plantains_do_not_replace_dessert_fruit_on_the_combined_shelf(text, wanted):
    shelf = CategoryInfo(1, None, "Plátano", None, "kg", False)
    labels = [
        "Banana el kilo",
        "Plátano macho el kilo",
        "Plátano cocinar Dole",
        "Plátano de Canarias",
        "Plátano canario IGP",
        "Plátano americano",
        "Plátano para freír",
    ]
    sold = _shelf(*[(i + 1, name) for i, name in enumerate(labels)])
    photos = [PhotoCandidate(name, name, 1, "kg", Decimal(1)) for name in labels]
    line = Item(text=text, category_key="platano")
    assert named(_generic_rows(line, shelf, sold, BRANDS, {})) == [labels[i] for i in wanted]
    assert draft_photo(line, shelf.name, BRANDS, photos, "default") == labels[wanted[0]]


@pytest.mark.parametrize("size", ["0", "4", "4+", "5", "5+", "9"])
def test_diaper_labels_apply_to_each_shop_and_photo_even_when_the_size_is_missing(size):
    shelf = CategoryInfo(1, None, "Pañales", None, "ud", False)
    names = [f"Pañales T{value} 48 ud" for value in ("0", "4", "4+", "5", "5+")]
    sold = _shelf(*[(1, label) for label in names], (2, "Pañales talla 6, 14 + kilos"))
    photos = [PhotoCandidate(name, name, 48, "ud", Decimal(48)) for name in names]
    wanted = [] if size == "9" else [f"Pañales T{size} 48 ud"]
    for prefix in ("talla ", "T"):
        line = Item(text=f"Pañales {prefix}{size}", category_key="panales")
        assert named(_generic_rows(line, shelf, sold, BRANDS, {})) == wanted
        image = draft_photo(line, shelf.name, BRANDS, photos, "default")
        assert image == (wanted[0] if wanted else None)


def test_a_shop_that_does_not_say_a_need_sells_nothing_for_it() -> None:
    flour = CategoryInfo(1, None, "Harina", None, "kg", False)
    sold = _shelf((1, "Harina sin gluten"), (2, "Harina de trigo"))
    found = _generic_rows(item("harina sin gluten"), flour, sold, BRANDS, {})
    assert named(found) == ["Harina sin gluten"]


def test_words_that_repeat_the_shelf_leave_nobody_out() -> None:
    pastry = CategoryInfo(1, None, "Bollería", None, "kg", False)
    sold = _shelf((1, "Cruasán de mantequilla"), (2, "Croissant clásico"), (2, "Napolitana"))
    found = _generic_rows(item("cruasán"), pastry, sold, BRANDS, {})
    assert named(found) == ["Cruasán de mantequilla", "Croissant clásico"]


def test_what_a_shop_keeps_in_its_frozen_aisle_is_frozen() -> None:
    hake = [
        *rows("Merluza congelada", frozen=False),
        *rows("Filetes de merluza", zone=2, frozen=True),
        *rows("Lomo de merluza", zone=3, frozen=False),
    ]
    assert named(_with_variant_names(hake, ["congelado"])) == [
        "Merluza congelada",
        "Filetes de merluza",
    ]


def test_a_shop_with_no_plain_product_offers_the_one_it_has() -> None:
    courgette = CategoryInfo(1, None, "Calabacín", None, "kg", False)
    sold = _shelf(
        *((1, f"Calabacín {n}") for n in "abcd"),
        (1, "Calabacín baby"),
        (3, "Calabacín kg"),
        (2, "Calabacín verde"),
        unusual=("Calabacín baby", "Calabacín verde"),
    )
    found = _generic_rows(item("calabacín"), courgette, sold, BRANDS, {})
    assert [row["name"] for row in found if "near" in row] == ["Calabacín verde"]
    assert "Calabacín baby" not in named(found)


def test_a_product_that_writes_the_named_value_holds_it() -> None:
    rows = [
        {"canonical_id": 1, "name": "Mollete antequerano"},
        {"canonical_id": 2, "name": "Molletes EL HORNO"},
        {"canonical_id": 3, "name": "Mollete tierno"},
        {"canonical_id": 4, "name": "Panecillo"},
    ]
    held = {1: frozenset({7}), 2: frozenset[int](), 3: None, 4: frozenset[int]()}
    found = _saying_the_named("molletes", rows, held, (frozenset({7}),), {7: (("mollete",),)})
    assert found[1] == found[2] == {7}
    assert (found[3] or set()) > {7}
    assert not found[4]


def test_plain_chicken_prefers_meat_to_breaded_bites_and_backbones() -> None:
    breast = "Pechuga de pollo certificado entera Carrefour 400 g aprox"
    bites = "Delicias de pechuga de pollo Carrefour Extra 500 g."
    back = "Espinazo de pollo el kilo"
    shelf = rows(bites, "Pechuga de pollo Villaroy", "Pechuga empanada de pollo", breast)
    for key in ("pollo", "pollo_pechuga"):
        plain = replace(item("pechuga de pollo"), category_key=key)
        assert named(_without_lookalikes(shelf, plain)) == [breast]
        specific = replace(plain, text="delicias de pechuga de pollo")
        assert bites in named(_without_lookalikes(shelf, specific))
    assert named(_without_offcuts(rows(back, breast), item("pollo"))) == [breast]
    assert back in named(_without_offcuts(rows(back, breast), item("espinazo de pollo")))


def test_breadsticks_are_not_the_wholemeal_bread_of_a_shop_that_has_it() -> None:
    rows = [
        {"zone_id": 1, "name": "Picos de pan integrales"},
        {"zone_id": 1, "name": "Pan de molde integral"},
        {"zone_id": 2, "name": "Biscotes integrales"},
    ]
    line = Item(text="pan integral", category_key="pan")
    found = [row["name"] for row in _without_lookalikes(rows, line)]
    assert sorted(found) == ["Biscotes integrales", "Pan de molde integral"]


def test_a_denied_value_is_not_named() -> None:
    forms = {1: (("sal",),), 2: (("sin", "sal"),)}
    held = {5: frozenset({1}), 6: frozenset({2})}
    assert _named_values("pipas sin sal", held, forms) == (frozenset({2}),)
    assert _named_values("pipas con sal", held, forms) == (frozenset({1}),)


def test_a_family_without_a_unit_is_measured_as_nearly_all_of_it() -> None:
    def bottle(product_id: int, unit: BaseUnit) -> tuple[dict[str, int], Product]:
        product = Product(
            product_id=product_id,
            canonical_id=1,
            price=Decimal(1),
            base_quantity=Decimal(1),
            base_unit=unit,
        )
        return {"product_id": product_id, "chain_id": 1}, product

    wine = [bottle(i, BaseUnit.L) for i in range(9)]
    assert _line_measure(item("vino"), None, [*wine, bottle(9, BaseUnit.UD)]) == "l"
    assert _line_measure(item("vino"), None, [*wine[:3], bottle(9, BaseUnit.UD)]) is None
    bread = [bottle(i, BaseUnit.KG) for i in range(9)]
    assert _line_measure(item("galletas"), None, [*bread, bottle(9, BaseUnit.UD)]) == "kg"
    loaf = replace(item("pan"), category_key="pan")
    assert _line_measure(loaf, None, [*bread, bottle(9, BaseUnit.UD)]) is None


def test_a_shop_without_the_usual_leaf_has_the_rest_of_the_family() -> None:
    mixed = CategoryInfo(2, 1, "Carne picada mixta", None, "kg", False)
    minced = CategoryInfo(
        1, None, "Carne picada", None, "kg", True, usual=(mixed,), bare_forms=("carne picada",)
    )
    rows = [
        {**row, "ancestor_ids": [1, 2] if "mixta" in row["name"] else [1]}
        for row in _shelf(
            (1, "Carne picada mixta"), (1, "Picada de cerdo"), (2, "Picada de pavo")
        ).by_ancestor[1]
    ]
    line = replace(item("carne picada"), accept="any")
    whole = [row for row in rows if row["zone_id"]]
    found = _usual_rows(line, minced, whole, _RowIndex(rows), BRANDS, {})
    assert [(row["name"], row.get("near")) for row in found] == [
        ("Carne picada mixta", None),
        ("Picada de pavo", ""),
    ]


def test_a_bare_line_takes_the_common_kind_where_the_shop_has_it() -> None:
    chorizo = CategoryInfo(1, None, "Chorizo", None, "kg", False)
    boar = "Chorizo de jabalí"
    sold = _shelf((1, "Chorizo casero"), (1, boar), (2, boar), particular=(boar,))
    found = _generic_rows(item("chorizo"), chorizo, sold, BRANDS, {})
    assert [(row["zone_id"], row["name"]) for row in found] == [(1, "Chorizo casero"), (2, boar)]
    asked = _generic_rows(item("chorizo de jabalí"), chorizo, sold, BRANDS, {})
    assert named(asked) == [boar, boar]
