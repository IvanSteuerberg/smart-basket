"""A number written in the line counts pieces on a shelf sold in packs (pure rules)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from smart_basket.optimizer import BaseUnit, Product, Unit
from smart_basket.recommender.catalog import Item, _by_the_piece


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


def test_the_stepper_does_not_change_what_the_line_counts() -> None:
    assert counted("8 yogures", 9, YOGHURTS) == counted("8 yogures", 8, YOGHURTS)


@pytest.mark.parametrize("line", ["Yogur natural", "yogur", "2 yogures", "1 yogur"])
def test_a_line_without_a_number_of_pieces_counts_packs(line: str) -> None:
    assert counted(line, 8, YOGHURTS) == []


def test_a_shelf_of_single_packs_keeps_counting_packs() -> None:
    assert counted("6 leches", 6, shelf((1, "1"), (1, "1"), (1, "1.5"), (6, "1"))) == []


def test_a_word_for_the_piece_counts_it_on_any_shelf() -> None:
    assert counted("4 atunes", 4, TINS) == []
    # The one-kilo tin is not a pack of tins.
    assert counted("4 latas de atún", 4, TINS) == [(4, 3), (5, 6)]


def test_a_much_smaller_piece_is_another_thing() -> None:
    rows = shelf((4, "0.125"), (4, "0.125"), (6, "0.050"))
    assert counted("4 yogures", 4, rows) == [(1, 4), (2, 4)]


def test_a_line_by_weight_is_never_counted() -> None:
    assert counted("8 kg yogures", 8, YOGHURTS, Unit.KG) == []
