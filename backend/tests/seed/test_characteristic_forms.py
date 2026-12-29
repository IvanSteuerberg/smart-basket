"""Forms of the shipped characteristics schema that would read a value into most product names."""

from smart_basket.matching.characteristic_rules import extract_by_rules
from smart_basket.matching.characteristics import load_schema
from smart_basket.preprocessor.text import fold
from smart_basket.seed import DEFAULT_DATA_DIR

#: Words a brand puts on any product to say it is the usual one. As the form of a value that is
#: not ordinary, they mark ordinary products with it: the form «original» of `extra_stout` marked
#: 29 lagers as stout. «extra» is not here: it is a legal grade (cerveza extra, confitura extra,
#: aceite de oliva virgen extra) or a size grade (fish).
GENERIC = frozenset(
    fold(word)
    for word in (
        "original",
        "originales",
        "normal",
        "clásico",
        "clásica",
        "clásicos",
        "clásicas",
        "tradicional",
        "regular",
        "estándar",
        "básico",
        "básica",
        "premium",
        "de siempre",
        "auténtico",
        "auténtica",
    )
)


def test_both_vitamins_in_the_label_count_in_either_order():
    family = load_schema(DEFAULT_DATA_DIR / "characteristics_es.json").families["parafarmacia"]
    for label in ("Vitamina K2 y vitamina D3", "Vitamina D3 y vitamina K2"):
        values = extract_by_rules(label, "vitaminas", family)
        assert values["composicion"].value == "vitamina_d3_k2"
    single = extract_by_rules("Vitamina D3", "vitaminas", family)
    assert single["composicion"].value == "vitamina_d3"


def test_no_generic_word_is_a_form_of_a_value_that_is_not_ordinary():
    schema = load_schema(DEFAULT_DATA_DIR / "characteristics_es.json")
    offending = [
        f"{family.family}.{characteristic.key}.{value.key}: {form!r}"
        for family in schema.families.values()
        for characteristic in family.characteristics
        for value in characteristic.values
        if not value.ordinary
        for form in value.forms
        if fold(form) in GENERIC and fold(form) != fold(value.key.replace("_", " "))
    ]
    assert offending == []


#: Words that join the others in a name: as a form they match almost every product and list line.
#: F2 named a value «De» with the form «de» («Galletas de desayuno» → `desayuno`), so «galletas
#: de chocolate» read as breakfast biscuits.
FUNCTION_WORDS = frozenset(
    {"de", "del", "con", "sin", "y", "e", "o", "u", "el", "la", "los", "las", "en", "a", "al"}
    | {"para", "por", "un", "una", "tipo", "sabor", "estilo"}
)


def test_no_form_is_a_function_word():
    schema = load_schema(DEFAULT_DATA_DIR / "characteristics_es.json")
    offending = [
        f"{family.family}.{characteristic.key}.{value.key}: {form!r}"
        for family in schema.families.values()
        for characteristic in family.characteristics
        for value in characteristic.values
        for form in value.forms
        if fold(form) in FUNCTION_WORDS
    ]
    assert offending == []
