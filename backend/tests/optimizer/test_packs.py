"""Pack-covering rule of decision 0010 and the line rules of decision 0013."""

from dataclasses import replace
from decimal import Decimal as D

from smart_basket.optimizer import (
    BaseUnit,
    CoverRule,
    Line,
    LinePreferences,
    OptimizerConfig,
    PricingContext,
    PromotionKind,
    Store,
    Unit,
    cover_line,
)
from tests.optimizer.helpers import DAY, product, promo

CTX = PricingContext(DAY)
CFG = OptimizerConfig()


def cover(line, products, promotions=(), config=CFG):
    return cover_line(line, Store(1, 1, tuple(products), tuple(promotions)), CTX, config)


def packs(option):
    return [(p.product_id, p.packs) for p in option.packs]


# The two examples written in decision 0010: 1 kg requested, 400 g packs at 1.00 €.


def test_0010_without_promotion_three_packs_reach_the_quantity():
    option = cover(Line("y", 10, D(1), Unit.KG), [product(1, 10, "1.00", "0.4")])
    assert packs(option) == [(1, 3)]
    assert option.quantity_bought == D("1.2")
    assert option.cost == D("3.00")
    assert option.rule is CoverRule.COVER


def test_0010_second_unit_half_price_buys_two_packs():
    option = cover(
        Line("y", 10, D(1), Unit.KG),
        [product(1, 10, "1.00", "0.4")],
        [promo(1, PromotionKind.SECOND_UNIT, 1, percent=D(50))],
    )
    assert packs(option) == [(1, 2)]
    assert option.quantity_bought == D("0.8")
    assert option.cost == D("1.50")
    assert option.comparable_cost == D("1.8750")  # 1.875 €/kg x 1 kg
    assert option.packs[0].promotion_kind is PromotionKind.SECOND_UNIT


def test_grams_are_converted_to_the_base_unit():
    option = cover(Line("y", 10, D(1000), Unit.G), [product(1, 10, "1.00", "0.4")])
    assert packs(option) == [(1, 3)]


def test_lowest_price_per_unit_wins_outside_the_near_tie():
    small = product(1, 10, "1.00", "0.5")  # 2.00 €/kg
    big = product(2, 10, "1.70", "1")  # 1.70 €/kg
    assert packs(cover(Line("y", 10, D(1), Unit.KG), [small, big])) == [(2, 1)]


def test_near_tie_goes_to_the_one_reaching_the_quantity():
    # 800 g at 1.60 (2.000 €/kg) vs 1 kg at 2.08 (2.08 €/kg): within 5 %, so 1 kg.
    a = product(1, 10, "1.60", "0.8")
    b = product(2, 10, "2.08", "1")
    option = cover(Line("y", 10, D(1), Unit.KG), [a, b])
    assert packs(option) == [(2, 1)]
    # With a 3 % threshold 800 g is clearly cheaper and wins.
    tight = OptimizerConfig(near_tie=D("0.03"))
    assert packs(cover(Line("y", 10, D(1), Unit.KG), [a, b], config=tight)) == [(1, 1)]


def test_near_tie_without_reaching_goes_to_the_closest():
    a = product(1, 10, "1.60", "0.8")
    b = product(2, 10, "1.82", "0.9")  # 2.022 €/kg, near tie, closer to 1 kg
    assert packs(cover(Line("y", 10, D(1), Unit.KG), [a, b])) == [(2, 1)]


def test_thresholds_are_configurable():
    p = product(1, 10, "1.00", "0.4")
    # Band 100-110 %: no combination of 400 g packs fits, the fallback reaches 1 kg.
    narrow = OptimizerConfig(band_min=D(1), band_max=D("1.1"))
    option = cover(Line("y", 10, D(1), Unit.KG), [p], config=narrow)
    assert option.rule is CoverRule.FALLBACK
    assert packs(option) == [(1, 3)]


def test_mixing_two_formats():
    # 1.5 l requested: a 1 l and a 0.5 l bottle beat three 0.5 l or two 1 l bottles.
    big = product(1, 10, "0.80", "1", BaseUnit.L)
    small = product(2, 10, "0.40", "0.5", BaseUnit.L)
    option = cover(Line("w", 10, D("1.5"), Unit.L), [big, small])
    assert option.quantity_bought == D("1.5")
    assert option.cost == D("1.20")
    assert packs(option) == [(1, 1), (2, 1)]
    single = OptimizerConfig(max_distinct_products=1)
    assert len(cover(Line("w", 10, D("1.5"), Unit.L), [big, small], config=single).packs) == 1


