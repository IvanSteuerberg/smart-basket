"""What the marks of the reader of the shelves make a line buy, without a database."""

from dataclasses import replace
from decimal import Decimal

import pytest

from smart_basket.optimizer import BaseUnit, Product, Unit
from smart_basket.reader.reading import CLOSE, EXPECTED, OTHER, VERSION, Must
from smart_basket.reader.store import Marks
from smart_basket.recommender.catalog import (
    Item,
    _as_packs,
    _as_read,
    _by_packs,
    _by_the_piece,
    _half_the_usual,
    _in_carafes,
    _in_containers,
    _most_packs,
    _respect_shelf_choice,
    _RowIndex,
    _saying_the_most,
    _telling,
    _the_large,
    _twice_the_usual,
    _units_of_a_pack,
    _unsaid,
)


def row(product_id, zone_id, *, canonical=None, name="Pan", shelf=1):
    return {
        "product_id": product_id,
        "zone_id": zone_id,
        "canonical_id": canonical or product_id,
        "name": name,
        "ancestor_ids": [shelf],
        "link_ancestor_ids": [],
    }


def bought(rows, by_product, by_the_rules=(), by_canonical=None, line="pan"):
    marks = Marks(1, line, by_product=by_product, by_canonical=by_canonical or {})
    chosen = _as_read(line, marks, _RowIndex(rows), list(by_the_rules))
    return {(r["product_id"], r["zone_id"]): r.get("near") for r in chosen}


@pytest.mark.parametrize(
    ("line", "ok", "wrong"),
    [
        ("jamón extra, mirar q no lleve lactosa", "Jamón sin lactosa", "Jamón extra"),
        ("pan sin gluten", "Pan s/gl", "Pan con gluten"),
        ("pan sin gluten", "Pan sin gluten", "Pan sin gluten, puede contener gluten"),
        ("yogur sin azúcar", "Yogur sin azúcar", "Yogur sin azúcares añadidos"),
        ("tomate sin azúcar añadido", "Tomate 0% azúcares añadidos", "Tomate 0%"),
        ("pan que no contenga gluten ni lactosa", "Pan sin gluten ni lactosa", "Pan sin gluten"),
    ],
)
def test_preserve_label_constraints_before_ranking_stored_marks(line, ok, wrong):
    rows = [
        row(1, 10, canonical=1, name=wrong),
        row(2, 10, canonical=1, name=ok),
        row(3, 20, canonical=1, name=wrong),
        row(4, 30, canonical=2, name=wrong),
    ]
    assert bought(rows, {1: EXPECTED, 2: VERSION}, rows, {1: EXPECTED}, line) == {(2, 10): None}


def test_each_shop_sells_the_best_it_has() -> None:
    rows = [row(1, 10), row(2, 10), row(3, 20), row(4, 30)]

    assert bought(rows, {1: EXPECTED, 2: VERSION, 3: VERSION, 4: OTHER}) == {
        (1, 10): None,
        (3, 20): None,
    }


@pytest.mark.parametrize(
    ("text", "key", "good", "wrong"),
    [
        ("leche desn", "leche", "Leche desnatada", "Leche entera"),
        ("plátano de freír", "platano", "Plátano macho", "Plátano de Canarias"),
        ("pañales talla 4+", "panales", "Pañales T4+", "Pañales T4"),
    ],
)
def test_a_stored_ranking_cannot_replace_the_verified_type(text, key, good, wrong):
    line = Item(text=text, category_key=key)
    allowed = row(1, 10, name=good)
    other = row(2, 10, name=wrong)
    ignored = row(1, 20, name=good)
    marks = Marks(1, text, by_product={2: EXPECTED, 1: VERSION})
    ranked = _as_read(text, marks, _RowIndex([allowed, other]), [allowed])
    assert ranked == [other]
    assert _respect_shelf_choice(line, ranked, [allowed]) == [allowed]
    assert _respect_shelf_choice(line, [other, ignored, allowed], [allowed]) == [allowed]
    assert _respect_shelf_choice(line, ranked, []) == []
    assert _respect_shelf_choice(line, [], [allowed]) == []


def test_the_closest_thing_says_what_it_lacks() -> None:
    rows = [row(1, 10, name="Hummus clásico")]

    assert bought(rows, {1: CLOSE}, line="hummus ecológico") == {(1, 10): "ecológico"}


