"""The unit a canonical is compared in (decision 0029)."""

from decimal import Decimal as D

from smart_basket.matching.comparable import comparable_unit

KG = {"kg": D("0.4")}
UD = {"ud": D("1")}
PIECE = {"kg": D("0.4"), "ud": D("1")}
PACK = {"kg": D("0.37"), "ud": D("8")}


def test_the_unit_most_products_state_wins():
    measured = [(KG, "kg"), (KG, "kg"), (UD, "ud")]
    assert comparable_unit(measured, leaf_unit="ud", current="ud") == "kg"
    assert comparable_unit([(UD, "ud"), (PIECE, "kg")], leaf_unit="kg", current="kg") == "ud"


def test_no_measure_keeps_the_current_unit():
    assert comparable_unit([], leaf_unit="ud", current="kg") == "kg"


def test_a_tie_goes_to_the_unit_more_products_are_sold_by():
    # Tortillas stating their count and their weight, sold by weight: compared per kilo.
    assert comparable_unit([(PACK, "kg")], leaf_unit="ud", current="ud") == "kg"
    assert comparable_unit([(PACK, "kg")], leaf_unit="kg", current="ud") == "kg"


def test_whole_pieces_of_a_leaf_bought_by_the_piece_are_compared_by_the_piece():
    # A lettuce head that states its weight is still one lettuce.
    assert comparable_unit([(PIECE, "kg")], leaf_unit="ud", current="kg") == "ud"
    mixed = [(PIECE, "kg"), (KG, "kg"), (UD, "ud")]
    assert comparable_unit(mixed, leaf_unit="ud", current="kg") == "ud"
    # In a leaf bought by weight (a melon) the weight stays.
    assert comparable_unit([(PIECE, "kg")], leaf_unit="kg", current="kg") == "kg"
    # A pack of several units next to it is not a whole piece: the tie is settled as usual.
    assert comparable_unit([(PIECE, "kg"), (PACK, "kg")], leaf_unit="ud", current="kg") == "kg"
