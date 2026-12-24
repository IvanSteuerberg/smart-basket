"""The names on sale say which shelf a line goes to when its forms do not (pure rules)."""

from __future__ import annotations

import pytest

from smart_basket.vocabulary.build import type_forms
from smart_basket.vocabulary.shelf_words import ShelfWords, stem

HERBS, SPICES, LEMON, SODA, CHEESE, PASTA, FABADA, STEWS, SHADES = range(1, 10)
CATEGORIES = [
    (HERBS, "hierbas", "Hierbas secas", False),
    (SPICES, "especias", "Otras especias", False),
    (LEMON, "limon", "Limón", False),
    (SODA, "refresco", "Refresco", False),
    (CHEESE, "queso", "Queso", False),
    (PASTA, "pasta", "Macarrones", False),
    (FABADA, "fabada", "Fabada", False),
    (STEWS, "guisos", "Platos de cuchara", False),
    (SHADES, "tinte", "Tinte", True),
]


def names(category: int, *products: str) -> list[tuple[str, int, int]]:
    return [(name, chain, category) for chain, name in enumerate(products, start=1)]


SHELVES = ShelfWords(
    [
        *names(HERBS, "Orégano 12 g", "Tomillo", "Mezcla de tomillo y romero"),
        *names(SPICES, "Romero hoja", "Romero 18 g", "DANI Romero", "Clavo"),
        *names(PASTA, "Macarrones Romero", "Macarrones con romero"),
        *names(LEMON, "Limón malla 1 kg", "Limones"),
        *names(SODA, "Fanta limón 2 l", "Refresco Fanta de limón", "Fanta naranja"),
        *names(CHEESE, "Queso Cabrales 100 g", "Queso DOP Cabrales", "Crema de queso cabrales"),
        *names(FABADA, "Fabada casera"),
        *names(STEWS, *(f"Fabada asturiana {n}" for n in range(9)), "Lentejas"),
        *names(SHADES, "Tinte negro", "Tinte rubio"),
    ],
    CATEGORIES,
)


def moved(line: str, *current: int) -> str | None:
    shelf = SHELVES.shelf_for(line.split(), set(current))
    return shelf.key if shelf else None


@pytest.mark.parametrize(
    ("line", "current", "shelf"),
    [
        # Nothing among the herbs is rosemary itself, only a mix that has some.
        ("romero", HERBS, "especias"),
        ("fanta de limon", LEMON, "refresco"),
        # One lonely product gives way to a shelf with many times more.
        ("fabada", FABADA, "guisos"),
    ],
)
def test_a_line_goes_to_the_shelf_that_sells_what_it_says(line, current, shelf):
    assert moved(line, current) == shelf


def test_a_word_no_form_knows_is_found_among_the_names():
    assert moved("cabrales") == "queso"


@pytest.mark.parametrize(
    ("line", "current"),
    [("limon", LEMON), ("limones", LEMON), ("tomillo", HERBS), ("fanta naranja", SODA)],
)
def test_a_line_its_shelf_sells_stays(line, current):
    assert moved(line, current) is None


def test_a_word_nobody_sells_or_a_shelf_of_shades_moves_nothing():
    assert moved("unicornio") is None
    assert moved("tinte") is None
    assert moved("de") is None


def test_plurals_share_their_stem():
    assert stem("tomates") == stem("tomate")
    assert stem("limones") == stem("limon")
    assert stem("pan") == "pan"


def test_a_type_without_forms_answers_to_its_own_name():
    assert type_forms("Cacao en polvo") == ("cacao en polvo",)
    assert "maíz en lata" in type_forms("Maíz (conservas)")
    assert "patata congelada" in type_forms("Patata (congelados)")
    # The bare word stays with the fresh one, and a mere shape names nothing.
    assert "maíz" not in type_forms("Maíz (conservas)")
    assert type_forms("Yogur (yogures)") == ()
    assert type_forms("Crema") == ()