def test_pack_count_uses_the_pack_count_field():
    six = product(1, 10, "5.40", "1", BaseUnit.L, pack_count=6)
    single = product(2, 10, "0.95", "1", BaseUnit.L)
    option = cover(Line("m", 10, D(6), Unit.L), [six, single])
    assert packs(option) == [(1, 1)]
    assert option.quantity_bought == D(6)


def test_units_of_a_weighed_product_use_the_default_quantity():
    milk = product(1, 10, "0.95", "1", BaseUnit.L)
    option = cover(Line("m", 10, D(6), Unit.UD, default_quantity=D(1)), [milk])
    assert option.rule is CoverRule.COVER
    assert packs(option) == [(1, 6)]


def test_units_of_a_weighed_product_ignore_the_packs_sized_only_by_count():
    counted = product(1, 10, "0.60", "1", BaseUnit.UD)
    weighed = product(2, 10, "0.95", "1", BaseUnit.L)
    option = cover(Line("m", 10, D(1), Unit.UD, default_quantity=D(1)), [counted, weighed])
    assert option.rule is CoverRule.COVER
    assert packs(option) == [(2, 1)]


def test_a_line_without_quantity_takes_the_lowest_price_per_kilo_around_the_usual_pack():
    # "atún" with packs of 156 g as the usual purchase: the band runs from 125 g to 234 g.
    line = Line("a", 10, D(1), Unit.UD, default_quantity=D("0.156"))
    tin = product(1, 10, "0.95", "0.052")
    can = product(2, 10, "2.09", "0.195")
    assert packs(cover(line, [tin, can])) == [(2, 1)]  # 10.72 €/kg against 18.27 €/kg
    # Small tins that are cheaper per kilo still win, as many as reach the usual quantity.
    bargain = product(3, 10, "0.50", "0.08")
    assert packs(cover(line, [tin, can, bargain])) == [(3, 2)]


def test_a_guessed_usual_pack_buys_one_pack_per_unit_asked():
    # "queso" with 310 g as the median pack on sale: the band runs from 248 g to 465 g.
    def line(units: int) -> Line:
        return Line("q", 10, D(units), Unit.UD, default_quantity=D("0.31"), default_is_pack=True)

    sliced = product(1, 10, "2.25", "0.2")  # 11.25 €/kg: two of them fit the band
    wedge = product(2, 10, "3.90", "0.3")  # 13.00 €/kg
    family = product(3, 10, "5.40", "0.45")  # 12.00 €/kg, the cheapest per kilo in one pack
    option = cover(line(1), [sliced, wedge, family])
    assert option.rule is CoverRule.COVER
    assert packs(option) == [(3, 1)]
    assert packs(cover(line(1), [sliced, wedge])) == [(2, 1)]
    # Two units asked may take two packs, and one bigger pack when it is cheaper per kilo.
    assert packs(cover(line(2), [sliced, wedge])) == [(1, 1), (2, 1)]
    block = product(4, 10, "5.00", "0.6")
    assert packs(cover(line(2), [sliced, wedge, block])) == [(4, 1)]
    # No pack of the store near the usual size: the nearest one, still a single pack.
    option = cover(line(1), [sliced, product(5, 10, "20.00", "2")])
    assert option.rule is CoverRule.FALLBACK
    assert packs(option) == [(1, 1)]
    # It falls short of the usual 310 g, so it is compared by its price per kilo times 310 g
    # (11.25 €/kg), not by the 2.25 € paid for 200 g.
    assert option.cost == D("2.25")
    assert option.comparable_cost == D("3.4875")


def test_a_family_pack_wins_a_line_without_quantity_only_when_it_saves() -> None:
    # "tomates" with 1 kg as the usual pack: a 2 kg bag competes only if cheaper per kilo.
    line = Line("t", 10, D(1), Unit.UD, default_quantity=D("1"), default_is_pack=True)
    usual = product(1, 10, "2.00", "1")  # 2.00 €/kg
    family = product(2, 10, "3.60", "2")  # 1.80 €/kg, 10 % less
    assert packs(cover(line, [usual, family])) == [(2, 1)]
    # Within the near tie (5 %) the usual pack stays: bigger alone is no reason.
    same = product(3, 10, "3.90", "2")  # 1.95 €/kg
    assert packs(cover(line, [usual, same])) == [(1, 1)]
    # Past twice the usual pack it is no longer a family pack.
    sack = product(4, 10, "4.00", "2.5")  # 1.60 €/kg
    assert packs(cover(line, [usual, sack])) == [(1, 1)]
    # A line with a quantity keeps the normal band: 2 kg is past 1.5 times 1 kg.
    weighed = Line("t", 10, D(1), Unit.KG)
    assert packs(cover(weighed, [usual, family])) == [(1, 1)]


