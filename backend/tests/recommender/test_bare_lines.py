"""Which products a line without a variant takes (pure rules, no database)."""

from __future__ import annotations

from smart_basket.recommender.catalog import (
    _is_plain,
    _ordinary_shelf,
    _with_line_words,
    _without_other_equivalences,
)


def rows(*specs: tuple[int, int, str, str | None]) -> list[dict]:
    """(product id, canonical id, product name, canonical name) as the catalog query gives them."""
    return [
        {"product_id": pid, "canonical_id": cid, "name": name, "canonical_name": card}
        for pid, cid, name, card in specs
    ]


def test_the_format_token_of_a_unit_split_is_not_a_variant():
    assert _is_plain("formato:volumen")
    assert _is_plain("ecologico")
    assert not _is_plain("integral")
    assert not _is_plain("regroup:3:8227")


def test_plain_canonicals_are_the_ordinary_shelf_unless_one_variant_outnumbers_them():
    # Basmati rice: one organic pack is plain, the main card (a regroup) holds three products.
    basmati = rows(
        (1, 10, "Arroz basmati eco", None),
        (2, 20, "Arroz basmati Hacendado", None),
        (3, 20, "Arroz basmati Dia", None),
        (4, 20, "Arroz basmati SOS", None),
    )
    assert not _ordinary_shelf(basmati, {10})
    # Greek yoghurt: the plain natural card outnumbers each flavour, though not all of them.
    greek = rows(
        (1, 10, "Griego natural A", None),
        (2, 10, "Griego natural B", None),
        (3, 20, "Griego fresa", None),
        (4, 30, "Griego limón", None),
        (5, 40, "Griego miel", None),
    )
    assert _ordinary_shelf(greek, {10})
    assert not _ordinary_shelf(greek, set())


def test_a_bare_line_leaves_out_a_minority_equivalence_even_under_a_plain_card():
    tuna = rows(
        (1, 10, "Atún claro en aceite de girasol Hacendado", "Atún en aceite de girasol"),
        (2, 10, "Atún claro en aceite de girasol Dia", "Atún en aceite de girasol"),
        (3, 20, "Atún en salsa de tomate Hacendado", "Atún en salsa de tomate"),
        (4, 30, "Atún claro bajo en sal Calvo", "Atún claro"),
    )
    groups = {10: frozenset({"en_aceite_girasol"}), 20: frozenset(), 30: frozenset({"sin_sal"})}
    kept = _without_other_equivalences(tuna, groups)
    assert [row["product_id"] for row in kept] == [1, 2]


def test_an_equivalence_most_of_the_shelf_carries_is_what_the_product_is():
    cocoa = rows(
        (1, 10, "Cacao puro A", "Cacao puro desgrasado sin azúcares añadidos"),
        (2, 10, "Cacao puro B", "Cacao puro desgrasado sin azúcares añadidos"),
        (3, 20, "Cacao puro C", "Cacao puro"),
    )
    assert len(_without_other_equivalences(cocoa, {10: frozenset(), 20: frozenset()})) == 3
    # Nothing but the equivalence on sale: the line keeps it rather than lose its products.
    alone = rows((1, 10, "Cerveza tostada 0,0", "Cerveza tostada sin alcohol"))
    assert len(_without_other_equivalences(alone, {10: frozenset({"sin_alcohol"})})) == 1


class _Brands:
    def brand_for(self, name: str) -> str | None:
        return "Casa Grande de Xanceda" if "Xanceda" in name else None


def test_a_line_word_is_not_matched_inside_the_brand_of_a_product():
    yoghurts = rows(
        (1, 10, "Yogur natural Dia 6 x 125 g", None),
        (2, 10, "Yogur natural ecológico Casa Grande de Xanceda 2 x 125 g", None),
    )
    kept = _with_line_words(yoghurts, (("grande",),), _Brands())
    assert [row["product_id"] for row in kept] == [1, 2]
    # A word of the description still narrows.
    kept = _with_line_words(yoghurts, (("ecologico",),), _Brands())
    assert [row["product_id"] for row in kept] == [2]


def test_a_line_without_something_never_picks_the_product_that_has_it():
    bread = rows(
        (1, 10, "Pan de molde blanco con corteza 700 g", None),
        (2, 10, "Pan de molde blanco 460 g", None),
    )
    kept = _with_line_words(bread, (("sin", "corteza"),), _Brands())
    assert [row["product_id"] for row in kept] == [2]
    bread.append(
        {
            "product_id": 3,
            "canonical_id": 10,
            "name": "Pan de molde sin corteza 450 g",
            "canonical_name": None,
        }
    )
    kept = _with_line_words(bread, (("sin", "corteza"),), _Brands())
    assert [row["product_id"] for row in kept] == [3]
