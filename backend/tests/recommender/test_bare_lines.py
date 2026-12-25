"""Which products a line without a variant takes (pure rules, no database)."""

from __future__ import annotations

import pytest

from smart_basket.navigation.sections import FamilyNav, NavCatalog, NavSection, UnknownNavSection
from smart_basket.navigation.sections import Rule as NavRule
from smart_basket.preprocessor.text import words
from smart_basket.recommender.catalog import (
    CategoryInfo,
    Item,
    _called,
    _category_words,
    _held_no_plain,
    _is_plain,
    _keeps_plain,
    _measured,
    _named_choice,
    _named_values,
    _ordinary_shelf,
    _view_canonical_ids,
    _with_line_words,
    _with_variant_names,
    _without_other_equivalences,
    _without_own_values,
)


def rows(*specs: tuple[int, int, str, str | None]) -> list[dict]:
    """(product id, canonical id, product name, canonical name) as the catalog query gives them."""
    return [
        {
            "chain_id": 1,
            "product_id": pid,
            "canonical_id": cid,
            "name": name,
            "canonical_name": card,
        }
        for pid, cid, name, card in specs
    ]


#: The non-ordinary values of each canonical of the cream family, as `canonical.unusual` keeps
#: them: cooking cream (11), light cooking cream (11, 12), soy (11, 13), natural (none) and one
#: whose verdict is not known yet.
UNUSUAL = {
    1: frozenset({11}),
    2: frozenset({11, 12}),
    3: frozenset({11, 13}),
    4: frozenset(),
    5: None,
}
#: The forms of those values, split into words as the seed gives them.
FORMS = {
    11: (words("para cocinar"), words("cocinar")),
    12: (words("ligera"),),
    13: (words("vegetal"), words("soja")),
}


def test_a_line_naming_a_non_ordinary_value_names_that_value_alone():
    named = _named_values("Nata d cocinar", UNUSUAL, FORMS)
    assert named == (frozenset({11}),)
    assert _named_choice(UNUSUAL, named) == {1}


def test_a_line_naming_two_values_takes_the_canonical_carrying_only_them():
    named = _named_values("Nata ligera para cocinar", UNUSUAL, FORMS)
    assert named == (frozenset({12}), frozenset({11}))
    assert _named_choice(UNUSUAL, named) == {2}


def test_a_named_value_no_canonical_carries_alone_falls_back_to_the_superset():
    only_mixed = {2: frozenset({11, 12}), 3: frozenset({11, 13})}
    assert _named_choice(only_mixed, (frozenset({11}),)) == {2, 3}


def test_a_line_naming_no_value_names_none():
    assert _named_values("Nata", UNUSUAL, FORMS) == ()
    assert _named_choice(UNUSUAL, ()) == set()


def test_values_one_word_names_are_alternatives():
    # «trozos» is the plural of a piece («trozo») and the form of diced («tacos»): a line asking
    # for «trozos de chorizo» takes either, and a canonical with neither is not chosen.
    unusual = {1: frozenset({41}), 2: frozenset({42}), 3: frozenset({43}), 4: frozenset()}
    forms = {
        41: (words("trozo"),),
        42: (words("trozos"), words("taquitos")),
        43: (words("lonchas"),),
    }
    named = _named_values("Trozos d chorizo", unusual, forms)
    assert named == (frozenset({41, 42}),)
    assert _named_choice(unusual, named) == {1, 2}


def category(name: str, *above: str) -> CategoryInfo:
    return CategoryInfo(1, None, name, None, None, False, ancestor_names=above)


def test_a_value_the_category_itself_says_is_left_out_before_choosing():
    # On the chorizo shelf every product is «chorizo»: «Trozos d chorizo» names only the piece.
    unusual = {1: frozenset({21, 22}), 2: frozenset({21}), 3: None}
    forms = {21: (words("chorizo"),), 22: (words("trozo"), words("trozos"))}
    shelf = category("Chorizo", "Fiambres y embutidos")
    left = _without_own_values(unusual, forms, _category_words(shelf, "Trozos d chorizo"))
    assert left == {1: frozenset({22}), 2: frozenset(), 3: None}
    named = _named_values("Trozos d chorizo", left, forms)
    assert named == (frozenset({22}),)
    assert _named_choice(left, named) == {1}


def test_a_line_refined_from_the_family_repeats_the_family_words():
    # «Embutido» refined to cooked ham names nothing of its own; «Turrón de chocolate» names
    # its own shelf, so «chocolate» is what it asks for, though the family is «..., chocolate y
    # dulces».
    ham = category("Jamón cocido", "Fiambres y embutidos")
    assert "embutidos" in _category_words(ham, "Embutido")
    nougat = category("Turrón", "Azúcar, chocolate y dulces")
    assert "chocolate" not in _category_words(nougat, "Turrón de chocolate")
    unusual = {1: frozenset({31}), 2: frozenset()}
    forms = {31: (words("chocolate"),)}
    left = _without_own_values(unusual, forms, _category_words(nougat, "Turrón de chocolate"))
    assert _named_values("Turrón de chocolate", left, forms) == (frozenset({31}),)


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