def test_loose_pieces_still_add_up_to_a_guessed_usual_pack():
    # "plátanos" with 900 g as the median pack on sale: a loose banana is a piece, not a pack.
    line = Line("p", 10, D(1), Unit.UD, default_quantity=D("0.9"), default_is_pack=True)
    banana = product(1, 10, "0.29", "0.184")
    assert packs(cover(line, [banana])) == [(1, 5)]
    # A bunch near the usual size is one pack; pieces and a pack do not mix past the cap.
    bunch = product(2, 10, "1.20", "0.8")
    assert packs(cover(line, [banana, bunch])) == [(2, 1)]
    # Pieces reach the usual quantity as any covered line does, whatever else is on sale.
    small = Line("p", 10, D(1), Unit.UD, default_quantity=D("0.3"), default_is_pack=True)
    option = cover(small, [product(3, 10, "0.10", "0.14")])
    assert packs(option) == [(3, 3)]
    option = cover(small, [product(4, 10, "5.00", "2"), product(5, 10, "0.10", "0.05")])
    assert option.rule is CoverRule.COVER
    assert packs(option) == [(5, 6)]


def test_units_without_default_quantity_buy_that_many_cheapest_packs():
    small = product(1, 10, "1.10", "0.25")
    big = product(2, 10, "2.50", "1")
    option = cover(Line("c", 10, D(2), Unit.UD), [small, big])
    assert option.rule is CoverRule.PACK_COUNT
    assert packs(option) == [(1, 2)]
    assert option.quantity_requested is None


def test_exact_brand_skips_the_band_and_reaches_the_quantity():
    cola_2l = product(1, 10, "1.90", "2", BaseUnit.L, brand_id=3)
    cola_15 = product(2, 10, "1.10", "1.5", BaseUnit.L, brand_id=3)
    store_brand = product(3, 10, "0.60", "2", BaseUnit.L, brand_id=4, is_private_label=True)
    line = Line("c", 10, D(2), Unit.L, LinePreferences(brand_id=3))
    option = cover(line, [cola_2l, cola_15, store_brand])
    assert option.rule is CoverRule.EXACT
    assert packs(option) == [(1, 1)]


def test_exact_format():
    a = product(1, 10, "1.00", "0.5", BaseUnit.L)
    b = product(2, 10, "1.20", "1", BaseUnit.L)
    line = Line("c", 10, D(1), Unit.L, LinePreferences(pack_quantity=D("0.5")))
    option = cover(line, [a, b])
    assert packs(option) == [(1, 2)]
    assert option.rule is CoverRule.EXACT


def test_exact_repeats_keep_the_pack_count_at_catalog_precision():
    for size, count in [("0.8504", 2), ("0.5013", 2), ("0.0025", 6), ("0.0003", 4)]:
        prefs = LinePreferences(pack_quantity=D(size))
        line = Line("fruit", 10, D(count), Unit.UD, prefs, default_quantity=D(size))
        option = cover(line, [product(1, 10, "2.00", size)])
        assert option.rule is CoverRule.EXACT
        assert packs(option) == [(1, count)]
        assert option.quantity_bought == option.quantity_requested == D(size) * count
        assert option.cost == D("2.00") * count


def test_fractional_grams_are_preserved_when_covering_or_falling_back():
    small = product(1, 10, "5.95", "0.5998")
    large = product(2, 10, "5.95", "0.6000")
    line = Line("sausage", 10, D(1200), Unit.G)
    assert packs(cover(line, [small, large])) == [(2, 2)]
    strict = OptimizerConfig(band_min=D(1), band_max=D(1))
    option = cover(line, [small], config=strict)
    assert option.rule is CoverRule.FALLBACK
    assert packs(option) == [(1, 3)]


