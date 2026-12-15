"""Contracts of the characteristic values a rule reads from a product name (decision 0031).

No database: the schemas are small families built here, one per rule under test.
"""

from __future__ import annotations

import pytest

from smart_basket.matching.characteristic_rules import RuleValue, extract_by_rules
from smart_basket.matching.characteristics import (
    Characteristic,
    FamilySchema,
    Plain,
    Role,
    Value,
)


def _value(key: str, *forms: str) -> Value:
    return Value(key=key, name=key.replace("_", " "), forms=forms or (key,))


def _characteristic(
    key: str, *values: Value, leaves: tuple[str, ...] = (), role: Role = Role.SEPARATES
) -> Characteristic:
    return Characteristic(
        key=key, name=key, role=role, values=values, plain=Plain.ANY, leaves=leaves
    )


def _family(*characteristics: Characteristic) -> FamilySchema:
    return FamilySchema(family="pescado", characteristics=characteristics)


def test_calibre_reads_the_range_of_the_name_when_the_value_exists():
    family = _family(_characteristic("calibre", _value("18_20"), _value("20_22"), role=Role.FILTER))

    read = extract_by_rules("Sardinillas en aceite de oliva 20-22", "sardina", family)

    assert read == {"calibre": RuleValue("calibre", "20_22", "20-22")}


def test_calibre_outside_the_closed_list_of_values_is_not_read():
    family = _family(_characteristic("calibre", _value("18_20"), role=Role.FILTER))

    assert extract_by_rules("Sardinillas en aceite de oliva 20-22 piezas", "sardina", family) == {}


@pytest.mark.parametrize("written", ["20-22", "20/22", "20 / 22"])
def test_calibre_takes_either_separator(written):
    family = _family(_characteristic("calibre", _value("20_22"), role=Role.FILTER))

    read = extract_by_rules(f"Sardinillas {written}", "sardina", family)

    assert read["calibre"].value == "20_22"


def test_a_reversed_range_is_not_a_calibre():
    family = _family(_characteristic("calibre", _value("22_20"), role=Role.FILTER))

    assert extract_by_rules("Sardinillas 22-20 piezas", "sardina", family) == {}


@pytest.mark.parametrize(
    "name",
    [
        "Arroz redondo 500 g",
        "Patatas 2-3 kg",
        "Agua mineral 1-2 l",
        "Zumo 25-30 cl",
        "Bebida 20-22%",
        "Pack 6x125 g",
    ],
)
def test_a_size_or_a_pack_is_never_a_calibre(name):
    family = _family(
        _characteristic("calibre", _value("2_3"), _value("1_2"), _value("25_30"), role=Role.FILTER)
    )

    assert extract_by_rules(name, "arroz", family) == {}


@pytest.mark.parametrize(
    "name",
    [
        "Patatas 2-3 kilos",
        "Agua mineral 1-2 litros",
        "Arroz redondo 250-300 gr",
        "Levadura 2-3 gramos",
    ],
)
def test_a_written_out_unit_is_never_a_calibre(name):
    family = _family(
        _characteristic(
            "calibre", _value("2_3"), _value("1_2"), _value("250_300"), role=Role.FILTER
        )
    )

    assert extract_by_rules(name, "arroz", family) == {}


def test_pieces_are_a_count_not_a_calibre():
    family = _family(_characteristic("calibre", _value("20_22"), role=Role.FILTER))

    assert extract_by_rules("Sardinillas 20-22 piezas", "sardina", family) == {}


def test_two_valid_ranges_leave_the_calibre_in_doubt():
    family = _family(_characteristic("calibre", _value("18_20"), _value("20_22"), role=Role.FILTER))

    assert extract_by_rules("Sardinillas 18-20 y 20-22", "sardina", family) == {}


def test_the_same_range_read_twice_is_still_one_calibre():
    family = _family(_characteristic("calibre", _value("20_22"), role=Role.FILTER))

    read = extract_by_rules("Lote 20-22 y 20-22", "sardina", family)

    assert read == {"calibre": RuleValue("calibre", "20_22", "20-22")}


def test_forms_read_one_value_per_characteristic():
    family = _family(
        _characteristic(
            "dieta", _value("sin_lactosa", "sin lactosa"), _value("con_lactosa", "leche")
        ),
        _characteristic("sabor", _value("fresa"), _value("platano")),
    )

    read = extract_by_rules("Yogur sin lactosa sabor fresa", "yogur", family)

    assert read == {
        "dieta": RuleValue("dieta", "sin_lactosa", "sin lactosa"),
        "sabor": RuleValue("sabor", "fresa", "fresa"),
    }


def test_forms_of_two_values_of_a_characteristic_leave_it_in_doubt():
    family = _family(_characteristic("sabor", _value("fresa"), _value("platano")))

    assert extract_by_rules("Yogur sabor fresa y plátano", "yogur", family) == {}


@pytest.mark.parametrize(
    "name",
    [
        "Galletas de chocolate blanco",
        "GALLETAS DE CHOCOLATE BLANCO",
        "galletas  de chocolaté blanco",
    ],
)
def test_a_form_inside_a_longer_form_of_another_value_gives_way(name):
    family = _family(
        _characteristic(
            "sabor",
            _value("chocolate", "chocolate"),
            _value("chocolate_blanco", "chocolate blanco"),
        )
    )

    read = extract_by_rules(name, "galletas", family)

    assert read == {"sabor": RuleValue("sabor", "chocolate_blanco", "chocolate blanco")}


def test_a_longer_form_does_not_hide_another_value_it_does_not_contain():
    # Two flavours named apart are a mix, however many words each takes.
    family = _family(
        _characteristic(
            "sabor",
            _value("chocolate_con_leche", "chocolate con leche"),
            _value("avellana", "avellanas"),
        )
    )

    assert extract_by_rules("Crema de chocolate con leche y avellanas", "crema", family) == {}


def test_a_form_inside_a_longer_word_is_not_a_match():
    family = _family(_characteristic("producto", _value("leche")))

    assert extract_by_rules("Lechera condensada", "leche", family) == {}


def test_a_characteristic_restricted_by_leaves_is_not_read_for_another_leaf():
    family = _family(
        _characteristic("calibre", _value("20_22"), leaves=("sardina",), role=Role.FILTER)
    )

    assert extract_by_rules("Sardinillas 20-22", "atun", family) == {}
    assert extract_by_rules("Sardinillas 20-22", "sardina", family) == {
        "calibre": RuleValue("calibre", "20_22", "20-22")
    }


def test_a_name_without_a_clue_gives_nothing_not_even_from_the_leaf():
    family = _family(_characteristic("sabor", _value("fresa")))

    assert extract_by_rules("Producto en conserva", "fresa", family) == {}
