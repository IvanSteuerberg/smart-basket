"""I20 split contracts: enum values, immutable dataclasses and NotImplementedError stubs."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from uuid import UUID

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


def test_stubs_raise_not_implemented() -> None:
    run_id = UUID("00000000-0000-0000-0000-000000000001")

    with pytest.raises(NotImplementedError):
        catalog_split.detect_broad_canonicals(None)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        catalog_split.plan_unit_split(None, 1)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        catalog_split.validate_plan(None, PLAN)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        catalog_split.apply_split(None, PLAN)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        catalog_split.undo_split(None, 1)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        catalog_split.undo_run(None, run_id)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        catalog_split.run_unit_splits(None)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        catalog_split_llm.run_segment_splits(None, None)  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        reembed(None, None, model="gemini-embedding-001")  # type: ignore[arg-type]
