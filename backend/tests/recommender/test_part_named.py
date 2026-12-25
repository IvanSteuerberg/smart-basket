"""A line that names one part of a category selling several things buys that part."""

from __future__ import annotations

import pytest

from smart_basket.recommender.catalog import CategoryInfo, _of_the_part_named, _part_named


@pytest.mark.parametrize(
    ("category", "line", "part"),
    [
        ("Limón y lima", "3 limas", ("lima",)),
        ("Brie y camembert", "queso camembert", ("camembert",)),
        ("Cava, lambrusco y espumosos", "cava brut", ("cava",)),
        ("Crema catalana y panna cotta", "panna cotta", ("panna", "cotta")),
        # Both parts, no whole part, or a word that the parts share say nothing.
        ("Vendas y gasas", "vendas y gasas", ()),
        ("Tortitas de arroz y maíz", "tortitas", ()),
        ("Crema y aceite corporal", "crema corporal", ()),
        ("Pan de molde", "pan de molde", ()),
        ("Pollo preparado congelado (kebab, salteado)", "salteado de pollo", ()),
    ],
)
def test_the_part_a_line_names(category: str, line: str, part: tuple[str, ...]) -> None:
    assert _part_named(category, line) == part


def _shelf(name: str) -> CategoryInfo:
    return CategoryInfo(
        category_id=1,
        parent_id=None,
        name=name,
        default_quantity=None,
        base_unit="kg",
        is_vague=False,
    )


def _bought(category: str, line: str, *products: str) -> list[str]:
    rows = [{"name": name, "canonical_name": None} for name in products]
    return [row["name"] for row in _of_the_part_named(rows, _shelf(category), line)]


def test_lemons_are_not_limes() -> None:
    citrus = ("Limones malla 750 g", "Lima al peso", "Limón y lima 500 g")
    assert _bought("Limón y lima", "lima", *citrus) == ["Lima al peso", "Limón y lima 500 g"]
    assert _bought("Limón y lima", "lima", "Limones malla 750 g") == []
    assert _bought("Limón y lima", "limón y lima", *citrus) == list(citrus)


def test_two_names_of_one_article_are_the_same_part() -> None:
    roots = ("Batata el kilo", "Boniato")
    assert _bought("Boniato y batata", "boniato", *roots) == list(roots)


def test_a_part_of_several_words_that_no_product_says_leaves_the_shelf() -> None:
    assert _bought("Protector solar y aftersun", "protector solar", "Crema SPF 50") == [
        "Crema SPF 50"
    ]