def test_a_shop_the_reader_saw_nothing_in_tells_what_its_product_lacks() -> None:
    rows = [row(1, 10, name="Arroz sushi"), row(2, 20, name="Arroz integral")]
    marks = Marks(
        1, "arroz para sushi", by_product={1: EXPECTED}, musts=(Must("para sushi", ("sushi",)),)
    )

    chosen = _as_read("arroz para sushi", marks, _RowIndex(rows), rows)

    assert {r["product_id"]: r.get("near") for r in chosen} == {1: None, 2: "para sushi"}


def test_a_product_that_was_not_shown_has_the_mark_of_its_article() -> None:
    rows = [row(1, 10, canonical=7), row(2, 20, canonical=7), row(3, 20, canonical=8)]

    assert bought(rows, {1: EXPECTED}, by_canonical={7: EXPECTED}) == {
        (1, 10): None,
        (2, 20): None,
    }


def test_another_brand_does_not_take_the_mark_of_the_article() -> None:
    rows = [
        row(1, 10, canonical=7, name="Monster Energy 500 ml"),
        row(2, 20, canonical=7, name="Monster lata"),
        row(3, 20, canonical=7, name="Rodeo Energy Drink"),
        row(4, 30, canonical=7, name="Powerking"),
        row(5, 40, canonical=9, name="El Diablo"),
    ]
    marks = Marks(
        1, "monster", brand="Monster", by_product={1: EXPECTED}, by_canonical={7: EXPECTED}
    )

    # Neither from the marks of its article nor from what the rules chose.
    assert [r["product_id"] for r in _as_read("monster", marks, _RowIndex(rows), rows)] == [1, 2]


def test_a_shop_without_marks_keeps_what_the_rules_chose_on_the_same_shelf() -> None:
    rows = [row(1, 10), row(2, 20), row(3, 30, shelf=2)]

    assert bought(rows, {1: EXPECTED}, by_the_rules=rows) == {(1, 10): None, (2, 20): None}


def test_the_rules_are_not_heard_when_the_reader_turned_down_what_they_chose() -> None:
    rows = [row(1, 10), row(2, 10), row(3, 10), row(4, 20)]
    marks = {1: EXPECTED, 2: OTHER, 3: OTHER}

    assert bought(rows, marks, by_the_rules=[rows[1], rows[2], rows[3]]) == {(1, 10): None}


def test_nothing_is_bought_when_nothing_was_accepted() -> None:
    rows = [row(1, 10), row(2, 20)]

    assert bought(rows, {1: OTHER}, by_the_rules=rows) == {}


def test_what_a_name_leaves_out_is_told_in_the_words_of_the_line() -> None:
    assert _unsaid("2 l de leche fresca ecológica", "Leche fresca entera") == "ecológica"
    assert _unsaid("leche fresca", "Leche fresca entera") == ""
    # What it comes in, only when it is all that is missing.
    assert _unsaid("coca cola 24 latas", "Refresco 2 litros Coca-Cola") == "latas"
    assert _unsaid("natillas 0% de vainilla", "Natillas de vainilla") == "0%"
    assert _unsaid("natillas 0%", "Natillas 0% azúcares") == ""
    assert _unsaid("2 latas de atún claro", "Atún en aceite") == "claro"
    assert _unsaid("3 paquetes de arroz", "Arroz redondo") == ""


def packs(*sizes, unit=BaseUnit.L):
    """A shop per letter: (shop, size of one, how many)."""
    return [
        (
            {"product_id": number, "zone_id": ord(shop), "name": "Cola"},
            Product(
                product_id=number,
                canonical_id=1,
                price=Decimal(1),
                base_quantity=Decimal(size),
                base_unit=unit,
                pack_count=count,
            ),
        )
        for number, (shop, size, count) in enumerate(sizes, 1)
    ]


def shown(rows):
    return {product.product_id: product.net_quantity for _, product in rows}


def test_cans_are_counted_and_not_the_litres_they_add_up_to() -> None:
    rows = packs(
        ("a", "0.33", 24), ("a", "2", 1), ("b", "0.33", 1), ("b", "0.25", 6), ("c", "2", 2)
    )

    # The bottles are left out where there are cans, and stand for some where there are none.
    assert shown(_in_containers(rows, Decimal("0.33"), "cola 24")) == {1: 24, 3: 1, 4: 6, 5: 12}