def test_demand_finer_than_a_tenth_of_a_gram_is_not_rounded_down():
    box = product(1, 10, "1.00", "0.0015")
    line = Line("spice", 10, D("1.51"), Unit.G)
    exact = replace(line, preferences=LinePreferences(pack_quantity=box.net_quantity))
    assert packs(cover(exact, [box])) == [(1, 2)]
    assert packs(cover(line, [box], config=OptimizerConfig(band_min=D(1)))) == [(1, 2)]
    # In the regular band one box is a valid shortfall, priced for the full request.
    option = cover(line, [box])
    assert packs(option) == [(1, 1)]
    assert option.comparable_cost == D("1.0067")


def test_private_label_refused():
    pl = product(1, 10, "0.50", "1", is_private_label=True)
    brand = product(2, 10, "1.50", "1", brand_id=9)
    line = Line("c", 10, D(1), Unit.KG, LinePreferences(private_label_ok=False))
    assert packs(cover(line, [pl, brand])) == [(2, 1)]


def test_no_eligible_product():
    assert cover(Line("c", 11, D(1), Unit.KG), [product(1, 10, "1", "1")]) is None
    assert cover(Line("c", 10, D(1), Unit.L), [product(1, 10, "1", "1")]) is None


def test_a_near_product_is_compared_as_dearer_and_paid_the_same():
    line = Line("a", 1, D(1), Unit.KG)
    exact = cover(line, [product(1, 1, "2.00", "1")])
    near = cover(line, [product(1, 1, "2.00", "1", near=True)])
    assert near.cost == exact.cost == D("2.00")
    assert near.comparable_cost == exact.comparable_cost + CFG.near_penalty


def test_explicit_boxes_keep_their_contents_and_qualify_for_a_second_pack_discount():
    line = Line("eggs", 10, D(2), Unit.UD, retail_packs=True)
    boxes = [product(1, 10, "2", "6", "ud"), product(2, 10, "1.80", "6", "ud")]
    discount = promo(1, PromotionKind.SECOND_UNIT, 1, percent=D(50))
    both = cover(line, boxes, [discount])
    assert packs(both) == [(1, 2)]
    assert both.rule is CoverRule.PACK_COUNT
    assert both.cost == D("3.00")
    assert both.quantity_requested is None
    assert both.quantity_bought == 12
    assert packs(cover(replace(line, retail_packs=False), boxes, [discount])) == [(2, 1)]


def test_a_line_that_counts_packs_never_adds_up_small_ones():
    # «levadura»: five boxes of 16 g do not stand for the usual 80 g.
    line = Line("l", 10, D(1), Unit.UD, default_quantity=D("0.08"), one_pack_each=True)
    small = product(1, 10, "2.25", "0.016")
    assert packs(cover(line, [small])) == [(1, 1)]
    assert packs(cover(replace(line, quantity=D(3)), [small])) == [(1, 3)]
    # A pack of the usual size still wins over the small one.
    assert packs(cover(line, [small, product(2, 10, "1.50", "0.08")])) == [(2, 1)]


def test_at_the_same_price_the_fewest_packs_are_bought():
    carton = product(1, 10, "0.83", "1")
    six = product(2, 10, "4.98", "6")
    assert packs(cover(Line("m", 10, D(18), Unit.KG), [carton, six])) == [(2, 3)]


def test_an_exact_tie_does_not_send_the_shopper_to_two_labels():
    line = Line("sugar", 10, D(3), Unit.KG)
    a = product(1, 10, "0.85", "1")
    b = product(2, 10, "0.85", "1")
    for products in ([a, b], [b, a]):
        option = cover(line, products)
        assert packs(option) == [(1, 3)]
        assert option.cost == option.comparable_cost == D("2.55")


def test_one_reference_beats_an_exactly_tied_mix_even_if_its_id_is_higher():
    line = Line("flour", 10, D(2), Unit.KG)
    options = [
        product(1, 10, "0.50", "0.5"),
        product(2, 10, "1.50", "1.5"),
        product(3, 10, "1.00", "1"),
    ]
    assert packs(cover(line, options)) == [(3, 2)]


def test_a_second_unit_discount_can_still_make_a_mix_cheaper():
    line = Line("water", 10, D(3), Unit.L)
    plain = product(1, 10, "1.00", "1", BaseUnit.L)
    other = product(2, 10, "1.05", "1", BaseUnit.L)
    discount = promo(1, PromotionKind.SECOND_UNIT, 2, percent=D(25))
    option = cover(line, [plain, other], [discount])
    assert packs(option) == [(1, 1), (2, 2)]
    assert option.cost == D("2.84")
