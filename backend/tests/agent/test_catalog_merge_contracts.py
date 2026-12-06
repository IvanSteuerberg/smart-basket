"""I21 merge contracts: enum values, immutable dataclasses and constants."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from smart_basket.agent.catalog_merge import (
    DEFAULT_MERGE_TAU,
    DEFAULT_MIN_TRIGRAM,
    JUDGE_BATCH_SIZE,
    MergeCandidate,
    MergeGroup,
    MergeKind,
    MergeResult,
    MergeSource,
    MergeVerdict,
    UndoMergeResult,
)

GROUP = MergeGroup(
    category_id=1,
    base_unit="kg",
    identity_key="integral",
    kind=MergeKind.KEY,
    source_canonical_ids=(10, 11),
    target_canonical_id=None,
    reason="same identity key",
)

CANDIDATE = MergeCandidate(
    canonical_id=1,
    other_canonical_id=2,
    category_id=3,
    base_unit="kg",
    cosine=0.95,
    trigram=0.7,
)


def test_enum_values() -> None:
    assert MergeKind.KEY.value == "key"
    assert MergeKind.JUDGED.value == "judged"


def test_dataclasses_are_immutable() -> None:
    source = MergeSource(canonical_id=1, product_ids=(10, 11))
    verdict = MergeVerdict(candidate=CANDIDATE, same_product=True, reason="looks the same")
    result = MergeResult(
        merge_id=None,
        group=GROUP,
        target_canonical_id=None,
        target_created=False,
        sources=(source,),
        moved_products=0,
    )
    undo = UndoMergeResult(
        merge_id=1,
        products_returned=2,
        canonicals_restored=(10,),
        target_retired=False,
    )

    with pytest.raises(FrozenInstanceError):
        GROUP.reason = "other"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        CANDIDATE.cosine = 0.5  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        verdict.same_product = False  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        result.moved_products = 5  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        undo.merge_id = 2  # type: ignore[misc]


def test_constants() -> None:
    assert DEFAULT_MERGE_TAU == 0.90
    assert DEFAULT_MIN_TRIGRAM == 0.40
    assert JUDGE_BATCH_SIZE == 20