def test_plain_canonicals_must_be_sold_by_most_chains_to_be_the_shelf():
    # Lip balms: every one is its own variant, and the two plain ones are in two of five chains.
    balms = [
        {**row, "chain_id": chain_id}
        for chain_id, row in enumerate(
            rows(
                (1, 10, "Bálsamo labial A", None),
                (2, 10, "Bálsamo labial B", None),
                (3, 20, "Bálsamo labial cereza", None),
                (4, 30, "Bálsamo labial fresa", None),
                (5, 40, "Bálsamo labial perlado", None),
            )
        )
    ]
    assert not _ordinary_shelf(balms, {10})
    assert _ordinary_shelf(balms, {10, 20})


def test_a_line_that_is_the_name_of_a_canonical_takes_it():
    nougat = rows(
        (1, 10, "Turrón imperial A", "Turrón imperial de cacahuete"),
        (2, 20, "Turrón B", "Turrón de cacahuete"),
        (3, 30, "Turrón C", "Turrón imperial de cacahuete y miel"),
    )
    assert _called("turrones imperiales con cacahuetes", nougat) == {10}
    assert _called("turrón", nougat) == set()


def test_a_consolidated_leaf_decides_the_shelf_with_the_canonicals_it_held():
    # «Queso rallado» went to the cheese type: grated mozzarella (30) from another leaf
    # outnumbers its plain grated cheese (10) there, but not on the leaf, which held 10 and 20.
    grated = rows(
        (1, 10, "Queso rallado A", None),
        (2, 10, "Queso rallado B", None),
        (3, 20, "Queso rallado light", None),
        (4, 30, "Mozzarella rallada A", None),
        (5, 30, "Mozzarella rallada B", None),
        (6, 30, "Mozzarella rallada C", None),
    )
    assert not _keeps_plain(grated, {10}, frozenset())
    assert _keeps_plain(grated, {10}, frozenset({10, 20}))
    # Cocoa: the leaf took its whole shelf (flavours outnumber its plain cocoa), so the line
    # does too, though the type gathers enough plain cocoa from other leaves to outvote them.
    cocoa = rows(
        (1, 10, "Cacao soluble", None),
        (2, 20, "Cacao fresa A", None),
        (3, 20, "Cacao fresa B", None),
        (4, 40, "Cacao soluble X", None),
        (5, 40, "Cacao soluble Y", None),
        (6, 40, "Cacao soluble Z", None),
    )
    assert _keeps_plain(cocoa, {10, 40}, frozenset())
    assert not _keeps_plain(cocoa, {10, 40}, frozenset({10, 20}))
    # A line whose leaf's canonicals are all out (another brand) decides on what it sees.
    assert _keeps_plain(cocoa, {10, 40}, frozenset({99}))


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


def test_a_consolidated_leaf_counts_an_equivalence_on_the_shelf_it_held():
    # Protein yogurt is mostly sugar-free; the type's other protein yogurts must not make that a
    # minority and take the leaf's own main products out of its line.
    yogurt = rows(
        (1, 10, "Yogur proteico A", "Yogur proteico sin azúcar"),
        (2, 10, "Yogur proteico B", "Yogur proteico sin azúcar"),
        (3, 20, "Yogur griego proteico", "Yogur griego proteico"),
        (4, 30, "Yogur proteico de coco", "Yogur proteico de coco"),
        (5, 40, "Yogur proteico de limón", "Yogur proteico de limón"),
    )
    groups = {cid: frozenset() for cid in (20, 30, 40)} | {10: frozenset({"sin_azucar"})}
    assert [r["product_id"] for r in _without_other_equivalences(yogurt, groups)] == [3, 4, 5]
    held = frozenset({10, 20})
    assert len(_without_other_equivalences(yogurt, groups, held)) == 5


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


def test_a_line_word_finds_the_products_named_with_another_form_of_its_value():
    chorizo = rows(
        (1, 10, "Chorizo de León suave PALCARSA - Trozo", None),
        (2, 11, "Taquitos de chorizo Dia Nuestra Alacena 2 x 50 g", None),
        (3, 12, "Chorizo extra en lonchas 100 g", None),
    )
    piece = (words("trozo"), words("tarugo"))
    diced = (words("tacos"), words("taquitos"), words("trozos"))
    kept = _with_line_words(chorizo, (("trozos",),), _Brands(), (piece, diced))
    assert [row["product_id"] for row in kept] == [1, 2]
    # Without the values only the name counts.
    kept = _with_line_words(chorizo, (("trozos",),), _Brands())
    assert [row["product_id"] for row in kept] == [1]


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


# Navigation views (decision 0035): a family, an optional section and `characteristic:value`
# pairs, resolved over the facets of the canonicals. Pure rules, no database.

