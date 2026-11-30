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
from tests.optimizer.helpers import DAY, product, promo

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
