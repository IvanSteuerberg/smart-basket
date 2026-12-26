"""Pruning of dominated products must not change what the cover rule chooses."""

import random
from decimal import Decimal as D

import pytest

from smart_basket.optimizer import (
    Line,
    OptimizerConfig,
    PricingContext,
    PromotionKind,
    Store,
    Unit,
    cover_line,
    packs,
)
from tests.optimizer.helpers import DAY, _random_promo, product, promo

CTX = PricingContext(DAY)


def cover(monkeypatch, prune, line, products, promotions, config):
    if not prune:
        monkeypatch.setattr(packs, "_prune_dominated", lambda priced, max_distinct: priced)
    store = Store(1, 1, tuple(products), tuple(promotions))
    return cover_line(line, store, CTX, config)


def assert_same(monkeypatch, line, products, promotions=(), config=None):
    config = config or OptimizerConfig()
    pruned = cover(monkeypatch, True, line, products, promotions, config)
    monkeypatch.undo()
    plain = cover(monkeypatch, False, line, products, promotions, config)
    monkeypatch.undo()
    assert pruned == plain
    return pruned


@pytest.mark.parametrize("max_distinct", [1, 2])
@pytest.mark.parametrize("quantity", ["0.7", "1", "2.5"])
def test_sixty_products_with_repeated_sizes_and_prices(monkeypatch, max_distinct, quantity):
    rng = random.Random(7)
    products = [
        product(pid, 1, f"{rng.choice([90, 100, 100, 120, 150, 210]) / 100:.2f}", size)
        for pid in range(1, 61)
        for size in [rng.choice(["0.25", "0.5", "0.5", "1"])]
    ]
    config = OptimizerConfig(max_distinct_products=max_distinct)
    assert_same(monkeypatch, Line("l", 1, D(quantity), Unit.KG), products, config=config)


@pytest.mark.parametrize("max_distinct", [1, 2, 3])
def test_equal_prices_keep_the_lowest_product_ids(monkeypatch, max_distinct):
    products = [product(pid, 1, "1.00", "0.4") for pid in (9, 3, 7, 1, 5)]
    products.append(product(2, 1, "1.50", "0.4"))
    config = OptimizerConfig(max_distinct_products=max_distinct)
    option = assert_same(monkeypatch, Line("l", 1, D(1), Unit.KG), products, config=config)
    assert all(pack.product_id != 2 for pack in option.packs)


@pytest.mark.parametrize("max_distinct", [1, 2])
def test_promoted_products_are_never_pruned(monkeypatch, max_distinct):
    products = [
        product(1, 1, "1.00", "0.4"),
        product(2, 1, "1.40", "0.4"),
        product(3, 1, "1.20", "0.4"),
        product(4, 1, "2.00", "0.5"),
    ]
    promotions = [promo(1, PromotionKind.SECOND_UNIT, 2, percent=D(100))]
    config = OptimizerConfig(max_distinct_products=max_distinct)
    assert_same(monkeypatch, Line("l", 1, D(1), Unit.KG), products, promotions, config)


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("max_distinct", [1, 2])
def test_random_stores_match_the_unpruned_result(monkeypatch, seed, max_distinct):
    rng = random.Random(seed)
    products = [
        product(
            pid,
            1,
            f"{rng.randint(50, 400) / 100:.2f}",
            rng.choice(["0.2", "0.3", "0.5", "1"]),
        )
        for pid in range(1, rng.randint(4, 14))
    ]
    promotions = [
        promo(i, PromotionKind.SECOND_UNIT, rng.choice(products).product_id, percent=D(50))
        for i in range(rng.randint(0, 2))
    ]
    config = OptimizerConfig(max_distinct_products=max_distinct)
    quantity = D(rng.choice(["0.5", "1", "1.5", "2"]))
    assert_same(monkeypatch, Line("l", 1, quantity, Unit.KG), products, promotions, config)


def test_bounded_pairs_match_full_enumeration_with_non_linear_promotions(monkeypatch):
    def exhaustive(priced, lo, hi, tie):
        return packs._combinations(priced, lo, hi, 2)

    rng = random.Random(487)
    for _ in range(100):
        products = tuple(
            product(pid, 1, str(rng.randint(0, 100) / 100), rng.choice(["0.1", "0.3", "0.5", "1"]))
            for pid in range(1, 6)
        )
        promos = tuple(
            _random_promo(rng, p.product_id, p.product_id, rng.choice(list(PromotionKind)), p.price)
            for p in products
        )
        store = Store(1, 1, products, promos)
        line = Line("l", 1, D(rng.choice(["0.5", "1", "1.5", "2"])), Unit.KG)
        config = OptimizerConfig(near_tie=D(rng.choice(["0", "0.05", "0.2"])))
        ctx = PricingContext(DAY, frozenset({1}), frozenset({"CUPON"}))
        bounded = cover_line(line, store, ctx, config)
        with monkeypatch.context() as patch:
            patch.setattr(packs, "_pairs", exhaustive)
            assert bounded == cover_line(line, store, ctx, config)


def test_a_pair_can_be_the_only_way_into_the_band():
    products = (product(1, 1, "1.20", "0.4"), product(2, 1, "1.10", "0.6"))
    line = Line("l", 1, D("1"), Unit.KG)
    config = OptimizerConfig(band_min=D("1"), band_max=D("1"))
    result = cover_line(line, Store(1, 1, products), CTX, config)
    assert result.cost == D("2.30")
    assert [pack.product_id for pack in result.packs] == [1, 2]