#: Canonicals of a cheese family, as the catalog query gives their view fields.
CHEESES = [
    {
        "canonical_id": 1,
        "canonical_leaf": "queso_vaca",
        "canonical_name": "Queso de vaca",
        "canonical_facets": {"leche": ["vaca"], "presentacion": ["lonchas"]},
    },
    {
        "canonical_id": 2,
        "canonical_leaf": "queso_oveja",
        "canonical_name": "Queso de oveja",
        "canonical_facets": {"leche": ["oveja"], "presentacion": ["lonchas"]},
    },
    {
        "canonical_id": 3,
        "canonical_leaf": "queso_cabra",
        "canonical_name": "Queso de cabra",
        "canonical_facets": {"leche": ["cabra"], "presentacion": ["curado"]},
    },
]

NAVIGATION = NavCatalog(
    families={
        "quesos": FamilyNav(
            family="quesos",
            sections=(
                NavSection(
                    key="de_vaca",
                    name="De vaca",
                    rule=NavRule(op="values", values=(("leche", frozenset({"vaca"})),)),
                ),
            ),
            facets=(),
        )
    }
)


def view(**fields) -> Item:
    return Item(
        text="Añadir cualquier queso de vaca en lonchas",
        category_key="quesos",
        family="quesos",
        **fields,
    )


def test_view_values_are_alternatives_within_a_characteristic():
    chosen = _view_canonical_ids(CHEESES, view(values=("leche:vaca", "leche:cabra")))
    assert chosen == {1, 3}


def test_view_values_are_all_required_across_characteristics():
    chosen = _view_canonical_ids(CHEESES, view(values=("leche:vaca", "presentacion:lonchas")))
    assert chosen == {1}
    assert _view_canonical_ids(CHEESES, view(values=("leche:vaca", "presentacion:curado"))) == set()


def test_view_values_are_stripped_around_the_colon():
    spaced = _view_canonical_ids(CHEESES, view(values=(" leche : vaca ",)))
    assert spaced == _view_canonical_ids(CHEESES, view(values=("leche:vaca",))) == {1}


def test_a_view_without_values_takes_every_canonical_of_the_family():
    assert _view_canonical_ids(CHEESES, view()) == {1, 2, 3}


def test_a_section_rule_narrows_the_view():
    chosen = _view_canonical_ids(CHEESES, view(nav="de_vaca"), NAVIGATION)
    assert chosen == {1}


def test_an_unknown_section_of_the_family_is_an_error():
    with pytest.raises(UnknownNavSection, match="unknown navigation section"):
        _view_canonical_ids(CHEESES, view(nav="no-existe"), NAVIGATION)


def test_an_unknown_family_of_the_view_is_an_error():
    with pytest.raises(UnknownNavSection, match="unknown navigation family"):
        _view_canonical_ids(CHEESES, view(nav="de_vaca"), NavCatalog(families={}))


def test_a_consolidated_leaf_that_held_no_plain_canonical_keeps_its_whole_shelf() -> None:
    # «Pechuga de pollo»: every breast carried the leaf's own value, so none was plain on its
    # verdict and the line took them all; a canonical of another leaf does not count.
    groups = {1: frozenset(), 2: frozenset(), 3: frozenset()}
    assert _held_no_plain(groups, {1: False, 2: False, 3: True}, frozenset({1, 2}))
    assert not _held_no_plain(groups, {1: True, 2: False, 3: True}, frozenset({1, 2}))
    # A line that is not a consolidated leaf's, or whose leaf held nothing here, is not touched.
    assert not _held_no_plain(groups, {1: False, 2: False, 3: False}, frozenset())
    assert not _held_no_plain(groups, {1: False, 2: False, 3: False}, frozenset({9}))


def test_a_package_without_a_measure_does_not_decide_a_shelf_sold_by_the_kilo() -> None:
    rows = [
        {"product_id": 1, "chain_id": 1, "canonical_id": 10, "base_unit": "ud"},
        {"product_id": 2, "chain_id": 1, "canonical_id": 20, "base_unit": "kg"},
    ]
    assert _keeps_plain(rows, {10}, frozenset())
    assert not _keeps_plain(_measured(rows, "kg"), {10}, frozenset())
    # A shelf counted by the piece, or where nothing states a weight, keeps every product.
    assert _measured(rows, "ud") == rows
    assert _measured(rows[:1], "kg") == rows[:1]


def test_fresh_departments_answer_a_line_that_says_fresh() -> None:
    rows = [
        {"product_id": 1, "name": "Atún entero fresco, Kg.", "fresh": True},
        {"product_id": 2, "name": "Lomo de atún", "fresh": True},
        {"product_id": 3, "name": "Atún congelado", "fresh": False},
    ]
    kept = _with_variant_names(rows, ["fresco"])
    assert [row["product_id"] for row in kept] == [1, 2]
