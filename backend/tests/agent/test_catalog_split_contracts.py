"""I20 split contracts: enum values, immutable dataclasses, constants and remaining stubs."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from smart_basket.agent import catalog_split, catalog_split_llm
from smart_basket.agent.catalog_split import (
    BroadCanonical,
    BroadClass,
    SplitGroup,
    SplitKind,
    SplitPlan,
    SplitResult,
)
from smart_basket.matching.embeddings import reembed

PLAN = SplitPlan(
    source_canonical_id=1,
    kind=SplitKind.UNIT,
    groups=(SplitGroup(label="kg", product_ids=(10, 11, 12)),),
    reason="mixed units",
)


def test_enum_values() -> None:
    assert SplitKind.UNIT.value == "unit"
    assert SplitKind.SEGMENT.value == "segment"
    assert BroadClass.MIXED_UNITS.value == "mixed_units"
    assert BroadClass.PRICE_SPREAD.value == "price_spread"
    assert BroadClass.OK.value == "ok"


def test_dataclasses_are_immutable() -> None:
    broad = BroadCanonical(
        canonical_id=1,
        name="Leche",
        product_count=3,
        units={"l": 3},
        price_ratio=None,
        classification=BroadClass.OK,
    )
    result = SplitResult(split_id=None, plan=PLAN, created_canonical_ids=(), moved_products=0)

    with pytest.raises(FrozenInstanceError):
        broad.name = "Otra"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        result.moved_products = 1  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        PLAN.reason = "otra"  # type: ignore[misc]


def test_constants() -> None:
    assert catalog_split.MIN_PRODUCTS_FOR_SPREAD == 5
    assert catalog_split.MIN_PRODUCTS_PER_CHILD == 1
    assert catalog_split.MIN_PRODUCTS_PER_SEGMENT == 2
    assert catalog_split.PRICE_SPREAD_RATIO == 5.0


def test_remaining_stubs_raise_not_implemented() -> None:
    with pytest.raises(NotImplementedError):
        catalog_split_llm.run_segment_splits(None, None)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        reembed(None, None, model="gemini-embedding-001")  # type: ignore[arg-type]
