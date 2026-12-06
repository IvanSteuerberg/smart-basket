"""Merge canonicals that only differ in preference or size, reversibly (I21).

Two canonicals are the same product when they share the leaf, base unit and identity key
(`MergeKind.KEY`, deterministic); a model judge accepts the near duplicates the embeddings and
pg_trgm flags (`MergeKind.JUDGED`). `apply_merge` moves the products of the sources into the
target (a new canonical or an existing one) and records the operation so `undo_merge`/
`undo_merge_run` can put every product back and restore the source canonicals.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from sqlalchemy.orm import Session

from smart_basket.llm.base import LLMProvider
from smart_basket.matching.attributes import AttributeClasses


class MergeKind(StrEnum):
    KEY = "key"  # same leaf, base unit and identity key: deterministic
    JUDGED = "judged"  # near duplicates accepted by the model judge


#: Minimum centroid cosine for a judged candidate.
DEFAULT_MERGE_TAU: float = 0.90
#: Minimum pg_trgm similarity of the names.
DEFAULT_MIN_TRIGRAM: float = 0.40
JUDGE_BATCH_SIZE: int = 20


@dataclass(frozen=True, slots=True)
class MergeSource:
    canonical_id: int
    product_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class MergeGroup:
    category_id: int
    base_unit: str
    identity_key: str
    kind: MergeKind
    source_canonical_ids: tuple[int, ...]
    target_canonical_id: int | None  # None: a canonical with the identity key is created
    reason: str


@dataclass(frozen=True, slots=True)
class MergeCandidate:
    canonical_id: int
    other_canonical_id: int
    category_id: int
    base_unit: str
    cosine: float
    trigram: float


@dataclass(frozen=True, slots=True)
class MergeVerdict:
    candidate: MergeCandidate
    same_product: bool
    reason: str


@dataclass(frozen=True, slots=True)
class MergeResult:
    merge_id: int | None  # None on dry run
    group: MergeGroup
    target_canonical_id: int | None  # None on dry run when it would be created
    target_created: bool
    sources: tuple[MergeSource, ...]
    moved_products: int


@dataclass(frozen=True, slots=True)
class UndoMergeResult:
    merge_id: int
    products_returned: int
    canonicals_restored: tuple[int, ...]
    target_retired: bool  # a created target left empty is marked merged into the first source


def plan_key_merges(
    session: Session,
    classes: AttributeClasses,
    *,
    section: str | None = None,
    limit: int | None = None,
) -> list[MergeGroup]:
    """Group canonicals that share leaf, base unit and identity key into deterministic merges."""
    raise NotImplementedError("I21 E2")


def judged_candidates(
    session: Session,
    classes: AttributeClasses,
    *,
    tau: float = DEFAULT_MERGE_TAU,
    min_trigram: float = DEFAULT_MIN_TRIGRAM,
    section: str | None = None,
    limit: int | None = None,
) -> list[MergeCandidate]:
    """Near-duplicate canonical pairs above the centroid cosine and name trigram thresholds."""
    raise NotImplementedError("I21 E2")


def judge_candidates(
    provider: LLMProvider,
    session: Session,
    candidates: Sequence[MergeCandidate],
) -> list[MergeVerdict]:
    """Ask the model, in batches, whether each candidate pair is the same product."""
    raise NotImplementedError("I21 E2")


def apply_merge(
    session: Session,
    group: MergeGroup,
    *,
    run_id: UUID | None,
    dry_run: bool,
) -> MergeResult:
    """Move the sources' products into the target and record the merge for undo."""
    raise NotImplementedError("I21 E2")


def undo_merge(session: Session, merge_id: int) -> UndoMergeResult:
    """Return every product moved by one merge to its source canonical."""
    raise NotImplementedError("I21 E2")


def undo_merge_run(session: Session, run_id: UUID) -> list[UndoMergeResult]:
    """Undo every merge of one run, newest first."""
    raise NotImplementedError("I21 E2")