def test_a_line_that_names_the_can_is_counted_in_cans_among_many_bottles() -> None:
    rows = packs(*(("a", "0.33", 1),) * 3, *(("b", "2", 1),) * 9)

    assert _in_containers(rows, Decimal("0.33"), "cola 24") is None
    assert _in_containers(rows, Decimal("0.33"), "24 latas de cola") is not None


def test_a_shelf_that_is_not_sold_in_containers_is_asked_by_weight() -> None:
    rows = packs(("a", "1", 1), ("b", "0.5", 1), ("c", "0.8", 1), unit=BaseUnit.KG)

    assert _in_containers(rows, Decimal("0.2"), "4 pepinos") is None


def test_the_large_pack_is_the_largest_of_each_shop_but_for_the_ones_of_a_bar() -> None:
    rows = packs(
        ("a", "0.4", 1), ("a", "3.8", 1), ("a", "0.8", 1), ("b", "0.4", 1), ("b", "0.3", 1)
    )

    assert set(shown(_the_large(rows))) == {3, 4, 5}


def test_a_line_that_accepts_only_large_bottles_is_not_counted_in_small_ones() -> None:
    assert _twice_the_usual(packs(("a", "8", 1), ("b", "8", 1), ("b", "5", 1)), Decimal("1.5"))
    assert not _twice_the_usual(packs(("a", "1.5", 1), ("b", "2", 1)), Decimal("1.5"))
    assert not _twice_the_usual(packs(("a", "8", 1)), None)


def test_two_large_bottles_sold_together_are_two() -> None:
    rows = packs(("a", 2, 2))

    assert [product.net_quantity for _, product in _as_packs(rows)] == [1]
    assert [product.net_quantity for _, product in _as_packs(rows, several=True)] == [2]


def test_a_carafe_is_the_large_one() -> None:
    def item(text, unit=Unit.UD):
        return Item(text=text, category_key="lejia", quantity=Decimal(2), unit=unit)

    assert _in_carafes(item("Lejía 2 garrafas"))
    assert not _in_carafes(item("Lejía 2 botellas"))
    # Its litres are written: the measure decides.
    assert not _in_carafes(item("lejía, garrafa de 5 l", Unit.L))


def test_a_pizza_is_not_one_of_the_nine_of_a_box() -> None:
    def pizza(product_id, grams, count=1):
        product = packs(("a", grams, count), unit=BaseUnit.KG)[0][1]
        row = {"product_id": product_id, "zone_id": 1, "name": "Pizza de atún", "packaging": None}
        return row, product

    line = Item(text="2 pizzas", category_key="pizza", quantity=Decimal(2))
    read = replace(line, marks=Marks(1, "2 pizzas", piece=Decimal("0.35")))
    counted = _by_the_piece(read, [pizza(1, "0.03", 9), pizza(2, "0.35")])

    assert [(row["product_id"], product.pack_count) for row, product in counted] == [(2, 1)]


def test_two_slices_from_the_counter_are_not_the_whole_kilo() -> None:
    def salmon(product_id, zone_id, grams, count, name):
        product = packs(("a", grams, count), unit=BaseUnit.KG)[0][1]
        row = {"product_id": product_id, "zone_id": zone_id, "name": name, "packaging": None}
        return row, replace(product, product_id=product_id, price=Decimal(10))

    rows = [
        salmon(1, 1, "0.15", 1, "Rodaja de salmón"),
        salmon(2, 2, "0.14", 1, "Rodaja de salmón"),
        salmon(3, 3, "0.16", 1, "Rodaja de salmón"),
        salmon(4, 4, "1", 1, "Salmón en rodajas el kilo"),
    ]
    counted = _in_containers(rows, Decimal("0.15"), "salmón 2 rodajas", 2)
    loose = {row["product_id"]: product for row, product in counted}[4]
    assert (loose.pack_count, loose.price) == (2, Decimal("3.00"))

    # Without the weight of a slice, the one of those of the packs.
    line = Item(text="salmón 2 rodajas", category_key="salmon", quantity=Decimal(2))
    line = replace(line, marks=Marks(1, line.text, piece=Decimal(0)))
    pairs = [salmon(1, 1, "0.2", 2, "Rodajas"), salmon(2, 2, "0.2", 2, "Rodajas"), rows[3]]
    loose = {row["product_id"]: product for row, product in _by_the_piece(line, pairs)}[4]
    assert (loose.pack_count, loose.price) == (2, Decimal("4.00"))


def test_among_equals_a_shop_sells_what_says_the_most_of_the_line() -> None:
    line = "pimentón de la vera dulce"
    rows = [
        {**row(1, 1, name="Pimentón dulce"), "price": Decimal(1), "base_quantity": Decimal(1)},
        {
            **row(2, 1, name="Pimentón dulce de la Vera"),
            "price": Decimal("1.5"),
            "base_quantity": Decimal(1),
        },
        # Another shop has only the plain one.
        {**row(3, 2, name="Pimentón dulce"), "price": Decimal(1), "base_quantity": Decimal(1)},
    ]
    marks = dict.fromkeys((1, 2, 3), EXPECTED)
    assert set(bought(rows, marks, line=line)) == {(2, 1), (3, 2)}

    # Unless the words cost far more than the thing.
    rows[1]["price"] = Decimal(4)
    assert set(bought(rows, marks, line=line)) == {(1, 1), (2, 1), (3, 2)}


@pytest.mark.parametrize(
    ("line", "worse", "better"),
    [
        ("pan tostado sin sal", "Pan tostado con sal marina", "Pan tostado sin sal"),
        ("fiambre de pavo", "Pechuga de pavo", "Fiambre de pavo"),
    ],
)
def test_the_words_of_a_line_choose_among_equals(line, worse, better) -> None:
    rows = [row(1, 1, name=worse), row(2, 1, name=better)]
    assert _saying_the_most(line, rows) == {2}


def test_how_it_comes_does_not_choose_among_equals() -> None:
    rows = [row(1, 1, name="Macarrones 1 kg"), row(2, 1, name="Macarrones paquete grande 500 g")]
    assert _saying_the_most("macarrones, el paquete grande", rows) == {1, 2}


def test_cans_counted_one_by_one_are_not_packs() -> None:
    line = Item(text="cerveza lata, 12", category_key="cerveza", quantity=Decimal(12))
    line = replace(line, marks=Marks(1, line.text))
    rows = packs(("a", "1", 6), ("b", "1", 6), ("c", "1", 6), unit=BaseUnit.UD)

    assert _units_of_a_pack(line, rows) == 6
    assert _units_of_a_pack(line, rows, counted=True) is None


@pytest.mark.parametrize(
    ("quantity", "unit", "piece", "most"),
    [
        ("1", Unit.UD, None, 5),
        ("2", Unit.UD, None, 16),
        ("12", Unit.UD, None, 24),
        ("2", Unit.KG, None, 24),
        ("30", Unit.UD, Decimal("0.33"), 30),
        ("1", Unit.UD, Decimal("0.33"), 5),
    ],
)
def test_a_few_small_packs_may_stand_for_each_one_counted(quantity, unit, piece, most) -> None:
    line = Item(text="sal gorda", category_key="sal", quantity=Decimal(quantity), unit=unit)

    assert _most_packs(line, piece) == most


def test_tubs_for_the_microwave_are_not_measured_by_the_kilo_of_rice() -> None:
    tubs = packs(("a", "0.25", 1), ("b", "0.2", 1), ("b", "0.4", 1), unit=BaseUnit.KG)

    assert _half_the_usual(tubs, Decimal(1))
    assert not _half_the_usual(tubs, Decimal("0.4"))
    assert not _half_the_usual(tubs, None)


def test_a_line_without_an_amount_is_one_pack_and_not_several_small_ones() -> None:
    def one(text, *, quantity=1, piece=None, fresh=False):
        marks = Marks(1, text, piece=piece)
        item = Item(text=text, category_key="x", quantity=Decimal(quantity), marks=marks)
        rows = packs(("a", "0.25", 1), unit=BaseUnit.KG)
        return _by_packs(item, [({**row, "fresh": fresh}, product) for row, product in rows])

    assert one("sal fina")
    assert not one("pimientos", fresh=True)
    assert not one("batidos pequeños", quantity=6, piece=Decimal("0.2"))
    assert not one("Coca-Cola, packs de latas", quantity=2)
    assert not one("papel higiénico, 32 rollos o así")


def test_a_slash_is_how_many_write_without() -> None:
    assert [token.key for token in _telling("queso havarti s/lactosa")] == [
        token.key for token in _telling("queso havarti sin lactosa")
    ]
